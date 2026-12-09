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
from user.app.models.squad import DEFAULT_SQUAD_CAPACITY, Squad
from user.app.services.audit import record_change
from user.app.services.formation_designation import designate_for_assignment, restore_on_release
from user.app.services.formation_year import formation_year_band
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


@dataclass(frozen=True)
class AssignmentCandidate:
	person: Person
	tier: str
	personnel_category: str


def eligible_assignment_people(db: Session, people: list[Person]) -> list[Person]:
	from user.app.services.person_status import assignment_blockers

	blocked = assignment_blockers(db, people)
	return [person for person in people if person.military_number not in blocked]


FormationGroup = tuple[str, str, str | None, str | None]


def formation_group(person: Person) -> FormationGroup:
	branch_group = "해군·해병대" if person.branch in {"해군", "해병대"} else person.branch
	return branch_group, personnel_category(person.rank), person.position, formation_year_band(person.service_year, person.rank)


def formation_group_mismatch(left: FormationGroup, right: FormationGroup) -> str | None:
	"""Explain the first shared formation-group rule that differs."""
	if left[0] != right[0]:
		return "군별 불일치"
	if left[1] != right[1]:
		return "인원 구분 불일치"
	if left[2] != right[2]:
		return "직책 불일치"
	if left[3] != right[3]:
		return "연차 구간 불일치"
	return None


def _natural_name_key(name: str) -> tuple[tuple[int, int | str], ...]:
	normalized = unicodedata.normalize("NFC", name.strip()).casefold()
	return tuple((0, int(part)) if part.isdigit() else (1, part)
	             for part in re.split(r"(\d+)", normalized) if part)


def ordered_squad_nodes(db: Session) -> list[OrganizationNode]:
	"""Return squads in explicit tree order, never database/node-ID order."""
	nodes = list(db.scalars(select(OrganizationNode)).all())
	by_id = {node.id: node for node in nodes}

	def path_key(node: OrganizationNode) -> tuple[tuple[int, tuple[tuple[int, int | str], ...]], ...]:
		path: list[OrganizationNode] = []
		current: OrganizationNode | None = node
		seen: set[int] = set()
		while current is not None:
			if current.id in seen:
				raise ValueError("편제 트리에 순환 참조가 있습니다.")
			seen.add(current.id)
			path.append(current)
			current = by_id.get(current.parent_id) if current.parent_id is not None else None
		kind_order = {"root": 0, "company": 1, "platoon": 2, "squad": 3}
		return tuple((kind_order.get(part.kind, 4), _natural_name_key(part.name))
		             for part in reversed(path))

	squad_nodes = [node for node in nodes if node.kind == "squad" and node.squad_id is not None]
	return sorted(squad_nodes, key=path_key)


def rank_formation_candidates(people: Iterable[Person]) -> list[AssignmentCandidate]:
	"""Apply the shared scoped auto-fill position and specialty ranking."""
	people = list(people)
	position_order = {position: index for index, position in enumerate(POSITION_SPECIALTIES)}
	positions = sorted(
		{person.position or "" for person in people},
		key=lambda position: (position_order.get(position, len(position_order)), position),
	)
	return [
		candidate
		for position in positions
		for candidate in rank_candidates_for_position(
			[person for person in people if (person.position or "") == position], position,
		)
	]


def _root_for_node(node: OrganizationNode, by_id: dict[int, OrganizationNode]) -> OrganizationNode | None:
	current = node
	seen: set[int] = set()
	while current.kind != "root":
		if current.id in seen or current.parent_id is None:
			return None
		seen.add(current.id)
		parent = by_id.get(current.parent_id)
		if parent is None:
			return None
		current = parent
	return current


def _squad_tree_context(db: Session) -> tuple[list[OrganizationNode], dict[int, OrganizationNode], dict[int, OrganizationNode]]:
	nodes = list(db.scalars(select(OrganizationNode)).all())
	by_id = {node.id: node for node in nodes}
	roots = {
		node.squad_id: root
		for node in nodes if node.kind == "squad" and node.squad_id is not None
		if (root := _root_for_node(node, by_id)) is not None
	}
	return nodes, by_id, roots


def _matching_squad_ids(
	db: Session, person: Person, exclude_squad_ids: set[int],
) -> tuple[list[OrganizationNode], str | None]:
	nodes = ordered_squad_nodes(db)
	all_nodes, _, roots = _squad_tree_context(db)
	if not all_nodes:
		return nodes, None
	root_names = {node.id: node.name for node in all_nodes if node.kind == "root"}
	matching_roots = {
		root_id for root_id, name in root_names.items()
		if unicodedata.normalize("NFC", (person.unit or "").strip())
		== unicodedata.normalize("NFC", name.strip())
	}
	if not matching_roots:
		expected = ", ".join(sorted(set(root_names.values()))) or "등록된 최상위 편제 없음"
		return [], f"소속명 불일치: 인원 소속 '{person.unit or '미등록'}' / 편제 소속 '{expected}'"
	return [
		node for node in nodes
		if node.squad_id not in exclude_squad_ids
		and node.squad_id in roots and roots[node.squad_id].id in matching_roots
	], None


def begin_assignment_write_lock(db: Session) -> None:
	if db.get_bind().dialect.name != "sqlite":
		raise RuntimeError("Formation writes require SQLite transaction locking.")
	db.connection().exec_driver_sql("BEGIN IMMEDIATE")


def reconcile_assignment_eligibility(
	db: Session, people: list[Person] | None = None, *,
	actor_user_id: int | None = None, actor_label: str = "system",
	today: date | None = None,
	defer_year_changes: bool = True,
) -> dict[str, object]:
	"""Release invalid memberships and restore assignment-created designation changes."""
	from user.app.services.person_status import assignment_blockers

	members = list(db.scalars(select(Person).where(Person.squad_id.is_not(None))))
	targets = members if people is None else [person for person in people if person.squad_id is not None]
	blocked = assignment_blockers(db, targets, today=today)
	groups: dict[int, set[FormationGroup]] = {}
	for member in members:
		groups.setdefault(member.squad_id, set()).add(formation_group(member))
	released: list[dict[str, object]] = []
	for person in targets:
		reason = blocked.get(person.military_number)
		if reason and defer_year_changes:
			reason = " · ".join(label for label in reason.split(" · ") if label != "7년차 이상") or None
		member_groups = groups.get(person.squad_id, set())
		incompatible = len({group[:3] for group in member_groups}) > 1 if defer_year_changes else len(member_groups) > 1
		if reason is None and incompatible:
			reason = "분대의 군별·인원 구분·직책·연차 구간 불일치"
		if reason is None:
			continue
		previous_squad = person.squad_id
		if previous_squad is None:
			continue
		before = {"military_number": person.military_number, "name": person.name,
		          "squad_id": previous_squad, "reason": reason}
		db.execute(update(Assignment).where(
			Assignment.person_id == person.military_number,
			Assignment.squad_id == person.squad_id, Assignment.status == "assigned",
		).values(status="released"))
		person.squad_id = None
		restore_on_release(db, person, previous_squad, actor_user_id, actor_label)
		released.append(before)
	if released:
		record_change(db, "release", f"편성 자격 변경 자동 해제 {len(released)}명", released)
		_audit_assignment(db, actor_user_id, actor_label, "assignment.release_ineligible",
		                  {"members": released}, {"released_count": len(released)})
	return {"released_count": len(released), "released": released}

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


def rank_candidates(
	people: Iterable[Person],
	position: str,
	branch: str | None = None,
) -> list[AssignmentCandidate]:
	"""Prioritize eligible soldiers and then specialty-match tiers."""
	candidates = [
		AssignmentCandidate(
			person,
			classify_person_specialty(person, position),
			personnel_category(person.rank),
		)
		for person in people
		if branch is None or person.branch == branch
	]

	def sort_key(candidate: AssignmentCandidate) -> tuple[int, int, int, int, str]:
		year_priority = 0 if candidate.personnel_category == "병사" and candidate.person.service_year in (5, 6) else 1
		service_year = candidate.person.service_year if candidate.person.service_year is not None else 99
		return (
			year_priority,
			specialty_priority(candidate.tier),
		0 if candidate.personnel_category == "병사" else 1,
		service_year,
			candidate.person.military_number,
		)

	return sorted(candidates, key=sort_key)


def is_priority_medic_origin(person: Person) -> bool:
	"""Return whether verified data marks a person as a priority medic origin."""
	return person.origin_type in {"공중보건의", "공중보건의출신", "public_health_doctor"}


def rank_candidates_for_position(
	people: Iterable[Person], position: str
) -> list[AssignmentCandidate]:
	"""Rank one position with the medic origin exception applied."""
	ranked = rank_candidates(people, position)
	if position != "의무병":
		return ranked
	return sorted(ranked, key=lambda candidate: (
		0 if candidate.personnel_category == "병사" and candidate.person.service_year in (5, 6) else 1,
		0 if candidate.personnel_category == "병사" and candidate.person.service_year in (5, 6) and is_priority_medic_origin(candidate.person) else 1,
		specialty_priority(candidate.tier),
		candidate.person.service_year if candidate.person.service_year is not None else 99,
		candidate.person.military_number,
	))


def fill_squad_positions(
	db: Session,
	squad_id: int,
	position_quotas: dict[str, int] | dict[str, dict[str, int]],
	branch_order: tuple[str, ...] = BRANCHES,
	allow_branch_merge: bool = True,
	actor_user_id: int | None = None,
	actor_label: str = "system",
) -> dict[str, object]:
	"""Fill one squad from the shared, unassigned candidate pool."""
	for quota in position_quotas.values():
		values = (quota,) if isinstance(quota, int) else quota.values()
		if any(value < 0 for value in values):
			raise ValueError("Position quotas must be non-negative")
	requested_positions = [position for position, quota in position_quotas.items()
	                       if (quota if isinstance(quota, int) else sum(quota.values())) > 0]
	if len(requested_positions) > 1:
		raise ValueError("한 분대에는 같은 직책만 편성할 수 있습니다.")
	if db.get(Squad, squad_id) is None:
		raise ValueError(f"Squad {squad_id} not found")

	try:
		begin_assignment_write_lock(db)
		remaining = list(
			db.scalars(
				select(Person).where(
					*ASSIGNABLE_CONDITIONS,
					Person.squad_id.is_(None),
				)
			).all()
		)
		remaining = eligible_assignment_people(db, remaining)
		positions: dict[str, object] = {}
		assigned_total = 0
		assigned_people: list[Person] = []
		current_count = db.scalar(select(func.count()).select_from(Person).where(Person.squad_id == squad_id)) or 0
		space = max(0, squad_capacity(db, squad_id) - current_count)
		squad_group = {
			formation_group(member)
			for member in db.scalars(select(Person).where(Person.squad_id == squad_id)).all()
		}
		for position, quota_spec in position_quotas.items():
			quotas_by_category = {"전체": quota_spec} if isinstance(quota_spec, int) else quota_spec
			selected: list[AssignmentCandidate] = []
			for category, quota in quotas_by_category.items():
				candidates = [
					person for person in remaining
					if person.position == position
					and (category == "전체" or personnel_category(person.rank) == category)
				]
				ranked = rank_candidates_for_position(candidates, position)
				if branch_order:
					ranked = sorted(
						ranked,
						key=lambda candidate: (
							branch_order.index(candidate.person.branch)
							if candidate.person.branch in branch_order else len(branch_order),
						),
					)
				if not squad_group and ranked and quota > 0:
					squad_group.add(formation_group(ranked[0].person))
				selected.extend([candidate for candidate in ranked
				                 if formation_group(candidate.person) in squad_group][:quota])
			if not allow_branch_merge:
				selected = [candidate for candidate in selected if candidate.person.branch == branch_order[0]]
			assigned = []
			for candidate in selected:
				if len(assigned_people) >= space:
					break
				person = candidate.person
				person_group = formation_group(person)
				if squad_group and squad_group != {person_group}:
					raise ValueError("A squad cannot mix incompatible branches, personnel categories, 직책 or year bands")
				squad_group.add(person_group)
				person.squad_id = squad_id
				db.add(
					Assignment(
						person_id=person.military_number,
						squad_id=squad_id,
						assigned_date=date.today(),
						status="assigned",
					)
				)
				designate_for_assignment(db, person, squad_id, actor_user_id, actor_label)
				remaining.remove(person)
				assigned_people.append(person)
				assigned.append({"military_number": person.military_number, "name": person.name})
			assigned_total += len(assigned)
			requested = sum(quotas_by_category.values())
			positions[position] = {
				"requested": requested,
				"assigned": assigned,
				"shortfall": requested - len(assigned),
			}
		filled = [{**item, "squad_id": squad_id} for position in positions.values() for item in position["assigned"]]
		if filled:
			record_change(db, "assign", f"{squad_id}번 분대 직책별 채우기 {len(filled)}명", filled)
		result = {
			"squad_id": squad_id,
			"positions": positions,
			"total_requested": sum(
				quota if isinstance(quota, int) else sum(quota.values())
				for quota in position_quotas.values()
			),
			"total_assigned": assigned_total,
			"total_shortfall": sum(item["shortfall"] for item in positions.values()),
		}
		_audit_assignment(
			db, actor_user_id, actor_label, "assignment.fill_squad",
			{"total_assigned": 0},
			{"squad_id": squad_id, "total_assigned": assigned_total,
			 "total_shortfall": result["total_shortfall"]},
			assigned_people,
		)
		db.commit()
		return result
	except Exception:
		db.rollback()
		raise


def available_assignment_candidates(
	db: Session,
	position: str | None = None,
) -> dict[str, dict[str, list[dict[str, object]]]]:
	"""Return currently eligible, unassigned candidates grouped for the UI."""
	people = list(
		db.scalars(
			select(Person).where(
				*ASSIGNABLE_CONDITIONS,
				Person.squad_id.is_(None),
			)
		).all()
	)
	people = eligible_assignment_people(db, people)
	result = {branch: {category: [] for category in PERSONNEL_CATEGORIES} for branch in BRANCHES}
	positions = {position} if position else {person.position for person in people if person.position}
	for current_position in positions:
		for candidate in rank_candidates_for_position(
			[person for person in people if person.position == current_position],
			current_position,
		):
			if candidate.person.branch in result and candidate.personnel_category in result[candidate.person.branch]:
				result[candidate.person.branch][candidate.personnel_category].append({
					"military_number": candidate.person.military_number,
					"name": candidate.person.name,
					"position": current_position,
					"specialty": candidate.person.specialty,
					"service_year": candidate.person.service_year,
					"origin_type": candidate.person.origin_type,
					"personnel_category": candidate.personnel_category,
					"tier": candidate.tier,
				})
	return result


def confirm_assignment_selections(
	db: Session,
	selections: Iterable[tuple[str, int]],
	*,
	commit: bool = True,
	actor_user_id: int | None = None,
	actor_label: str = "system",
) -> dict[str, object]:
	"""Persist a reviewed assignment proposal as one atomic operation."""
	selection_list = list(selections)
	if len({person_id for person_id, _ in selection_list}) != len(selection_list):
		raise ValueError("The same person cannot be selected more than once")

	try:
		from user.app.services.person_status import assignment_blockers
		selected_people = [person for person_id, _ in selection_list
		                   if (person := db.get(Person, person_id)) is not None]
		blocked = assignment_blockers(db, selected_people)
		assigned = []
		selected_groups: dict[int, FormationGroup] = {}
		before: dict[int, int] = {}
		added: dict[int, int] = {}
		for person_id, squad_id in selection_list:
			if db.get(Squad, squad_id) is None:
				raise ValueError(f"Squad {squad_id} not found")
			person = db.get(Person, person_id)
			if person is None:
				raise ValueError(f"Person {person_id} not found")
			if person_id in blocked:
				raise ValueError(f"Person {person_id} is not eligible for assignment ({blocked[person_id]})")
			if person.squad_id is not None:
				raise ValueError(f"Person {person_id} is already assigned")
			person_group = formation_group(person)
			known_group = selected_groups.get(squad_id)
			if known_group is not None and known_group != person_group:
				raise ValueError("A squad cannot mix incompatible branches, personnel categories, 직책 or year bands")
			existing_groups = {
				formation_group(member)
				for member in db.scalars(select(Person).where(Person.squad_id == squad_id)).all()
			}
			if existing_groups and existing_groups != {person_group}:
				raise ValueError("A squad cannot mix incompatible branches, personnel categories, 직책 or year bands")
			if squad_id not in before:
				# 이 승인에서 넣기 전의 인원을 한 번만 센다(이후 추가분은 added로 센다).
				before[squad_id] = db.scalar(select(func.count()).select_from(Person).where(Person.squad_id == squad_id)) or 0
			if before[squad_id] + added.get(squad_id, 0) >= squad_capacity(db, squad_id):
				raise ValueError(f"{squad_id}번 분대는 정원({squad_capacity(db, squad_id)}명)이 찼습니다.")
			added[squad_id] = added.get(squad_id, 0) + 1
			selected_groups[squad_id] = person_group
			person.squad_id = squad_id
			db.add(
				Assignment(
					person_id=person_id,
					squad_id=squad_id,
					assigned_date=date.today(),
					status="assigned",
				)
			)
			designate_for_assignment(db, person, squad_id, actor_user_id, actor_label)
			assigned.append({"military_number": person_id, "name": person.name, "squad_id": squad_id})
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
	"""Move every reservist back to the temporary, unassigned pool."""
	try:
		assigned_people = list(db.scalars(select(Person).where(Person.squad_id.is_not(None))).all())
		for person in assigned_people:
			previous_squad = person.squad_id
			person.squad_id = None
			restore_on_release(db, person, previous_squad, actor_user_id, actor_label)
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


def auto_assign_people(
	db: Session,
	limit: int | None = None,
	actor_user_id: int | None = None,
	actor_label: str = "system",
) -> dict[str, object]:
	"""Distribute eligible people by compatible branch, category and the same position."""
	if limit is not None and limit < 1:
		raise ValueError("Assignment limit must be positive")

	try:
		begin_assignment_write_lock(db)
		reset_assignment_pool(db, actor_user_id, actor_label, commit=False)
		people = list(
			db.scalars(
				select(Person).where(*ASSIGNABLE_CONDITIONS).order_by(Person.military_number)
			).all()
		)
		squads = list(db.scalars(select(Squad).order_by(Squad.id)).all())
		if not squads:
			raise ValueError("No squads are available")

		people = eligible_assignment_people(db, people)
		groups: dict[FormationGroup, list[Person]] = {}
		for person in people:
			groups.setdefault(formation_group(person), []).append(person)

		def create_squad(parent_id: int | None = None) -> Squad:
			squad = Squad(name=f"자동편성 {len(squads) + 1}분대", description="자동 확장 편제")
			db.add(squad)
			db.flush()
			if parent_id is not None:
				db.add(OrganizationNode(parent_id=parent_id, kind="squad", name=squad.name,
								squad_id=squad.id, planned_strength=DEFAULT_SQUAD_CAPACITY))
			squads.append(squad)
			squad_counts[squad.id] = 0
			return squad

		position_order = {position: index for index, position in enumerate(POSITION_SPECIALTIES)}
		assigned: list[dict[str, object]] = []
		assigned_people: list[Person] = []
		assigned_count = 0
		squad_counts = {squad.id: 0 for squad in squads}
		initial_squads = list(squads)
		ordered_groups = sorted(groups.items(), key=lambda item: (
			item[0][0], item[0][1],
			position_order.get(item[0][2] or "", len(position_order)), item[0][2] or "", item[0][3] or "",
		))
		for group_index, (group, group_people) in enumerate(ordered_groups):
			group_squads = [initial_squads[group_index]] if group_index < len(initial_squads) else [create_squad()]
			parent_id = db.scalar(select(OrganizationNode.parent_id).where(
				OrganizationNode.squad_id == group_squads[0].id
			))
			ordered: list[AssignmentCandidate] = []
			for position in sorted(
				{person.position for person in group_people},
				key=lambda value: position_order.get(value or "", len(position_order)),
			):
				position_people = [person for person in group_people if person.position == position]
				ordered.extend(rank_candidates_for_position(position_people, position or ""))
			ordered.extend(
				AssignmentCandidate(person, classify_person_specialty(person, person.position or ""), group[1])
				for person in group_people
				if person.position is None
			)
			for candidate in ordered:
				if limit is not None and assigned_count >= limit:
					break
				if squad_counts[group_squads[-1].id] >= squad_capacity(db, group_squads[-1].id):
					group_squads.append(create_squad(parent_id))
				squad = group_squads[-1]
				person = candidate.person
				person.squad_id = squad.id
				assigned_people.append(person)
				squad_counts[squad.id] += 1
				db.add(
					Assignment(
						person_id=person.military_number,
						squad_id=squad.id,
						assigned_date=date.today(),
						status="assigned",
					)
				)
				designate_for_assignment(db, person, squad.id, actor_user_id, actor_label)
				assigned.append({
					"military_number": person.military_number,
					"name": person.name,
					"squad_id": squad.id,
					"branch": person.branch,
					"category": group[1],
					"position": person.position,
					"specialty": person.specialty,
					"tier": candidate.tier,
				})
				assigned_count += 1
		result = {"total_assigned": len(assigned), "assigned": assigned}
		if assigned:
			record_change(db, "assign", f"전체 자동 편성 {len(assigned)}명", [
				{key: item[key] for key in ("military_number", "name", "squad_id")} for item in assigned
			])
			_audit_assignment(
				db, actor_user_id, actor_label, "assignment.auto",
				{"total_assigned": 0}, {"total_assigned": len(assigned)},
				assigned_people,
			)
		db.commit()
		return result
	except Exception:
		db.rollback()
		raise


def recommend_squads_for_person(db: Session, person_id: str) -> list[dict[str, object]]:
	"""Recommend up to three compatible squads for an unassigned transfer-in."""
	person = db.get(Person, person_id)
	if person is None:
		raise ValueError(f"Person {person_id} not found")
	if person.squad_id is not None:
		raise ValueError(f"Person {person_id} is already assigned")
	return recommend_squads_for(db, person)


def transfer_assignment_recommendations(db: Session, transfer: object) -> dict[str, object]:
	"""Return compatible squad choices and the shared reason when none can take the person."""
	from user.app.models.transfer_intake import TransferIntake
	from user.app.schemas.transfer_intake import TransferPersonDetails

	if not isinstance(transfer, TransferIntake):
		raise ValueError("전입 신청을 찾을 수 없습니다.")
	person_data = TransferPersonDetails.model_validate(transfer.person_details).model_dump()
	person_data["military_number"] = transfer.military_number
	person = Person(**person_data)
	recommendations = recommend_squads_for(db, person)
	return {
		"eligible": bool(eligible_assignment_people(db, [person])),
		"recommendations": recommendations,
		"reason": None if recommendations else squad_recommendation_failure_reason(db, person),
	}


def squad_capacity(db: Session, squad_id: int) -> int:
	return db.scalar(select(OrganizationNode.planned_strength).where(OrganizationNode.squad_id == squad_id)) or DEFAULT_SQUAD_CAPACITY


def recommend_squads_for(
	db: Session,
	person: Person,
	exclude_squad_ids: Iterable[int] = (),
) -> list[dict[str, object]]:
	"""Rank compatible vacancies: fullest partial squads first, then empty squads in tree order."""
	if not eligible_assignment_people(db, [person]):
		return []
	group = formation_group(person)
	excluded = set(exclude_squad_ids)
	squad_nodes, unit_error = _matching_squad_ids(db, person, excluded)
	if unit_error:
		return []
	ordered_squad_ids = [node.squad_id for node in squad_nodes if node.squad_id is not None]
	if not ordered_squad_ids and not db.scalar(select(OrganizationNode.id).limit(1)):
		fallback_squads = list(db.scalars(select(Squad)))
		ordered_squad_ids = [
			squad.id for squad in sorted(fallback_squads, key=lambda item: _natural_name_key(item.name))
		]
	squads = {squad.id: squad for squad in db.scalars(
		select(Squad).where(Squad.id.in_(ordered_squad_ids))
	).all()} if ordered_squad_ids else {}
	candidates: list[dict[str, object]] = []
	for squad_id in ordered_squad_ids:
		squad = squads.get(squad_id)
		if squad is None:
			continue
		members = [member for member in squad.persons if member.military_number != person.military_number]
		capacity = squad_capacity(db, squad.id)
		if len(members) >= capacity:
			continue
		groups = {formation_group(member) for member in members}
		if groups and (
			len(groups) != 1
			or formation_group_mismatch(group, next(iter(groups))) is not None
		):
			continue
		position_count = sum(member.position == person.position for member in members)
		tier = classify_person_specialty(person, person.position or "")
		matching_specialty_count = sum(
			classify_person_specialty(member, person.position or "") == tier
			for member in members
			if member.position == person.position
		)
		candidates.append({
			"squad_id": squad.id,
			"squad_name": squad.name,
			"current_count": len(members),
			"capacity": capacity,
			"remaining_seats": capacity - len(members),
			"same_position_count": position_count,
			"same_tier_count": matching_specialty_count,
			"reason": (
				"군별·인원 구분·직책·연차 구간 호환 · "
				f"현재 {len(members)}/{capacity}명 · 빈자리 {capacity - len(members)}석"
			),
			"score": (0 if members else 1, capacity - len(members) if members else 0,
			          ordered_squad_ids.index(squad.id), -position_count, -matching_specialty_count),
		})
	return sorted(candidates, key=lambda item: item["score"])[:3]


def squad_recommendation_failure_reason(db: Session, person: Person) -> str | None:
	"""Explain why a person has no currently usable squad without changing eligibility."""
	from user.app.services.person_status import assignment_blockers, assignment_exclusion_reason

	blocker = assignment_blockers(db, [person]).get(person.military_number)
	if blocker:
		if "7년차 이상" in blocker.split(" · "):
			return "7년차 이상은 동원편성 대상이 아닙니다."
		return f"편성 자격 제외: {assignment_exclusion_reason(blocker) or '편성 확인 필요'}"
	nodes, unit_error = _matching_squad_ids(db, person, set())
	if unit_error:
		return unit_error
	if not nodes:
		if db.scalar(select(OrganizationNode.id).limit(1)):
			return "추가된 분대가 없습니다."
		return "분대가 없습니다."
	group = formation_group(person)
	squad_ids = [node.squad_id for node in nodes if node.squad_id is not None]
	squads = list(db.scalars(select(Squad).where(Squad.id.in_(squad_ids))).all())
	compatible_full = False
	mismatches: list[str] = []
	for squad in squads:
		members = list(squad.persons)
		capacity = squad_capacity(db, squad.id)
		groups = {formation_group(member) for member in members}
		if not groups or groups == {group}:
			if len(members) >= capacity:
				compatible_full = True
			else:
				return None
		else:
			mismatches.extend(
				mismatch for existing in groups
				if (mismatch := formation_group_mismatch(group, existing)) is not None
			)
	if compatible_full:
		return "호환 분대가 모두 만원입니다."
	for reason in ("직책 불일치", "연차 구간 불일치", "군별 불일치", "인원 구분 불일치"):
		if reason in mismatches:
			return f"호환 가능한 분대가 없습니다: {reason}."
	return "호환 가능한 빈 분대가 없습니다."


def squad_candidate_people(db: Session, squad_id: int) -> dict[str, object]:
	"""Return up to three shared auto-fill-ranked people per compatible group."""
	from user.app.services.organization import _root_node
	from user.app.services.person_status import assignment_blockers

	node = db.scalar(select(OrganizationNode).where(
		OrganizationNode.kind == "squad", OrganizationNode.squad_id == squad_id,
	))
	if node is None:
		raise ValueError("선택한 분대가 없습니다.")
	nodes, by_id, _ = _squad_tree_context(db)
	root = _root_node(by_id, node.id)
	members = list(db.scalars(select(Person).where(Person.squad_id == squad_id)
	                          .order_by(Person.military_number)))
	capacity = squad_capacity(db, squad_id)
	if len(members) >= capacity:
		return {"squad_id": squad_id, "squad_name": node.name, "current_count": len(members),
		        "capacity": capacity, "groups": [], "reason": "분대 정원이 가득 찼습니다."}
	member_groups = {formation_group(person) for person in members}
	if len(member_groups) > 1:
		return {"squad_id": squad_id, "current_count": len(members),
		        "capacity": capacity, "groups": [],
		        "reason": "분대의 군별·인원 구분·직책·연차 구간을 확인해야 합니다."}
	unassigned = list(db.scalars(select(Person).where(Person.squad_id.is_(None))
	                            .order_by(Person.military_number)))
	blockers = assignment_blockers(db, unassigned)
	from user.app.services.organization import _candidate_pool
	eligible, _, _ = _candidate_pool(root.name, unassigned, blockers)
	target_group = next(iter(member_groups), None)
	if target_group is not None:
		eligible = [person for person in eligible if formation_group(person) == target_group]
	ranked = rank_formation_candidates(eligible)
	grouped: dict[FormationGroup, list[dict[str, object]]] = {}
	for candidate in ranked:
		group = formation_group(candidate.person)
		rows = grouped.setdefault(group, [])
		if len(rows) >= 3:
			continue
		rows.append({
			"military_number": candidate.person.military_number,
			"name": candidate.person.name,
			"branch": candidate.person.branch,
			"category": candidate.personnel_category,
			"position": candidate.person.position,
			"service_year": candidate.person.service_year,
			"specialty": candidate.person.specialty,
			"tier": candidate.tier,
			"rank": len(rows) + 1,
			"reason": f"{len(rows) + 1}순위 · {candidate.tier} 주특기 · {candidate.person.service_year}년차",
		})
	return {
		"squad_id": squad_id,
		"squad_name": node.name,
		"current_count": len(members),
		"capacity": capacity,
		"groups": [
			{
				"branch": group[0], "category": group[1], "position": group[2],
				"year_band": group[3], "candidates": candidates,
			}
			for group, candidates in grouped.items()
		],
		"reason": None if grouped else "호환 가능한 편성 대상 인원이 없습니다.",
	}


def _position_mix(members: list[Person]) -> str:
	"""분대의 실제 직책 구성: "행정병 10 · 병기취급병 1". 비어 있으면 "빈 분대"."""
	counts: dict[str, int] = {}
	for member in members:
		position = member.position or "직책 미지정"
		counts[position] = counts.get(position, 0) + 1
	if not counts:
		return "빈 분대"
	return " · ".join(f"{position} {count}" for position, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])))


def reassign_person(
	db: Session, person_id: str, squad_id: int, *, commit: bool = True,
	actor_user_id: int | None = None, actor_label: str = "system",
) -> dict[str, object]:
	"""Move an assigned person to another squad in one transaction (재편성).

	Same rules as confirm_assignment_selections: the person must be assignable and the
	target squad must not mix branch, personnel category or position; it must also have room.
	"""
	try:
		person = db.get(Person, person_id)
		if person is None:
			raise ValueError(f"Person {person_id} not found")
		from user.app.services.person_status import assignment_blockers
		blocked = assignment_blockers(db, [person])
		if person_id in blocked:
			raise ValueError(f"Person {person_id} is not eligible for assignment ({blocked[person_id]})")
		if db.get(Squad, squad_id) is None:
			raise ValueError(f"Squad {squad_id} not found")
		if person.squad_id == squad_id:
			raise ValueError("이미 그 분대에 편성돼 있습니다.")
		members = [member for member in db.scalars(select(Person).where(Person.squad_id == squad_id)).all()]
		groups = {formation_group(member) for member in members}
		if groups and groups != {formation_group(person)}:
			raise ValueError("A squad cannot mix incompatible branches, personnel categories, 직책 or year bands")
		if len(members) >= squad_capacity(db, squad_id):
			raise ValueError("옮길 분대에 빈자리가 없습니다.")
		previous = person.squad_id
		db.query(Assignment).filter(Assignment.person_id == person_id).delete(synchronize_session=False)
		person.squad_id = squad_id
		db.add(Assignment(person_id=person_id, squad_id=squad_id, assigned_date=date.today(), status="assigned"))
		designate_for_assignment(db, person, squad_id, actor_user_id, actor_label)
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
) -> dict[str, dict[str, list[AssignmentCandidate]]]:
	"""Return candidates grouped by branch and soldier/officer category."""
	groups: dict[str, dict[str, list[AssignmentCandidate]]] = {
		branch_name: {category: [] for category in PERSONNEL_CATEGORIES}
		for branch_name in BRANCHES
	}
	for candidate in rank_candidates(people, position, branch):
		if candidate.person.branch in groups:
			groups[candidate.person.branch][candidate.personnel_category].append(candidate)
	return groups
