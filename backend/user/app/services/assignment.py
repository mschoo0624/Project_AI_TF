"""Business rules for organizing reservists into wartime positions."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from user.app.models.assignment import Assignment
from user.app.models.audit_log import AuditLog
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.services.audit import record_change
from user.app.services.formation_rules import (
	CATEGORY_LABELS,
	CATEGORY_ORDER,
	FormationGroup,
	PlacementContext,
	RankedCandidate,
	_normalized_unit,
	group_order,
	rank_candidate,
	rank_people,
	squad_capacity_of,
)
from user.app.services.specialties import ARMY_REFERENCE, POSITION_SPECIALTIES, TEST_POSITION_SPECIALTIES

SPECIALTY_TO_POSITION: dict[str, str] = {
	"행정": "행정병",
	"행정병": "행정병",
	"3111101": "행정병",
	"311102": "행정병",
	"병기": "병기취급병",
	"병기취급": "병기취급병",
	"병기취급병": "병기취급병",
	"222101": "병기취급병",
	"222102": "병기취급병",
	"통신": "통신병",
	"통신병": "통신병",
	"171101": "통신병",
	"171102": "통신병",
	"171104": "통신병",
	"171106": "통신병",
	"의무": "의무병",
	"의무병": "의무병",
	"411101": "의무병",
	"411102": "의무병",
	"411103": "의무병",
	"411104": "의무병",
	"411105": "의무병",
	"411106": "의무병",
	"운전": "운전병",
	"운전병": "운전병",
	"241102": "운전병",
	"241103": "운전병",
	"241104": "운전병",
	"231101": "운전병",
	"보급": "보급병",
	"보급병": "보급병",
	"231101": "보급병",
	"231103": "보급병",
	"231104": "보급병",
	"231105": "보급병",
}
for specialty in ARMY_REFERENCE:
	SPECIALTY_TO_POSITION[specialty.code] = specialty.position
	SPECIALTY_TO_POSITION[re.sub(r"[^가-힣a-zA-Z0-9]", "", specialty.name).lower()] = specialty.position

SOLDIER_RANKS = {"이병", "일병", "상병", "병장"}
NCO_RANKS = {"하사", "중사", "상사", "원사"}
OFFICER_RANKS = {"소위", "중위", "대위", "소령", "중령", "대령"}
BRANCHES = ("육군", "해군", "공군", "해병대")
PERSONNEL_CATEGORIES = ("병사", "부사관", "장교")
DESIGNATED = {"지정", "동원지정", "designated"}


MIN_ASSIGNABLE_SERVICE_YEAR = 1  # 0년차는 편성 대상이 아니다.


# SQL 조건 버전 (service_year가 NULL이면 비교 결과도 거짓이라 함께 제외된다)
ASSIGNABLE_CONDITIONS = (
	Person.status == "active",
	Person.service_year >= MIN_ASSIGNABLE_SERVICE_YEAR,
	func.length(func.trim(Person.position)) > 0,
)
def _audit_assignment(
	db: Session,
	actor_user_id: int | None,
	actor_label: str,
	action: str,
	before: dict[str, object],
	after: dict[str, object],
	assigned_people: Iterable[Person] = (),
) -> None:
	people = list(assigned_people)
	if people:
		from user.app.services.person_status import prosecution_review_people
		flagged = prosecution_review_people(db, people)
		if flagged:
			after = {**after, "review_warning": "고발 검토 대상", "review_only": True,
			         "review_flagged_assignments": [
				         {"military_number": person.military_number, "squad_id": person.squad_id}
				         for person in people if person.military_number in flagged
			         ]}
	db.add(AuditLog(
		user_id=actor_user_id,
		action=action,
		table_name="assignment",
		actor_label=actor_label,
		before_data=json.dumps(before, ensure_ascii=False, sort_keys=True),
		after_data=json.dumps(after, ensure_ascii=False, sort_keys=True),
		created_at=datetime.now(timezone.utc).replace(tzinfo=None),
	))


def normalize_specialty(specialty: str | None) -> str:
	return re.sub(r"\D", "", specialty or "")

def suggest_position_for_specialty(specialty: str | None) -> str | None:
	if specialty is None:
		return None

	candidate = specialty.strip()

	if not candidate:
		return None
	for value in (candidate, candidate.replace(" ", ""), re.sub(r"\D", "", candidate)):
		if not value:
			continue
		compact = re.sub(r"[^가-힣a-zA-Z0-9]", "", value).lower()
		match = SPECIALTY_TO_POSITION.get(compact)
		if match:
			return match
		match = SPECIALTY_TO_POSITION.get(value)
		if match:
			return match
	match = SPECIALTY_TO_POSITION.get(candidate.lower())
	if match:
		return match
	return None


def classify_specialty(position: str, specialty: str | None) -> str:
	"""Classify a specialty as 적소, 유사, 기타, or 보충."""
	code = normalize_specialty(specialty)
	primary, alternate = POSITION_SPECIALTIES.get(position, ((), ()))
	if code in primary:
		return "적소"
	if code in alternate:
		return "유사"
	if position == "의무병" and code.startswith(("4112", "4113", "4114", "4115")):
		return "유사"
	return "기타" if code else "보충"


def is_test_fixture_person(person: Person) -> bool:
	return bool(person.is_test_data)


def classify_person_specialty(person: Person, position: str) -> str:
	if not is_test_fixture_person(person):
		return classify_specialty(position, person.specialty)
	code = normalize_specialty(person.specialty)
	primary, alternate = TEST_POSITION_SPECIALTIES.get(position, ((), ()))
	if code in primary:
		return "적소"
	if code in alternate:
		return "유사"
	return "기타" if code else "보충"


def personnel_category(rank: str | None) -> str:
	"""Group personnel into the three formation categories."""
	if rank in SOLDIER_RANKS:
		return "병사"
	if rank in NCO_RANKS:
		return "부사관"
	if rank in OFFICER_RANKS:
		return "장교"
	return "기타"


def specialty_priority(tier: str) -> int:
	return {"적소": 0, "유사": 1, "기타": 2, "보충": 3}[tier]


def is_priority_medic_origin(person: Person) -> bool:
	"""Return whether verified data marks a person as a priority medic origin."""
	return person.origin_type in {"공중보건의", "공중보건의출신", "public_health_doctor"}


def _natural_name_key(name: str) -> tuple[tuple[int, int | str], ...]:
	normalized = unicodedata.normalize("NFC", name.strip()).casefold()
	return tuple((0, int(part)) if part.isdigit() else (1, part)
	             for part in re.split(r"(\d+)", normalized) if part)


def begin_assignment_write_lock(db: Session) -> None:
	if db.get_bind().dialect.name != "sqlite":
		raise RuntimeError("Formation writes require SQLite transaction locking.")
	db.connection().exec_driver_sql("BEGIN IMMEDIATE")



@dataclass(frozen=True)
class AssignmentCandidate:
	person: Person
	tier: str
	personnel_category: str


def eligible_assignment_people(db: Session, people: list[Person]) -> list[Person]:
	from user.app.services.person_status import assignment_blockers

	blocked = assignment_blockers(db, people)
	return [person for person in people if person.military_number not in blocked]


# Labels that only flag an already-assigned person (편성 확인 필요); they never auto-release.
FLAG_ONLY_LABELS = frozenset({
	"9년차 이상", "0년차", "연차 미등록", "연차 확인 필요",
	"동원 상태 확인 필요", "동원 구분 미등록", "동원 구분 확인 필요",
})


def reconcile_assignment_eligibility(
	db: Session, people: list[Person] | None = None, *,
	actor_user_id: int | None = None, actor_label: str = "system",
	today: date | None = None,
	defer_year_changes: bool = True,
) -> dict[str, object]:
	"""Release memberships only for true blockers (보류·연기·비활성·학생예비군 등).

	Year, designation and category changes only flag the person (편성 확인 필요) until a
	reviewed rollover or manual move; designation and training values are never written.
	"""
	from user.app.services.person_status import assignment_blockers

	targets = (list(db.scalars(select(Person).where(Person.squad_id.is_not(None))))
	           if people is None else [person for person in people if person.squad_id is not None])
	blocked = assignment_blockers(db, targets, today=today)
	released: list[dict[str, object]] = []
	for person in targets:
		labels = [label for label in (blocked.get(person.military_number) or "").split(" · ") if label]
		reasons = [label for label in labels if label not in FLAG_ONLY_LABELS]
		if not reasons:
			continue
		previous_squad = person.squad_id
		released.append({"military_number": person.military_number, "name": person.name,
		                 "squad_id": previous_squad, "reason": " · ".join(reasons)})
		db.execute(update(Assignment).where(
			Assignment.person_id == person.military_number,
			Assignment.squad_id == previous_squad, Assignment.status == "assigned",
		).values(status="released"))
		person.squad_id = None
	if released:
		record_change(db, "release", f"편성 자격 변경 자동 해제 {len(released)}명", released)
		_audit_assignment(db, actor_user_id, actor_label, "assignment.release_ineligible",
		                  {"members": released}, {"released_count": len(released)})
	return {"released_count": len(released), "released": released}


def squad_capacity(db: Session, squad_id: int) -> int:
	return squad_capacity_of(db.scalar(select(OrganizationNode).where(
		OrganizationNode.kind == "squad", OrganizationNode.squad_id == squad_id,
	)))


def _squad_label(context: PlacementContext, squad_id: int) -> str:
	info = context.squads.get(squad_id)
	return info.path if info is not None else f"{squad_id}번 분대"


def place_person(
	db: Session, context: PlacementContext, person: Person, squad_id: int,
	members: dict[int, list[Person]],
) -> None:
	"""The one write for putting a validated person in a squad (no designation or training change)."""
	error = context.placement_error(person, squad_id, members)
	if error is not None:
		raise ValueError(f"{person.name}({person.military_number}) → {_squad_label(context, squad_id)}: {error}")
	previous = person.squad_id
	if previous is not None:
		members[previous] = [member for member in members.get(previous, [])
		                     if member.military_number != person.military_number]
		db.query(Assignment).filter(Assignment.person_id == person.military_number).delete(
			synchronize_session=False)
	person.squad_id = squad_id
	members.setdefault(squad_id, []).append(person)
	db.add(Assignment(person_id=person.military_number, squad_id=squad_id,
	                  assigned_date=date.today(), status="assigned"))


def confirm_assignment_selections(
	db: Session,
	selections: Iterable[tuple[str, int]],
	*,
	commit: bool = True,
	actor_user_id: int | None = None,
	actor_label: str = "system",
	context: PlacementContext | None = None,
) -> dict[str, object]:
	"""Persist reviewed placements atomically after re-validating each with the shared rules."""
	selection_list = list(selections)
	if len({person_id for person_id, _ in selection_list}) != len(selection_list):
		raise ValueError("The same person cannot be selected more than once")
	try:
		selected_people: list[Person] = []
		for person_id, _ in selection_list:
			person = db.get(Person, person_id)
			if person is None:
				raise ValueError(f"Person {person_id} not found")
			if person.squad_id is not None:
				raise ValueError(f"Person {person_id} is already assigned")
			selected_people.append(person)
		context = context or PlacementContext.load(db, selected_people)
		context.add_people(db, selected_people)
		members = {squad_id: list(people) for squad_id, people in context.members.items()}
		assigned = []
		for person, (_, squad_id) in zip(selected_people, selection_list):
			place_person(db, context, person, squad_id, members)
			assigned.append({"military_number": person.military_number, "name": person.name, "squad_id": squad_id})
		result = {"total_assigned": len(assigned), "assigned": assigned}
		if assigned:
			record_change(db, "assign", f"편성 {len(assigned)}명", assigned)
			_audit_assignment(
				db, actor_user_id, actor_label, "assignment.confirm",
				{"total_assigned": 0}, {"total_assigned": len(assigned)},
				selected_people,
			)
		if commit:
			db.commit()
		return result
	except Exception:
		db.rollback()
		raise


def reset_assignment_pool(
	db: Session,
	actor_user_id: int | None = None,
	actor_label: str = "system",
	*, commit: bool = True,
) -> dict[str, int]:
	"""Move every reservist back to the unassigned pool (designation and training untouched)."""
	try:
		assigned_people = list(db.scalars(select(Person).where(Person.squad_id.is_not(None))).all())
		for person in assigned_people:
			person.squad_id = None
		reset_count = len(assigned_people)
		db.query(Assignment).delete(synchronize_session=False)
		if reset_count:
			record_change(db, "release", f"전체 편성 초기화 {reset_count}명", {"count": reset_count})
			_audit_assignment(
				db, actor_user_id, actor_label, "assignment.reset",
				{"assigned_count": reset_count}, {"assigned_count": 0},
			)
		if commit:
			db.commit()
		return {"reset_count": reset_count}
	except Exception:
		db.rollback()
		raise


def recommend_squads_for_person(db: Session, person_id: str) -> list[dict[str, object]]:
	"""Recommend up to three compatible squads for an unassigned person."""
	person = db.get(Person, person_id)
	if person is None:
		raise ValueError(f"Person {person_id} not found")
	if person.squad_id is not None:
		raise ValueError(f"Person {person_id} is already assigned")
	return recommend_squads_for(db, person)


def recommend_squads_for(
	db: Session,
	person: Person,
	exclude_squad_ids: Iterable[int] = (),
	context: PlacementContext | None = None,
) -> list[dict[str, object]]:
	"""Top three squads from the shared target ordering, each with a one-line reason."""
	context = context or PlacementContext.load(db, [person])
	context.add_people(db, [person])
	return [
		{**target.as_dict(), "priority": index, "priority_label": f"{index}순위"}
		for index, target in enumerate(context.ordered_targets(person, exclude=exclude_squad_ids)[:3], start=1)
	]


def squad_recommendation_failure(
	db: Session, person: Person, context: PlacementContext | None = None,
) -> dict[str, str] | None:
	"""Name the rule ({rule, detail}) that leaves a person without a squad, or None."""
	context = context or PlacementContext.load(db, [person])
	context.add_people(db, [person])
	return context.target_failure(person)


def squad_recommendation_failure_reason(db: Session, person: Person) -> str | None:
	failure = squad_recommendation_failure(db, person)
	if failure is None:
		return None
	if failure["detail"].startswith(failure["rule"]) or failure["rule"] == "자격 제외":
		return failure["detail"]
	return f"{failure['rule']}: {failure['detail']}"


def transfer_receiving_unit(db: Session, receiving_root_id: int) -> str:
	root = db.get(OrganizationNode, receiving_root_id)
	if root is None or root.kind != "root" or root.parent_id is not None:
		raise ValueError("전입 받을 동대 편제를 찾을 수 없습니다.")
	return root.name


def current_receiving_root_id(db: Session) -> int:
	"""The local 동대 is the first top-level root, matching database initialization."""
	root_id = db.scalar(
		select(OrganizationNode.id)
		.where(OrganizationNode.kind == "root", OrganizationNode.parent_id.is_(None))
		.order_by(OrganizationNode.id).limit(1)
	)
	if root_id is None:
		raise ValueError("전입 받을 동대 편제를 찾을 수 없습니다.")
	return root_id


def transfer_assignment_recommendations(
	db: Session, transfer: object, receiving_root_id: int | None = None,
) -> dict[str, object]:
	"""Return compatible squad choices and the named failed rule when none can take the person."""
	from user.app.models.transfer_intake import TransferIntake
	from user.app.schemas.transfer_intake import TransferPersonDetails

	if not isinstance(transfer, TransferIntake):
		raise ValueError("전입 신청을 찾을 수 없습니다.")
	person_data = TransferPersonDetails.model_validate(transfer.person_details).model_dump()
	person_data["military_number"] = transfer.military_number
	if receiving_root_id is None:
		receiving_root_id = current_receiving_root_id(db)
	person_data["unit"] = transfer_receiving_unit(db, receiving_root_id)
	person = Person(**person_data)
	from user.app.services.ranking_rules import rules_for_root

	rules = rules_for_root(db.get(OrganizationNode, receiving_root_id))
	ranking = rank_candidate(person, rules)
	context = PlacementContext.load(db, [person])
	recommendations = recommend_squads_for(db, person, context=context)
	failure = None if recommendations else context.target_failure(person)
	priorities = {item["squad_id"]: item for item in recommendations}
	squads = []
	for info in context.ordered:
		if _normalized_unit(info.root_name) != _normalized_unit(person.unit):
			continue
		current = len(context.members.get(info.squad_id, []))
		error = context.placement_error(person, info.squad_id)
		squads.append({
			"squad_id": info.squad_id, "squad_name": info.name, "path": info.path,
			"category": info.category, "current_count": current, "capacity": info.capacity,
			"remaining_seats": max(0, info.capacity - current),
			"current_fill_percent": round(current / info.capacity * 100, 1) if info.capacity else 100.0,
			"projected_fill_percent": round((current + 1) / info.capacity * 100, 1)
			if error is None and info.capacity else None,
			"selectable": error is None,
			"reason": error or f"{info.category} 분대 · 빈자리 {info.capacity - current}석",
			**({"priority": priorities[info.squad_id]["priority"],
			    "priority_label": priorities[info.squad_id]["priority_label"]}
			   if info.squad_id in priorities else {}),
		})
	squads.sort(key=lambda item: item.get("priority", 4))
	by_id = {item["squad_id"]: item for item in squads}
	return {
		"eligible": context.exclusion(person) is None,
		"category": context.category(person),
		"receiving_root_id": receiving_root_id,
		"receiving_unit": person.unit,
		"squads": squads,
		"recommendations": [{**by_id[item["squad_id"]], **item} for item in recommendations],
		"reason": None if failure is None else (
			failure["detail"] if failure["rule"] == "자격 제외" else f"{failure['rule']}: {failure['detail']}"
		),
		"failed_rule": None if failure is None else failure["rule"],
		# The transferred person's own 순위 under the receiving 동대's ranking rules.
		"ranking": ranking.as_dict(),
		"ranking_rules": rules.summary(),
	}


def candidate_row(context: PlacementContext, ranked: RankedCandidate) -> dict[str, object]:
	person = ranked.person
	category = context.category(person)
	return {
		"military_number": person.military_number,
		"name": person.name,
		"rank": person.rank,
		"branch": person.branch,
		"personnel_category": personnel_category(person.rank),
		"service_year": person.service_year,
		"position": person.position,
		"specialty": person.specialty,
		"driver_license_class": person.driver_license_class,
		"category": category,
		"category_label": CATEGORY_LABELS.get(category or "", None),
		"squad_id": person.squad_id,
		**ranked.as_dict(),
	}


def squad_candidate_people(
	db: Session, squad_id: int, *, limit: int = 3,
) -> dict[str, object]:
	"""Read-only: top candidates per 1·2·3순위·기타 for a squad, built on the shared ranking.

	A squad with members has one compatible group. An empty squad lists the top candidates for
	each compatible 군별·인원 구분 group of its category, and a squad without a category lists
	each category so the user can see who would fit before setting it.
	"""
	from user.app.services.ranking_rules import TIER_LABELS, rules_for_root_name

	context = PlacementContext.load(db)
	info = context.squads.get(squad_id)
	if info is None:
		raise ValueError("선택한 분대가 없습니다.")
	members = context.members.get(squad_id, [])
	rules = rules_for_root_name(db, info.root_name)
	base = {
		"squad_id": squad_id, "squad_name": info.name, "path": info.path,
		"category": info.category, "current_count": len(members), "capacity": info.capacity,
		"remaining_seats": max(info.capacity - len(members), 0),
		"ranking_rules": rules.summary(),
	}
	if len(members) >= info.capacity:
		return {**base, "groups": [], "reason": "분대 정원이 가득 찼습니다."}
	unassigned = list(db.scalars(select(Person).where(Person.squad_id.is_(None))
	                            .order_by(Person.military_number)))
	context.add_people(db, unassigned)
	if info.category is None:
		pool = [person for person in unassigned if context.exclusion(person) is None
		        and _normalized_unit(person.unit) == _normalized_unit(info.root_name)
		        and context.category(person) is not None]
	else:
		pool = [person for person in unassigned
		        if context.placement_error(person, squad_id) is None]
	grouped: dict[FormationGroup, dict[int, list[dict[str, object]]]] = {}
	for ranked in rank_people(pool, rules):
		rows = grouped.setdefault(context.group(ranked.person), {}).setdefault(ranked.priority, [])
		if len(rows) < limit:
			rows.append(candidate_row(context, ranked))
	groups = [
		{
			"category": group[2], "category_label": CATEGORY_LABELS.get(group[2] or "", None),
			"branch_group": group[0], "personnel_category": group[1],
			"priorities": [
				{"priority": priority, "label": TIER_LABELS[priority - 1], "candidates": priorities.get(priority, [])}
				for priority in range(1, len(TIER_LABELS) + 1)
			],
		}
		for group, priorities in sorted(grouped.items(), key=lambda item: (
			CATEGORY_ORDER.get(item[0][2] or "", 9), group_order(item[0]),
		))
	]
	reason = None
	if info.category is None:
		reason = "분대 구분 미지정: 분대 구분을 지정해야 편성할 수 있습니다."
	elif not groups:
		reason = "호환 가능한 편성 대상 인원이 없습니다."
	return {**base, "groups": groups, "reason": reason}


def reassign_person(
	db: Session, person_id: str, squad_id: int, *, commit: bool = True,
	actor_user_id: int | None = None, actor_label: str = "system",
) -> dict[str, object]:
	"""Move an assigned person to another squad in one transaction (재편성) with the shared rules."""
	try:
		person = db.get(Person, person_id)
		if person is None:
			raise ValueError(f"Person {person_id} not found")
		if person.squad_id == squad_id:
			raise ValueError("이미 그 분대에 편성돼 있습니다.")
		context = PlacementContext.load(db, [person])
		members = {key: list(value) for key, value in context.members.items()}
		previous = person.squad_id
		place_person(db, context, person, squad_id, members)
		moved = {"military_number": person_id, "name": person.name, "from_squad_id": previous, "squad_id": squad_id}
		record_change(db, "move", f"재편성 {person.name} ({previous}번 → {squad_id}번 분대)", [moved])
		_audit_assignment(db, actor_user_id, actor_label, "assignment.move",
		                  {"squad_id": previous}, {"squad_id": squad_id}, [person])
		if commit:
			db.commit()
		return moved
	except Exception:
		db.rollback()
		raise


def grouped_candidates(
	people: Iterable[Person],
	position: str,
	branch: str | None = None,
	rules: object = None,
) -> dict[str, dict[str, list[AssignmentCandidate]]]:
	"""Candidates for one 직책, grouped by branch and personnel category in shared 순위 order.

	rules: a RankingRules or a per-person resolver (see ranking_rules.rules_by_unit).
	"""
	groups: dict[str, dict[str, list[AssignmentCandidate]]] = {
		branch_name: {category: [] for category in PERSONNEL_CATEGORIES}
		for branch_name in BRANCHES
	}
	selected = [person for person in people
	            if (person.position or "") == position and (branch is None or person.branch == branch)]
	for ranked in rank_people(selected, rules):
		category = personnel_category(ranked.person.rank)
		if ranked.person.branch in groups and category in groups[ranked.person.branch]:
			groups[ranked.person.branch][category].append(AssignmentCandidate(ranked.person, ranked.tier, category))
	return groups
