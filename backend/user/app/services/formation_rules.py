"""Shared squad-category formation rules.

Every formation path (auto-fill preview/confirm, drag-swap validation, manual assign,
reassign, transfers, per-person recommendations, squad candidates, training-schedule
category filtering and rollover) must use these functions so the decisions agree.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from user.app.models.annual_status import AnnualStatus
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import DEFAULT_SQUAD_CAPACITY, Squad

if TYPE_CHECKING:
    from user.app.services.ranking_rules import RankingRules

SQUAD_CATEGORIES = ("5~6년차", "7~8년차", "동원지정", "동원미지정")
CATEGORY_ORDER = {category: index for index, category in enumerate(SQUAD_CATEGORIES)}
# 동원지정/동원미지정 are shown with both the current 훈련 type and the older label.
CATEGORY_LABELS = {
    "동원지정": "동원지정 (동원훈련Ⅰ형 · 동원)",
    "동원미지정": "동원미지정 (동원훈련Ⅱ형 · 동미참)",
    "5~6년차": "5~6년차 (기본·작계훈련)",
    "7~8년차": "7~8년차",
}
SOLDIER_MOBILIZATION_YEARS = range(1, 5)
CADRE_MOBILIZATION_YEARS = range(1, 7)
CADRE_CATEGORIES = {"부사관", "장교"}

PRIORITY_CRITERIA = ("보병", "운전병", "기타")
LICENSE_CLASSES = ("대형", "중형", "소형")
LICENSE_ORDER = {value: index for index, value in enumerate(LICENSE_CLASSES)}
INFANTRY_POSITION = "보병"
DRIVER_POSITION = "운전병"
RIFLEMAN_POSITION = "소총수"
GROUP_ORDER = {
    ("육군", "병사"): 0, ("해군·해병대", "병사"): 1, ("공군", "병사"): 2,
}


def _blank(value: str | None) -> bool:
    return value is None or not value.strip()


def designation_kind(value: str | None) -> str | None:
    """Map stored aliases to one label; blank stays None, unknown values pass through."""
    if _blank(value):
        return None
    # Lazy: training imports assignment, which imports this module.
    from user.app.services.training import DESIGNATED, NON_DESIGNATED, PARTIAL_HOLD, STUDENT

    for aliases, label in ((DESIGNATED, "동원지정"), (NON_DESIGNATED, "동원미지정"),
                           (STUDENT, "학생예비군"), (PARTIAL_HOLD, "일부보류")):
        if value in aliases:
            return label
    return value.strip()


def resolved_designation(stored: str | None, current: str | None) -> str | None:
    """Use whichever value is present; a disagreement is a separate 동원 상태 확인 필요 blocker."""
    stored_kind, current_kind = designation_kind(stored), designation_kind(current)
    if stored_kind is not None and current_kind is not None and stored_kind != current_kind:
        return None
    return current_kind if current_kind is not None else stored_kind


def is_cadre(rank: str | None) -> bool:
    from user.app.services.assignment import personnel_category

    return personnel_category(rank) in CADRE_CATEGORIES


def mobilization_years(rank: str | None) -> range:
    return CADRE_MOBILIZATION_YEARS if is_cadre(rank) else SOLDIER_MOBILIZATION_YEARS


@dataclass(frozen=True)
class CategoryResult:
    category: str | None
    # A blocker label this rule adds (None when another rule already explains it).
    problem: str | None = None


def squad_category_for(
    rank: str | None, service_year: int | None, stored: str | None, current: str | None,
) -> CategoryResult:
    """Derive the squad category from 연차 and designation; never a stored training value."""
    if service_year is None or service_year < 1:
        return CategoryResult(None)
    if service_year >= 9:
        return CategoryResult(None, "9년차 이상")
    if service_year in mobilization_years(rank):
        stored_kind, current_kind = designation_kind(stored), designation_kind(current)
        if stored_kind is None and current_kind is None:
            return CategoryResult(None, "동원 구분 미등록")
        kind = resolved_designation(stored, current)
        if kind in {"동원지정", "동원미지정"}:
            return CategoryResult(kind)
        if kind is None or kind in {"학생예비군", "일부보류"}:
            # Conflicts, students and partial holds already have their own blockers.
            return CategoryResult(None)
        return CategoryResult(None, "동원 구분 확인 필요")
    if 5 <= service_year <= 6:
        return CategoryResult("5~6년차")
    return CategoryResult("7~8년차")


def current_year_designations(db: Session, people: Iterable[Person]) -> dict[str, str | None]:
    """Read the current-year annual_status designation for each person (no writes)."""
    keys = [(person.military_number, person.service_year) for person in people
            if person.service_year is not None]
    if not keys:
        return {}
    result: dict[str, str | None] = {}
    for start in range(0, len(keys), 400):
        chunk = keys[start:start + 400]
        for row in db.execute(select(
            AnnualStatus.person_id, AnnualStatus.mobilization_status,
        ).where(tuple_(AnnualStatus.person_id, AnnualStatus.service_year).in_(chunk))):
            result[row.person_id] = row.mobilization_status
    return result


def person_categories(db: Session, people: Iterable[Person]) -> dict[str, str | None]:
    people = list(people)
    current = current_year_designations(db, people)
    return {
        person.military_number: squad_category_for(
            person.rank, person.service_year, person.mobilization_status,
            current.get(person.military_number),
        ).category
        for person in people
    }


FormationGroup = tuple[str, str, str | None]


def branch_group(branch: str | None) -> str:
    return "해군·해병대" if branch in {"해군", "해병대"} else (branch or "")


def formation_group(person: Person, category: str | None) -> FormationGroup:
    """What must still match inside a squad: 군별 group, 인원 구분 and squad category (직책 may mix)."""
    from user.app.services.assignment import personnel_category

    return branch_group(person.branch), personnel_category(person.rank), category


def formation_group_mismatch(left: FormationGroup, right: FormationGroup) -> str | None:
    if left[2] != right[2]:
        return "분대 구분 불일치"
    if left[0] != right[0]:
        return "군별 불일치"
    if left[1] != right[1]:
        return "인원 구분 불일치"
    return None


def group_order(group: FormationGroup) -> int:
    if group[1] == "부사관":
        return 3
    if group[1] == "장교":
        return 4
    return GROUP_ORDER.get((group[0], group[1]), 5)


def _normalized_unit(value: str | None) -> str:
    return unicodedata.normalize("NFC", value.strip()) if value else ""


@dataclass(frozen=True)
class SquadInfo:
    squad_id: int
    node_id: int
    name: str
    path: str
    category: str | None
    capacity: int
    root_name: str
    order_index: int


@dataclass(frozen=True)
class TargetSquad:
    squad: SquadInfo
    current: int
    remaining: int

    def as_dict(self) -> dict[str, object]:
        state = "부분 편성" if self.current else "빈 분대"
        return {
            "squad_id": self.squad.squad_id, "node_id": self.squad.node_id,
            "squad_name": self.squad.name, "path": self.squad.path,
            "category": self.squad.category, "current_count": self.current,
            "capacity": self.squad.capacity, "remaining_seats": self.remaining,
            "reason": (f"{self.squad.category} 분대 · {state} · 현재 {self.current}/"
                       f"{self.squad.capacity}명 · 빈자리 {self.remaining}석"),
        }


def squad_capacity_of(node: OrganizationNode | None) -> int:
    """The one place a squad's capacity is read (configured planned_strength, default 11)."""
    return (node.planned_strength if node is not None and node.planned_strength else DEFAULT_SQUAD_CAPACITY)


def ordered_squad_infos(db: Session) -> list[SquadInfo]:
    """Squads in numeric hierarchy order: 직속 분대 → 중대 → 소대 → 분대, never node IDs."""
    from user.app.services.assignment import _natural_name_key

    nodes = list(db.scalars(select(OrganizationNode)))
    by_id = {node.id: node for node in nodes}
    squads = {squad.id: squad for squad in db.scalars(select(Squad))}
    sibling_order = {"root": 0, "squad": 1, "company": 2, "platoon": 3}

    def path_of(node: OrganizationNode) -> list[OrganizationNode]:
        path: list[OrganizationNode] = []
        current: OrganizationNode | None = node
        seen: set[int] = set()
        while current is not None:
            if current.id in seen:
                raise ValueError("편제 트리에 순환 참조가 있습니다.")
            seen.add(current.id)
            path.append(current)
            current = by_id.get(current.parent_id) if current.parent_id is not None else None
        return list(reversed(path))

    entries = []
    for node in nodes:
        if node.kind != "squad" or node.squad_id is None or node.squad_id not in squads:
            continue
        path = path_of(node)
        if path[0].kind != "root":
            continue
        key = tuple((sibling_order.get(part.kind, 9), _natural_name_key(part.name)) for part in path)
        entries.append((key, node, path))
    entries.sort(key=lambda item: item[0])
    return [
        SquadInfo(
            squad_id=node.squad_id, node_id=node.id, name=node.name,
            path=" > ".join(part.name for part in path[1:]),
            category=squads[node.squad_id].category, capacity=squad_capacity_of(node),
            root_name=path[0].name, order_index=index,
        )
        for index, (_, node, path) in enumerate(entries)
    ]


@dataclass
class PlacementContext:
    """Everything placement decisions read, loaded once per request."""

    squads: dict[int, SquadInfo]
    ordered: list[SquadInfo]
    categories: dict[str, str | None]
    blockers: dict[str, str]
    members: dict[int, list[Person]]
    _groups: dict[str, FormationGroup] = field(default_factory=dict)

    @classmethod
    def load(cls, db: Session, people: Iterable[Person] = ()) -> "PlacementContext":
        from user.app.services.person_status import assignment_blockers

        ordered = ordered_squad_infos(db)
        assigned = list(db.scalars(select(Person).where(Person.squad_id.is_not(None))
                                   .order_by(Person.military_number)))
        members: dict[int, list[Person]] = {info.squad_id: [] for info in ordered}
        for person in assigned:
            members.setdefault(person.squad_id, []).append(person)
        extra = [person for person in people if person.squad_id is None]
        everyone = {person.military_number: person for person in [*assigned, *extra]}
        population = list(everyone.values())
        return cls(
            squads={info.squad_id: info for info in ordered}, ordered=ordered,
            categories=person_categories(db, population),
            blockers=assignment_blockers(db, population),
            members=members,
        )

    def add_people(self, db: Session, people: Iterable[Person]) -> None:
        """Include people loaded after the context (e.g. a pending transfer)."""
        from user.app.services.person_status import assignment_blockers

        people = [person for person in people if person.military_number not in self.categories]
        if not people:
            return
        self.categories.update(person_categories(db, people))
        self.blockers.update(assignment_blockers(db, people))

    def category(self, person: Person) -> str | None:
        return self.categories.get(person.military_number)

    def group(self, person: Person) -> FormationGroup:
        key = person.military_number
        if key not in self._groups:
            self._groups[key] = formation_group(person, self.category(person))
        return self._groups[key]

    def exclusion(self, person: Person) -> str | None:
        """Unit mismatch first (fail closed), then the shared eligibility reason."""
        from user.app.services.person_status import assignment_exclusion_reason

        roots = {info.root_name for info in self.ordered}
        blocker = self.blockers.get(person.military_number)
        if blocker and "9년차 이상" in blocker.split(" · "):
            return "9년차 이상"
        if roots and _normalized_unit(person.unit) not in {_normalized_unit(name) for name in roots}:
            return "소속 불일치"
        if blocker:
            return assignment_exclusion_reason(blocker) or "편성 확인 필요"
        return None

    def placement_error(
        self, person: Person, squad_id: int,
        members: Mapping[int, list[Person]] | None = None,
    ) -> str | None:
        """Return the first failed rule for placing person in squad_id, or None."""
        from user.app.services.person_status import assignment_exclusion_reason

        info = self.squads.get(squad_id)
        if info is None:
            return "분대 없음"
        if _normalized_unit(person.unit) != _normalized_unit(info.root_name):
            return f"소속 불일치 (인원: {person.unit or '미등록'} / 편제: {info.root_name})"
        blocker = self.blockers.get(person.military_number)
        if blocker:
            return f"편성 자격 제외: {assignment_exclusion_reason(blocker) or '편성 확인 필요'}"
        if info.category is None:
            return "분대 구분 미지정"
        category = self.category(person)
        if category != info.category:
            return f"분대 구분 불일치 (분대: {info.category} / 인원: {category or '미정'})"
        squad_members = [member for member in (members or self.members).get(squad_id, [])
                         if member.military_number != person.military_number]
        group = self.group(person)
        for member in squad_members:
            mismatch = formation_group_mismatch(group, self.group(member))
            if mismatch == "군별 불일치":
                return f"군별 불일치 (분대: {self.group(member)[0]} / 인원: {group[0]})"
            if mismatch == "인원 구분 불일치":
                return f"인원 구분 불일치 (분대: {self.group(member)[1]} / 인원: {group[1]})"
        if len(squad_members) >= info.capacity:
            return f"정원 초과 ({len(squad_members)}/{info.capacity}명)"
        return None

    def ordered_targets(
        self, person: Person, members: Mapping[int, list[Person]] | None = None,
        *, exclude: Iterable[int] = (), within: set[int] | None = None,
    ) -> list[TargetSquad]:
        """The one ordering of target squads used by auto-fill, transfers, recommendations and swaps.

        Only squads of the person's category with an open seat qualify. Partly filled squads
        come first by fewest remaining seats, then empty squads; numeric hierarchy order breaks
        ties and orders the empty squads.
        """
        current_members = members or self.members
        excluded = set(exclude)
        targets: list[TargetSquad] = []
        for info in self.ordered:
            if info.squad_id in excluded or (within is not None and info.squad_id not in within):
                continue
            if self.placement_error(person, info.squad_id, current_members) is not None:
                continue
            count = sum(member.military_number != person.military_number
                        for member in current_members.get(info.squad_id, []))
            targets.append(TargetSquad(info, count, info.capacity - count))
        return sorted(targets, key=lambda target: (
            0 if target.current else 1,
            target.remaining if target.current else 0,
            target.squad.order_index,
        ))

    def target_failure(
        self, person: Person, members: Mapping[int, list[Person]] | None = None,
        *, within: set[int] | None = None,
    ) -> dict[str, str] | None:
        """Name the rule that leaves a person without any squad (None when one exists)."""
        if self.ordered_targets(person, members, within=within):
            return None
        scoped = [info for info in self.ordered if within is None or info.squad_id in within]
        if not scoped:
            return {"rule": "분대 없음", "detail": "추가된 분대가 없습니다. 분대를 추가하세요."}
        exclusion = self.exclusion(person)
        if exclusion == "소속 불일치":
            roots = ", ".join(sorted({info.root_name for info in scoped}))
            return {"rule": "소속 불일치",
                    "detail": f"인원 소속 '{person.unit or '미등록'}'이 편제 '{roots}'와 다릅니다."}
        if exclusion is not None:
            return {"rule": "자격 제외", "detail": f"편성 자격 제외: {exclusion}"}
        category = self.category(person)
        same_category = [info for info in scoped if info.category == category]
        if not same_category:
            return {"rule": "분대 구분 불일치",
                    "detail": f"'{category}' 구분 분대가 없습니다. 분대 구분을 지정하거나 분대를 추가하세요."}
        errors = [self.placement_error(person, info.squad_id, members) or "" for info in same_category]
        for rule in ("군별 불일치", "인원 구분 불일치"):
            if errors and all(error.startswith((rule, "정원 초과")) for error in errors) and any(
                error.startswith(rule) for error in errors
            ):
                return {"rule": rule, "detail": f"'{category}' 분대가 모두 다른 {rule[:-4]}으로 편성되었거나 정원이 찼습니다."}
        return {"rule": "정원 초과", "detail": f"'{category}' 구분 호환 분대가 모두 정원이 찼습니다."}


def validate_cadre_priority(value: Iterable[str]) -> tuple[str, ...]:
    order = tuple(value)
    if len(order) != len(PRIORITY_CRITERIA) or set(order) != set(PRIORITY_CRITERIA):
        raise ValueError(
            "부사관·장교 순위 기준은 "
            + "/".join(PRIORITY_CRITERIA)
            + "를 1·2·3순위에 하나씩 중복 없이 지정해야 합니다."
        )
    return order


def saved_cadre_priority(node: OrganizationNode | None) -> tuple[str, ...] | None:
    """Legacy saved 부사관·장교 order; only read to derive the default ranking rules."""
    if node is None or not node.cadre_priority:
        return None
    try:
        return validate_cadre_priority(json.loads(node.cadre_priority))
    except (ValueError, TypeError):
        return None


@dataclass(frozen=True)
class RankedCandidate:
    person: Person
    priority: int
    criterion: str
    tier: str
    reason: str
    key: tuple
    label: str = ""

    def as_dict(self) -> dict[str, object]:
        return {"priority": self.priority, "priority_label": self.label or f"{self.priority}순위",
                "criterion": self.criterion, "tier": self.tier, "reason": self.reason}


def rank_candidate(person: Person, rules: RankingRules | None = None) -> RankedCandidate:
    """The one 1·2·3순위·기타 rule for every list, driven by the 동대's ranking rules.

    Key: tier, 소총수 last, item order in the tier, the item's sub-order, then 연차 and 군번.
    """
    from user.app.services.assignment import (
        classify_person_specialty, is_priority_medic_origin, personnel_category, specialty_priority,
    )
    from user.app.services.ranking_rules import DEFAULT_RULES, TIER_LABELS, match_rule, rule_group_for

    rules = rules or DEFAULT_RULES
    match = match_rule(rules, person, rule_group_for(personnel_category(person.rank)))
    priority = match.tier + 1
    label = TIER_LABELS[match.tier]
    position = person.position or ""
    tier = classify_person_specialty(person, position)
    year = person.service_year if person.service_year is not None else 0
    license_class = (person.driver_license_class or "").strip()
    sub_order = match.item.sub_order if match.item else "fit"
    if sub_order in {"year_desc", "year_asc"}:
        within: tuple = (-year if sub_order == "year_desc" else year,)
        detail = f"{match.label} · {year}년차"
    elif sub_order in {"license_desc", "license_asc"}:
        rank = LICENSE_ORDER.get(license_class)
        if rank is not None and sub_order == "license_asc":
            rank = len(LICENSE_ORDER) - 1 - rank
        within = (len(LICENSE_ORDER) if rank is None else rank,)
        detail = f"{match.label} {license_class or '면허 미등록'}"
    else:
        medic_first = 0 if position == "의무병" and is_priority_medic_origin(person) else 1
        within = (medic_first, specialty_priority(tier))
        prefix = f"{match.label} · " if match.item else ""
        detail = f"{prefix}{position or '직책 미등록'} · {tier} 주특기"
    within = (*within, 0, 0, 0)[:3]
    rifleman_last = 1 if position == RIFLEMAN_POSITION else 0
    key = (priority, rifleman_last, match.index, *within, -year, person.military_number)
    return RankedCandidate(person, priority, match.label, tier, f"{label} · {detail}", key, label)


def rank_people(
    people: Iterable[Person], rules: RankingRules | Callable[[Person], RankingRules] | None = None,
) -> list[RankedCandidate]:
    """Sort with one rule set, or with a per-person resolver (each person's own 동대 rules)."""
    resolve = rules if callable(rules) else (lambda _person: rules)
    return sorted((rank_candidate(person, resolve(person)) for person in people), key=lambda item: item.key)

def designation_value(stored: str | None, current: str | None) -> str | None:
    """The raw designation the training rules read: current-year value first, then stored."""
    return current if not _blank(current) else (stored if not _blank(stored) else None)


def _training_types(people: list[Person], current: dict[str, str | None]) -> dict[str, str]:
    from user.app.services.training import training_plan

    result: dict[str, str] = {}
    for person in people:
        plan = []
        if person.service_year is not None and person.service_year >= 0:
            plan = training_plan(
                person.service_year,
                designation_value(person.mobilization_status, current.get(person.military_number)),
                person.branch, person.rank, person.position,
            )
        result[person.military_number] = " + ".join(str(item["name"]) for item in plan) or "훈련 없음"
    return result


def formation_columns(db: Session, people: Iterable[Person]) -> dict[str, dict[str, object]]:
    """Optional roster columns: the person's squad category, their squad's category and training type.

    All read-only views of 연차 and designation; nothing here is stored as a training value.
    """
    people = list(people)
    current = current_year_designations(db, people)
    types = _training_types(people, current)
    squad_ids = {person.squad_id for person in people if person.squad_id is not None}
    squad_categories = dict(db.execute(select(Squad.id, Squad.category).where(Squad.id.in_(squad_ids))).all()) \
        if squad_ids else {}
    result: dict[str, dict[str, object]] = {}
    for person in people:
        category = squad_category_for(
            person.rank, person.service_year, person.mobilization_status, current.get(person.military_number),
        ).category
        squad_category = squad_categories.get(person.squad_id) if person.squad_id is not None else None
        result[person.military_number] = {
            "formation_category": category,
            "formation_category_label": CATEGORY_LABELS.get(category or ""),
            "squad_category": squad_category,
            "squad_category_label": CATEGORY_LABELS.get(squad_category or ""),
            "training_type": types[person.military_number],
        }
    return result


def training_info(db: Session, people: Iterable[Person]) -> dict[str, dict[str, object]]:
    """Read-only training type and 이수/필요/잔여 hours from the existing training services."""
    from user.app.services.training_summary import current_year_hours

    people = list(people)
    current = current_year_designations(db, people)
    types = _training_types(people, current)
    hours = current_year_hours(db, people)
    result: dict[str, dict[str, object]] = {}
    for person in people:
        year = hours.get(person.military_number)
        result[person.military_number] = {
            "training_type": types[person.military_number],
            "required_hours": year.required if year else None,
            "completed_hours": year.completed if year else None,
            "remaining_hours": year.remaining if year else None,
        }
    return result
