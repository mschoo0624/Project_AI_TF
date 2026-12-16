"""Editable unit hierarchy and scoped, non-destructive vacancy filling."""
from __future__ import annotations

import json
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date
from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from user.app.models.assignment import Assignment
from user.app.models.audit_log import AuditLog
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import DEFAULT_SQUAD_CAPACITY, Squad
from user.app.services.assignment import (
    begin_assignment_write_lock, personnel_category, place_person,
)
from user.app.services.audit import record_change
from user.app.services.formation_rules import (
    CATEGORY_LABELS, CATEGORY_ORDER, DRIVER_POSITION, SQUAD_CATEGORIES, PlacementContext, RankedCandidate,
    _normalized_unit, group_order, person_categories, rank_people, training_info,
)
from user.app.services.ranking_rules import TIER_LABELS, RankingRules, rules_for_root

KINDS = {"root", "company", "platoon", "squad"}
ALLOWED_CHILDREN = {
    "root": {"company", "platoon", "squad"},
    "company": {"platoon", "squad"},
    "platoon": {"squad"},
    "squad": set(),
}


class FormationPreviewChanged(ValueError):
    """The formation pool or target squads changed after preview."""


def _audit_organization(
    db: Session,
    actor_user_id: int | None,
    actor_label: str,
    action: str,
    node_id: int | None,
    before: dict[str, object] | None,
    after: dict[str, object] | None,
) -> None:
    db.add(AuditLog(
        user_id=actor_user_id,
        action=action,
        table_name="organization_node",
        record_id=node_id,
        entity_key=str(node_id) if node_id is not None else None,
        actor_label=actor_label,
        before_data=json.dumps(before, ensure_ascii=False, sort_keys=True) if before is not None else None,
        after_data=json.dumps(after, ensure_ascii=False, sort_keys=True) if after is not None else None,
        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
    ))


def _nodes(db: Session) -> dict[int, OrganizationNode]:
    return {node.id: node for node in db.scalars(select(OrganizationNode).order_by(OrganizationNode.id)).all()}


def _descendants(nodes: dict[int, OrganizationNode], node_id: int) -> list[OrganizationNode]:
    result: list[OrganizationNode] = []
    def visit(current: int) -> None:
        for node in nodes.values():
            if node.parent_id == current:
                result.append(node)
                visit(node.id)
    visit(node_id)
    return result


def _get(nodes: dict[int, OrganizationNode], node_id: int) -> OrganizationNode:
    node = nodes.get(node_id)
    if node is None:
        raise ValueError("선택한 편제 단위가 없습니다.")
    return node


def _root_node(nodes: dict[int, OrganizationNode], node_id: int) -> OrganizationNode:
    current = _get(nodes, node_id)
    visited: set[int] = set()
    while current.kind != "root":
        if current.id in visited or current.parent_id is None:
            raise ValueError("선택한 편제에 동대 최상위 편제가 없습니다.")
        visited.add(current.id)
        parent = nodes.get(current.parent_id)
        if parent is None:
            raise ValueError("선택한 편제의 상위 단위를 찾을 수 없습니다.")
        current = parent
    return current


def release_members(db: Session, selected_id: int, person_id: str | None = None,
                    person_ids: list[str] | None = None,
                    actor_user_id: int | None = None, actor_label: str = "system") -> dict[str, int]:
    """Release current members only within the selected unit and its descendants."""
    nodes = _nodes(db)
    selected = _get(nodes, selected_id)
    squad_ids = [node.squad_id for node in [selected, *_descendants(nodes, selected_id)]
                 if node.squad_id is not None]
    query = select(Person).where(Person.squad_id.in_(squad_ids))
    if person_id is not None and person_ids is not None:
        raise ValueError("해제할 인원 목록을 하나만 지정하세요.")
    requested = set(person_ids) if person_ids is not None else ({person_id} if person_id is not None else None)
    if requested is not None:
        if not requested or any(not value.strip() for value in requested):
            raise ValueError("해제할 인원을 선택하세요.")
        query = query.where(Person.military_number.in_(requested))
    try:
        people = list(db.scalars(query).all())
        if requested is not None and {person.military_number for person in people} != requested:
            raise ValueError("선택한 부대에 편성된 인원이 아닙니다.")
        released: list[dict[str, object]] = []
        for person in people:
            db.execute(delete(Assignment).where(
                Assignment.person_id == person.military_number,
                Assignment.squad_id == person.squad_id,
            ))
            released.append({"military_number": person.military_number, "name": person.name,
                             "squad_id": person.squad_id})
            person.squad_id = None
        if released:
            scope = "" if selected.kind == "root" else f"{selected.name} "
            record_change(db, "release", f"{scope}편성 해제 {len(released)}명", released)
        if people:
            _audit_organization(
                db, actor_user_id, actor_label, "organization.release_members", selected_id,
                {"member_count": len(people)}, {"released_count": len(people)},
            )
        db.commit()
        return {"released_count": len(people)}
    except Exception:
        db.rollback()
        raise


def hierarchy(db: Session) -> list[dict[str, object]]:
    """Flat tree records; aggregate actual memberships without assuming unknown quotas."""
    nodes = _nodes(db)
    counts = dict(db.execute(select(Person.squad_id, func.count()).where(
        Person.squad_id.is_not(None),
    ).group_by(Person.squad_id)).all())
    children: dict[int | None, list[OrganizationNode]] = defaultdict(list)
    for node in nodes.values():
        children[node.parent_id].append(node)
    review = squad_review_counts(db)
    categories = dict(db.execute(select(Squad.id, Squad.category)).all())
    review_totals: dict[int, int] = {}

    def review_total(node: OrganizationNode) -> int:
        if node.id not in review_totals:
            review_totals[node.id] = review.get(node.squad_id, 0) + sum(
                review_total(child) for child in children[node.id])
        return review_totals[node.id]

    totals: dict[int, tuple[int, int | None, int | None, int | None]] = {}

    def aggregate(node: OrganizationNode) -> tuple[int, int | None, int | None, int | None]:
        if node.id in totals:
            return totals[node.id]
        total = counts.get(node.squad_id, 0)
        planned = actual = shortage = None
        if node.kind == "squad" and node.squad_id is not None:
            planned = node.planned_strength or DEFAULT_SQUAD_CAPACITY
            actual = min(total, planned)
            shortage = max(0, planned - total)
        for child in children[node.id]:
            child_total, child_planned, child_actual, child_shortage = aggregate(child)
            total += child_total
            if child_planned is not None:
                planned = (planned or 0) + child_planned
                actual = (actual or 0) + child_actual
                shortage = (shortage or 0) + child_shortage
        totals[node.id] = (total, planned, actual, shortage)
        return totals[node.id]

    results: list[dict[str, object]] = []
    for node in nodes.values():
        # Overfill in one squad must not hide a vacancy in a different squad.
        total, planned, planned_actual, shortage = aggregate(node)
        category = categories.get(node.squad_id) if node.squad_id is not None else None
        review_count = review_total(node)
        results.append({
            "id": node.id, "parent_id": node.parent_id, "kind": node.kind,
            "name": node.name,
            "squad_id": node.squad_id, "person_count": total,
            "planned_strength": planned, "planned_actual": planned_actual, "shortfall": shortage,
            "category": category,
            "category_label": CATEGORY_LABELS.get(category or ""),
            "review_count": review_count,
            "fill_state": _fill_state(total, planned, review_count),
        })
    return results


def _fill_state(total: int, planned: int | None, review_count: int) -> str:
    """empty (gray) · partial (amber) · full (green) · attention (red: overfilled or 확인 필요)."""
    if review_count or (planned is not None and total > planned):
        return "attention"
    if total == 0:
        return "empty"
    if planned is not None and total >= planned:
        return "full"
    return "partial"


def squad_review_counts(db: Session) -> dict[int, int]:
    """Members per squad who need 편성 확인 (blocked, category mismatch or mixed group)."""
    context = PlacementContext.load(db)
    result: dict[int, int] = {}
    for squad_id, members in context.members.items():
        info = context.squads.get(squad_id)
        groups = {context.group(member)[:2] for member in members}
        count = 0
        for member in members:
            if (context.blockers.get(member.military_number) or len(groups) > 1
                    or info is None or context.category(member) != info.category):
                count += 1
        if count:
            result[squad_id] = count
    return result


def create_unit(
    db: Session, parent_id: int, kind: str, name: str,
    actor_user_id: int | None = None, actor_label: str = "system",
) -> OrganizationNode:
    nodes = _nodes(db)
    parent = _get(nodes, parent_id)
    name = name.strip()
    if kind not in KINDS or kind not in ALLOWED_CHILDREN[parent.kind]:
        raise ValueError("이 위치에 해당 편제 단위를 추가할 수 없습니다.")
    if not name or len(name) > 100:
        raise ValueError("이름은 1~100자여야 합니다.")
    try:
        squad_id: int | None = None
        if kind == "squad":
            squad = Squad(name=name)
            db.add(squad)
            db.flush()
            squad_id = squad.id
        node = OrganizationNode(parent_id=parent_id, kind=kind, name=name,
                                squad_id=squad_id, planned_strength=DEFAULT_SQUAD_CAPACITY if kind == "squad" else None)
        db.add(node)
        db.flush()
        _audit_organization(
            db, actor_user_id, actor_label, "organization.create", node.id, None,
            {"parent_id": parent_id, "kind": kind, "name": name, "squad_id": squad_id},
        )
        db.commit()
        db.refresh(node)
        return node
    except Exception:
        db.rollback()
        raise


def rename_unit(
    db: Session, node_id: int, name: str,
    actor_user_id: int | None = None, actor_label: str = "system",
) -> None:
    node = _get(_nodes(db), node_id)
    name = name.strip()
    if not name or len(name) > 100:
        raise ValueError("이름은 1~100자여야 합니다.")
    try:
        previous_name = node.name
        node.name = name
        if node.squad_id is not None:
            squad = db.get(Squad, node.squad_id)
            if squad is not None:
                squad.name = name
            _audit_organization(
                db, actor_user_id, actor_label, "organization.rename", node_id,
                {"name": previous_name}, {"name": name},
            )
        db.commit()
    except Exception:
        db.rollback()
        raise


def move_unit(
    db: Session, node_id: int, parent_id: int,
    actor_user_id: int | None = None, actor_label: str = "system",
) -> None:
    nodes = _nodes(db)
    node, parent = _get(nodes, node_id), _get(nodes, parent_id)
    if parent_id == node_id or parent_id in {child.id for child in _descendants(nodes, node_id)}:
        raise ValueError("편제 단위를 자기 자신 또는 하위 단위로 이동할 수 없습니다.")
    if node.kind == "root" or node.kind not in ALLOWED_CHILDREN[parent.kind]:
        raise ValueError("해당 편제 단위를 이 위치로 이동할 수 없습니다.")
    try:
        previous_parent_id = node.parent_id
        node.parent_id = parent_id
        _audit_organization(
            db, actor_user_id, actor_label, "organization.move", node_id,
            {"parent_id": previous_parent_id}, {"parent_id": parent_id},
        )
        db.commit()
    except Exception:
        db.rollback()
        raise


def delete_unit(
    db: Session, node_id: int,
    actor_user_id: int | None = None, actor_label: str = "system",
) -> None:
    nodes = _nodes(db)
    node = _get(nodes, node_id)
    if node.kind == "root":
        raise ValueError("최상위 편제는 삭제할 수 없습니다.")
    if any(child.parent_id == node_id for child in nodes.values()):
        raise ValueError("하위 단위를 먼저 다른 편제로 이동하거나 삭제하세요.")
    if node.squad_id is not None:
        if db.scalar(select(Person.military_number).where(Person.squad_id == node.squad_id).limit(1)):
            raise ValueError("인원이 배정된 분대는 삭제할 수 없습니다.")
        if db.scalar(select(Assignment.id).where(Assignment.squad_id == node.squad_id).limit(1)):
            raise ValueError("배정 이력이 있는 분대는 삭제할 수 없습니다.")
    try:
        deleted_snapshot = {
            "parent_id": node.parent_id, "kind": node.kind, "name": node.name,
            "squad_id": node.squad_id,
        }
        if node.squad_id is not None:
            squad = db.get(Squad, node.squad_id)
            db.delete(node)
            db.flush()
            if squad is not None:
                db.delete(squad)
        else:
            db.delete(node)
        _audit_organization(
            db, actor_user_id, actor_label, "organization.delete", node_id,
            deleted_snapshot, None,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

def _scope(db: Session, selected_id: int) -> tuple[OrganizationNode, OrganizationNode, set[int], list[int]]:
    nodes = _nodes(db)
    selected = _get(nodes, selected_id)
    root = _root_node(nodes, selected_id)
    scope_nodes = [selected, *_descendants(nodes, selected_id)]
    squad_ids = {node.squad_id for node in scope_nodes if node.kind == "squad" and node.squad_id is not None}
    return selected, root, squad_ids, sorted(node.id for node in scope_nodes)


def _copy_members(context: PlacementContext) -> dict[int, list[Person]]:
    return {squad_id: list(members) for squad_id, members in context.members.items()}


def plan_vacancies(
    db: Session, selected_id: int, people: list[Person] | None = None,
    rules: RankingRules | None = None, context: PlacementContext | None = None,
) -> dict[str, object]:
    """Dry-run the scoped auto-fill with the shared ranking and target ordering (no writes).

    People are processed by squad category (5~6년차, 7~8년차, 동원지정, 동원미지정), then
    compatible group, then 1·2·3순위·기타 under the 동대's ranking rules; each goes to the
    first squad of the shared ordering.
    """
    _, root, scope_ids, _ = _scope(db, selected_id)
    if not scope_ids:
        raise ValueError("선택한 단위에 분대가 없습니다. 분대를 추가하세요.")
    population = people if people is not None else list(
        db.scalars(select(Person).order_by(Person.military_number)))
    unassigned = [person for person in population if person.squad_id is None]
    context = context or PlacementContext.load(db, unassigned)
    context.add_people(db, unassigned)
    rules = rules or rules_for_root(root)
    excluded: dict[str, str] = {}
    available: list[Person] = []
    for person in unassigned:
        reason = context.exclusion(person)
        if reason is None:
            available.append(person)
        else:
            excluded[person.military_number] = reason
    ranked = rank_people(available, rules)
    ranking = {item.person.military_number: item for item in ranked}
    members = _copy_members(context)
    planned: list[tuple[Person, int]] = []
    for item in sorted(ranked, key=lambda item: (
        CATEGORY_ORDER.get(context.category(item.person) or "", 9),
        group_order(context.group(item.person)), item.key,
    )):
        targets = context.ordered_targets(item.person, members, within=scope_ids)
        if not targets:
            continue
        squad_id = targets[0].squad.squad_id
        members.setdefault(squad_id, []).append(item.person)
        planned.append((item.person, squad_id))
    planned_ids = {person.military_number for person, _ in planned}
    unplaced: dict[str, str] = {}
    for person in available:
        if person.military_number not in planned_ids:
            failure = context.target_failure(person, members, within=scope_ids)
            unplaced[person.military_number] = failure["rule"] if failure else "편성 확인 필요"
    vacancies_before = sum(max(0, context.squads[squad_id].capacity - len(context.members.get(squad_id, [])))
                           for squad_id in scope_ids if squad_id in context.squads)
    shortfall = sum(max(0, context.squads[squad_id].capacity - len(members.get(squad_id, [])))
                    for squad_id in scope_ids if squad_id in context.squads)
    return {
        "planned": planned, "shortfall": shortfall, "vacancies_before": vacancies_before,
        "eligible_candidates": len(available),
        "excluded_candidates": len(excluded),
        "excluded": excluded,
        "excluded_by_reason": dict(Counter(excluded.values())),
        "remaining_eligible": len(available) - len(planned),
        "unplaced": unplaced,
        "unplaced_by_reason": dict(Counter(unplaced.values())),
        "ranking": ranking, "members": members, "context": context, "scope_ids": scope_ids,
        "rules": rules,
    }


def _snapshot_id(
    db: Session, context: PlacementContext, node_ids: list[int], people: list[Person],
    statuses: dict[str, list[str]], rules: RankingRules,
) -> str:
    """Digest of everything a preview depends on; any change forces a new preview."""
    nodes = _nodes(db)
    snapshot = {
        "nodes": [
            {"id": node.id, "parent_id": node.parent_id, "kind": node.kind, "name": node.name,
             "squad_id": node.squad_id, "planned_strength": node.planned_strength,
             "category": context.squads[node.squad_id].category if node.squad_id in context.squads else None}
            for node in (nodes[node_id] for node_id in node_ids)
        ],
        "people": [
            {column.name: getattr(person, column.name) for column in Person.__table__.columns}
            for person in people
        ],
        "blockers": {key: context.blockers[key] for key in sorted(context.blockers)},
        "categories": {key: context.categories[key] for key in sorted(context.categories)},
        "statuses": statuses,
        # The ranking rules decide the plan; a saved change forces a new preview.
        "ranking_rules": {"version": rules.version, "fingerprint": rules.fingerprint},
        "audit_log_watermark": db.scalar(select(func.max(AuditLog.id))) or 0,
    }
    return sha256(json.dumps(
        snapshot, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _person_row(
    person: Person, context: PlacementContext, training: dict[str, dict[str, object]],
    ranked: RankedCandidate | None = None,
) -> dict[str, object]:
    category = context.category(person)
    row: dict[str, object] = {
        "military_number": person.military_number, "name": person.name,
        "rank": person.rank, "branch": person.branch,
        "personnel_category": personnel_category(person.rank),
        "service_year": person.service_year, "position": person.position,
        "specialty": person.specialty, "driver_license_class": person.driver_license_class,
        "category": category, "category_label": CATEGORY_LABELS.get(category or ""),
        "squad_id": person.squad_id,
        **training.get(person.military_number, {}),
    }
    if ranked is not None:
        row.update(ranked.as_dict())
    return row


def _seat_options(
    context: PlacementContext, person: Person, squad_id: int, members: dict[int, list[Person]],
) -> tuple[str | None, list[str]]:
    """(open-seat error, members person may replace) for one squad under an edited plan.

    Substitution is the shared placement_error on a virtual copy with that member removed,
    so a full squad still lists everyone who could legally take one of its seats.
    """
    error = context.placement_error(person, squad_id, members)
    seated = [member for member in members.get(squad_id, [])
              if member.military_number != person.military_number]
    replaceable = [
        member.military_number for member in seated
        if context.placement_error(person, squad_id, {
            **members, squad_id: [other for other in seated if other is not member],
        }) is None
    ]
    return error, replaceable


def _is_driver(person: Person) -> bool:
    return (person.position or "").strip() == DRIVER_POSITION


def _driver_report(
    context: PlacementContext, squad_ids: Iterable[int], members: dict[int, list[Person]],
    spare: list[Person],
) -> dict[int, dict[str, int]]:
    """Per squad: seated 운전병 and spare 운전병 who could take a seat (report only, never a rule)."""
    drivers = [person for person in spare if _is_driver(person)]
    report: dict[int, dict[str, int]] = {}
    for squad_id in squad_ids:
        candidates = 0
        for person in drivers:
            error, replaceable = _seat_options(context, person, squad_id, members)
            candidates += error is None or bool(replaceable)
        report[squad_id] = {
            "driver_count": sum(_is_driver(member) for member in members.get(squad_id, [])),
            "driver_candidates": candidates,
        }
    return report


def _formation_plan_data(
    db: Session, selected_id: int, rules: RankingRules | None = None,
) -> dict[str, object]:
    from user.app.services.person_status import operational_statuses, prosecution_review_people

    _, root, scope_ids, node_ids = _scope(db, selected_id)
    people = list(db.scalars(select(Person).order_by(Person.military_number)))
    plan = plan_vacancies(db, selected_id, people=people, rules=rules)
    rules = plan["rules"]
    context: PlacementContext = plan["context"]
    ranking: dict[str, RankedCandidate] = plan["ranking"]
    statuses = operational_statuses(db, people)
    in_scope_members = [person for squad_id in scope_ids for person in context.members.get(squad_id, [])]
    planned_people = [person for person, _ in plan["planned"]]
    available_people = [person for person in people if person.military_number in ranking]
    training = training_info(db, [*in_scope_members, *available_people])
    flagged = prosecution_review_people(db, available_people) if available_people else set()

    def row(person: Person) -> dict[str, object]:
        result = _person_row(person, context, training, ranking.get(person.military_number))
        result["review_warning"] = "고발 검토 대상" if person.military_number in flagged else None
        return result

    planned_by_squad: dict[int, list[Person]] = defaultdict(list)
    for person, squad_id in plan["planned"]:
        planned_by_squad[squad_id].append(person)
    planned_ids = {person.military_number for person in planned_people}
    leftover = [ranking[person.military_number] for person in available_people
                if person.military_number not in planned_ids]
    leftover.sort(key=lambda item: item.key)
    drivers = _driver_report(context, [info.squad_id for info in context.ordered if info.squad_id in scope_ids],
                             plan["members"], [item.person for item in leftover])
    squads = []
    for info in context.ordered:
        if info.squad_id not in scope_ids:
            continue
        current = context.members.get(info.squad_id, [])
        proposed = planned_by_squad.get(info.squad_id, [])
        squads.append({
            "squad_id": info.squad_id, "node_id": info.node_id, "name": info.name, "path": info.path,
            "category": info.category, "category_label": CATEGORY_LABELS.get(info.category or ""),
            "capacity": info.capacity, "current_count": len(current), "proposed_count": len(proposed),
            "remaining_seats": max(0, info.capacity - len(current) - len(proposed)),
            "members": [_person_row(person, context, training) for person in current],
            "proposed": [row(person) for person in proposed],
            **drivers[info.squad_id],
        })
    squads_without_driver = [
        {"squad_id": squad["squad_id"], "name": squad["name"], "path": squad["path"],
         "driver_candidates": squad["driver_candidates"]}
        for squad in squads if squad["driver_count"] == 0
    ]
    available = [
        {"priority": priority, "label": TIER_LABELS[priority - 1],
         "people": [{**row(item.person), "unplaced_reason": plan["unplaced"].get(item.person.military_number)}
                    for item in leftover if item.priority == priority]}
        for priority in range(1, len(TIER_LABELS) + 1)
    ]
    rows = []
    for person in people:
        is_assigned = person.squad_id is not None
        exclusion_reason = plan["excluded"].get(person.military_number)
        rows.append({
            **_person_row(person, context, {}),
            "squad_name": context.squads[person.squad_id].name if person.squad_id in context.squads else None,
            "operational_statuses": list(statuses[person.military_number]),
            "assignment_state": "assigned" if is_assigned else ("excluded" if exclusion_reason else "eligible"),
            "exclusion_reason": exclusion_reason,
        })
    assignments = [
        {"military_number": person.military_number, "name": person.name, "squad_id": squad_id,
         "squad_name": context.squads[squad_id].path}
        for person, squad_id in plan["planned"]
    ]
    return {
        "scope_id": selected_id,
        "root_name": root.name,
        "snapshot_id": _snapshot_id(db, context, node_ids, people, statuses, rules),
        "ranking_rules": rules.summary(),
        "counts": {
            "total_people": len(people),
            "assigned": sum(person.squad_id is not None for person in people),
            "eligible_candidates": plan["eligible_candidates"],
            "excluded_candidates": plan["excluded_candidates"],
            "expected_assignments": len(plan["planned"]),
            "vacancies_before": plan["vacancies_before"],
            "vacancies": plan["shortfall"],
            "remaining_eligible": plan["remaining_eligible"],
        },
        "excluded_by_reason": plan["excluded_by_reason"],
        "unplaced_by_reason": plan["unplaced_by_reason"],
        "squads": squads,
        "squads_without_driver": squads_without_driver,
        "available": available,
        "assignments": assignments,
        "people": rows,
        "total_shortfall": plan["shortfall"],
    }


def formation_overview(db: Session, selected_id: int) -> dict[str, object]:
    """Dry-run preview: proposed people per squad, remaining people by 순위, exclusions and counts."""
    return _formation_plan_data(db, selected_id)


def _validate_plan(
    context: PlacementContext, placements: list[tuple[str, int]], scope_ids: set[int],
    people: dict[str, Person], releases: Iterable[str] = (),
) -> tuple[list[dict[str, object]], dict[int, list[Person]]]:
    """Check an edited plan with the shared placement rules on a virtual copy (no writes).

    releases are current members the plan swaps out; they leave their squad first and may
    be placed again elsewhere in the same plan. A person may appear only once.
    """
    errors: list[dict[str, object]] = []
    members = _copy_members(context)
    released: set[str] = set()
    for person_id in releases:
        person = people.get(person_id)
        if person is None:
            errors.append({"military_number": person_id, "squad_id": None, "reason": "인원 정보가 없습니다."})
            continue
        if person_id in released:
            errors.append({"military_number": person_id, "name": person.name, "squad_id": person.squad_id,
                           "reason": "같은 인원이 두 번 교체되었습니다."})
            continue
        if person.squad_id is None:
            reason = "편성되지 않은 인원은 교체할 수 없습니다."
        elif person.squad_id not in scope_ids:
            reason = "선택한 편제 범위 밖의 분대 인원입니다."
        else:
            reason = None
        if reason is not None:
            errors.append({"military_number": person_id, "name": person.name,
                           "squad_id": person.squad_id, "reason": reason})
            continue
        released.add(person_id)
        members[person.squad_id] = [member for member in members.get(person.squad_id, [])
                                    if member.military_number != person_id]
    seen: set[str] = set()
    for person_id, squad_id in placements:
        person = people.get(person_id)
        if person is None:
            errors.append({"military_number": person_id, "squad_id": squad_id, "reason": "인원 정보가 없습니다."})
            continue
        if person_id in seen:
            errors.append({"military_number": person_id, "name": person.name, "squad_id": squad_id,
                           "reason": "같은 인원이 두 분대에 배치되었습니다."})
            continue
        seen.add(person_id)
        if person.squad_id is not None and person_id not in released:
            reason = "이미 편성된 인원입니다."
        elif squad_id not in scope_ids:
            reason = "선택한 편제 범위 밖의 분대입니다."
        else:
            reason = context.placement_error(person, squad_id, members)
        if reason is not None:
            errors.append({"military_number": person_id, "name": person.name,
                           "squad_id": squad_id, "reason": reason})
            continue
        members.setdefault(squad_id, []).append(person)
    return errors, members


def validate_formation_plan(
    db: Session, selected_id: int, placements: list[tuple[str, int]],
    focus_person: str | None = None, focus_squad: int | None = None,
    releases: Iterable[str] = (),
) -> dict[str, object]:
    """Validate an edited (swapped) plan and, for focus_person, list valid targets.

    The UI never decides eligibility: highlighted targets, the top-3 recommendations and
    every per-squad rejection reason come from the shared placement rules here.
    With focus_squad, also list every person who may take a seat in that squad under the
    edited plan, even when it is full: each row says whether an open seat accepts them
    and which seated members they may replace (ranked with the shared 순위 rule of the 동대).
    """
    _, root, scope_ids, _ = _scope(db, selected_id)
    releases = list(releases)
    people = {person.military_number: person for person in db.scalars(select(Person))}
    context = PlacementContext.load(db, [person for person in people.values() if person.squad_id is None])
    errors, members = _validate_plan(context, placements, scope_ids, people, releases)
    result: dict[str, object] = {"valid": not errors, "errors": errors}
    if focus_person is not None:
        person = people.get(focus_person)
        if person is None:
            raise ValueError("인원 정보가 없습니다.")
        others = {squad_id: [member for member in group if member.military_number != focus_person]
                  for squad_id, group in members.items()}
        targets = context.ordered_targets(person, others, within=scope_ids)
        result["targets"] = {
            "military_number": focus_person,
            "valid_squad_ids": [target.squad.squad_id for target in targets],
            "recommendations": [{**target.as_dict(), "priority": index, "priority_label": f"{index}순위"}
                                for index, target in enumerate(targets[:3], start=1)],
            "invalid": {
                str(squad_id): context.placement_error(person, squad_id, others)
                for squad_id in sorted(scope_ids)
                if squad_id not in {target.squad.squad_id for target in targets}
                and squad_id in context.squads
            },
            "failure": None if targets else context.target_failure(person, others, within=scope_ids),
        }
    if focus_squad is not None:
        if focus_squad not in scope_ids or focus_squad not in context.squads:
            raise ValueError("선택한 편제 범위에 없는 분대입니다.")
        placed = {person_id for person_id, _ in placements}
        released = set(releases)
        candidates = [
            person for person in people.values()
            if (person.squad_id is None or person.military_number in released)
            and person.military_number not in placed
            and context.exclusion(person) is None
        ]
        blocked: Counter[str] = Counter()
        assignable: list[Person] = []
        options: dict[str, tuple[bool, list[str]]] = {}
        for person in candidates:
            error, replaceable = _seat_options(context, person, focus_squad, members)
            if error is None or replaceable:
                assignable.append(person)
                options[person.military_number] = (error is None, replaceable)
            else:
                blocked[error.split(" (")[0]] += 1
        rules = rules_for_root(root)
        ranked = sorted(rank_people(assignable, rules), key=lambda item: item.key)
        training = training_info(db, [item.person for item in ranked])
        from user.app.services.person_status import prosecution_review_people

        flagged = prosecution_review_people(db, assignable) if assignable else set()
        info = context.squads[focus_squad]
        seated_members = members.get(focus_squad, [])
        seated = len(seated_members)
        rows = []
        for item in ranked:
            vacancy_ok, replaceable = options[item.person.military_number]
            rows.append({
                **_person_row(item.person, context, training, item),
                "vacancy_ok": vacancy_ok, "substitutes_for": replaceable,
                "released": item.person.military_number in released,
                "review_warning": "고발 검토 대상" if item.person.military_number in flagged else None,
            })
        result["squad_pool"] = {
            "squad_id": focus_squad,
            "category": info.category,
            "category_label": CATEGORY_LABELS.get(info.category or ""),
            "capacity": info.capacity,
            "seated": seated,
            "remaining_seats": max(0, info.capacity - seated),
            "seated_members": [member.military_number for member in seated_members],
            "ranking_rules": rules.summary(),
            "assignable": rows,
            "blocked_by_reason": dict(blocked),
            "driver_count": sum(_is_driver(member) for member in seated_members),
            "driver_candidates": sum(_is_driver(item.person) for item in ranked),
        }
    return result


def confirm_formation_preview(
    db: Session, selected_id: int, snapshot_id: str,
    actor_user_id: int, actor_label: str,
    placements: list[tuple[str, int]] | None = None,
    releases: Iterable[str] | None = None,
    ranking_rules_version: int | None = None,
) -> dict[str, object]:
    """Apply the reviewed (possibly edited) plan in one write transaction.

    Takes the same write lock as manual assign and release, rejects a stale preview
    (including one built with older ranking rules), re-validates the whole edited plan
    (swapped-out members and every placement) with the shared rules and audits each
    person. Training, carryover and annual rows are untouched.
    """
    try:
        begin_assignment_write_lock(db)
        current = _formation_plan_data(db, selected_id)
        rules_now = current["ranking_rules"]
        if ranking_rules_version is not None and ranking_rules_version != rules_now["version"]:
            raise FormationPreviewChanged(
                "미리보기 후 순위 기준이 변경되었습니다. 다시 미리보기해 주세요."
            )
        if current["snapshot_id"] != snapshot_id:
            raise FormationPreviewChanged(
                "미리보기 후 인원·자격·분대 정보가 변경되었습니다. 다시 미리보기해 주세요."
            )
        default_plan = [(row["military_number"], row["squad_id"]) for row in current["assignments"]]
        if placements is None:
            placements = default_plan
        releases = list(releases or [])
        if not placements and not releases:
            raise ValueError("편성할 호환 후보가 없습니다.")
        _, _, scope_ids, _ = _scope(db, selected_id)
        people = {person.military_number: person for person in db.scalars(select(Person))}
        context = PlacementContext.load(db, [person for person in people.values() if person.squad_id is None])
        errors, _ = _validate_plan(context, placements, scope_ids, people, releases)
        if errors:
            first = errors[0]
            raise ValueError(f"{first.get('name', first['military_number'])}: {first['reason']}")

        from user.app.services.person_status import prosecution_review_people

        members = _copy_members(context)
        trace_id = uuid4().hex
        released = []
        for person_id in releases:
            person = people[person_id]
            from_squad = person.squad_id
            db.execute(delete(Assignment).where(
                Assignment.person_id == person_id, Assignment.squad_id == from_squad,
            ))
            members[from_squad] = [member for member in members.get(from_squad, [])
                                   if member.military_number != person_id]
            person.squad_id = None
            detail = [{"military_number": person_id, "name": person.name,
                       "squad_id": None, "from_squad_id": from_squad}]
            db.add(AuditLog(
                user_id=actor_user_id, action="release", table_name="assignment",
                entity_key=person_id, actor_label=actor_label,
                before_data=json.dumps({"squad_id": from_squad}, ensure_ascii=False),
                after_data=json.dumps({"squad_id": None, "scope_id": selected_id,
                                       "reason": "자동편성 미리보기 교체"}, ensure_ascii=False),
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                source="화면", trace_id=trace_id,
                summary=f"전투편성 자동편성 교체 해제 {person.name} ← {context.squads[from_squad].path}",
                detail=json.dumps(detail, ensure_ascii=False),
            ))
            released.append({"military_number": person_id, "name": person.name,
                             "squad_id": from_squad, "squad_name": context.squads[from_squad].path})
        if released:
            record_change(db, "release", f"전투편성 자동편성 교체 해제 {len(released)}명", released)
        selected_people = [people[person_id] for person_id, _ in placements]
        flagged = prosecution_review_people(db, selected_people) if selected_people else set()
        assigned = []
        released_from = {row["military_number"]: row["squad_id"] for row in released}
        for person, (_, squad_id) in zip(selected_people, placements):
            place_person(db, context, person, squad_id, members)
            after: dict[str, object] = {"squad_id": squad_id, "scope_id": selected_id,
                                        "category": context.squads[squad_id].category}
            if person.military_number in flagged:
                after["review_warning"] = "고발 검토 대상"
            from_squad = released_from.get(person.military_number)
            detail = [{"military_number": person.military_number, "name": person.name,
                       "squad_id": squad_id, "from_squad_id": from_squad}]
            db.add(AuditLog(
                user_id=actor_user_id, action="assign", table_name="assignment",
                entity_key=person.military_number, actor_label=actor_label,
                before_data=json.dumps({"squad_id": from_squad}, ensure_ascii=False),
                after_data=json.dumps(after, ensure_ascii=False),
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                source="화면", trace_id=trace_id,
                summary=f"전투편성 자동편성 {person.name} → {context.squads[squad_id].path}",
                detail=json.dumps(detail, ensure_ascii=False),
            ))
            assigned.append({"military_number": person.military_number, "name": person.name,
                             "squad_id": squad_id, "squad_name": context.squads[squad_id].path})
        db.add(AuditLog(
            user_id=actor_user_id, action="organization.formation_confirm", table_name="assignment",
            entity_key=str(selected_id), actor_label=actor_label,
            before_data=json.dumps({"snapshot_id": snapshot_id}, ensure_ascii=False),
            after_data=json.dumps({
                "assigned": len(assigned), "released": len(released),
                "released_people": [row["military_number"] for row in released],
                "ranking_rules": {key: rules_now[key] for key in ("version", "fingerprint", "source")},
                "edited": placements != default_plan or bool(released),
                "review_warnings": sorted(flagged),
            }, ensure_ascii=False),
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            source="화면", trace_id=trace_id,
            summary=f"전투편성 자동편성 확정 {len(assigned)}명"
                    + (f" · 교체 해제 {len(released)}명" if released else ""),
        ))
        if assigned:
            record_change(db, "assign", f"전투편성 자동편성 {len(assigned)}명", assigned)
        db.commit()
        vacancies = sum(max(0, context.squads[squad_id].capacity - len(members.get(squad_id, [])))
                        for squad_id in scope_ids if squad_id in context.squads)
        return {
            "trace_id": trace_id,
            "scope_id": selected_id,
            "total_assigned": len(assigned),
            "new_assignments": len(assigned),
            "released": released,
            "vacancies": vacancies,
            "total_shortfall": vacancies,
            "assigned": assigned,
            "review_warnings": sorted(flagged),
            "remaining_eligible": current["counts"]["eligible_candidates"] - len(assigned),
            "excluded_candidates": current["counts"]["excluded_candidates"],
            "excluded_by_reason": current["excluded_by_reason"],
            "ranking_rules": current["ranking_rules"],
        }
    except Exception:
        db.rollback()
        raise


def set_squad_category(
    db: Session, node_id: int, category: str | None,
    actor_user_id: int | None = None, actor_label: str = "system",
) -> dict[str, object]:
    """Set a squad's category. Members who no longer match are flagged, never released."""
    if category is not None and category not in SQUAD_CATEGORIES:
        raise ValueError("분대 구분은 " + ", ".join(SQUAD_CATEGORIES) + " 중 하나여야 합니다.")
    node = _get(_nodes(db), node_id)
    if node.kind != "squad" or node.squad_id is None:
        raise ValueError("분대에만 분대 구분을 지정할 수 있습니다.")
    squad = db.get(Squad, node.squad_id)
    if squad is None:
        raise ValueError("선택한 분대가 없습니다.")
    try:
        previous = squad.category
        squad.category = category
        members = list(db.scalars(select(Person).where(Person.squad_id == squad.id)))
        categories = person_categories(db, members)
        mismatched = [person.military_number for person in members
                      if categories.get(person.military_number) != category]
        _audit_organization(
            db, actor_user_id, actor_label, "organization.squad_category", node_id,
            {"category": previous}, {"category": category, "mismatched_members": mismatched},
        )
        db.commit()
        return {"node_id": node_id, "squad_id": squad.id, "category": category,
                "mismatched_count": len(mismatched), "mismatched": mismatched}
    except Exception:
        db.rollback()
        raise


class RankingRulesChanged(ValueError):
    """The saved ranking rules changed since the editor loaded them."""


def _ranking_pool(db: Session, root: OrganizationNode) -> tuple[PlacementContext, list[Person]]:
    """Unassigned, formation-eligible people of the 동대: the pool the 순위 lists show."""
    root_name = _normalized_unit(root.name)
    people = list(db.scalars(select(Person).where(Person.squad_id.is_(None)).order_by(Person.military_number)))
    context = PlacementContext.load(db, people)
    pool = [person for person in people
            if _normalized_unit(person.unit) == root_name and context.exclusion(person) is None]
    return context, pool


def _ranking_positions(
    context: PlacementContext, pool: list[Person], rules: RankingRules,
) -> dict[str, tuple[int, int, RankedCandidate]]:
    """military_number -> (tier, ordinal inside the person's compatible group, ranking)."""
    counters: Counter = Counter()
    positions = {}
    for item in sorted(rank_people(pool, rules), key=lambda ranked: (context.group(ranked.person), ranked.key)):
        group = context.group(item.person)
        counters[group] += 1
        positions[item.person.military_number] = (item.priority, counters[group], item)
    return positions


def ranking_rules_diff(
    db: Session, root: OrganizationNode, before: RankingRules, after: RankingRules,
) -> dict[str, object]:
    """Who moves under the new rules: tier label or order inside the compatible group."""
    context, pool = _ranking_pool(db, root)
    old = _ranking_positions(context, pool, before)
    new = _ranking_positions(context, pool, after)
    changes = []
    for person in pool:
        old_tier, old_order, old_rank = old[person.military_number]
        new_tier, new_order, new_rank = new[person.military_number]
        if (old_tier, old_order) == (new_tier, new_order):
            continue
        changes.append({
            "military_number": person.military_number, "name": person.name,
            "rank": person.rank, "position": person.position, "specialty": person.specialty,
            "before": {"priority": old_tier, "label": TIER_LABELS[old_tier - 1], "order": old_order,
                       "reason": old_rank.reason},
            "after": {"priority": new_tier, "label": TIER_LABELS[new_tier - 1], "order": new_order,
                      "reason": new_rank.reason},
        })
    changes.sort(key=lambda row: (row["after"]["priority"], row["after"]["order"], row["military_number"]))
    return {
        "pool_count": len(pool),
        "changed_count": len(changes),
        "tier_changed_count": sum(row["before"]["priority"] != row["after"]["priority"] for row in changes),
        "changes": changes,
    }


def ranking_rules_view(db: Session, node_id: int) -> dict[str, object]:
    from user.app.services.ranking_rules import SUB_ORDERS, catalog, describe

    root = _root_node(_nodes(db), node_id)
    rules = rules_for_root(root)
    return {"root_id": root.id, "root_name": root.name, **describe(rules),
            "catalog": catalog(), "sub_orders": SUB_ORDERS}


def try_ranking_rules(db: Session, node_id: int, payload: object) -> dict[str, object]:
    """Validate a draft rule set and list whose 순위 would change. Nothing is saved."""
    from user.app.services.ranking_rules import describe, validate_rules

    root = _root_node(_nodes(db), node_id)
    current = rules_for_root(root)
    trial = validate_rules(payload, current, version=current.version)
    return {"root_id": root.id, "rules": describe(trial), **ranking_rules_diff(db, root, current, trial)}


def _save_rules(
    db: Session, node_id: int, expected_version: int, actor_user_id: int | None, actor_label: str,
    build, action: str,
) -> dict[str, object]:
    from user.app.services.ranking_rules import describe, stored_version

    try:
        begin_assignment_write_lock(db)
        root = _root_node(_nodes(db), node_id)
        current_version = stored_version(root)
        if current_version != expected_version:
            raise RankingRulesChanged(
                "다른 사용자가 순위 기준을 먼저 변경했습니다. 새로 불러온 뒤 다시 저장해 주세요."
            )
        before = rules_for_root(root)
        stored, after_cadre = build(before, current_version + 1)
        previous_cadre = root.cadre_priority
        root.ranking_rules = stored
        root.cadre_priority = after_cadre
        after = rules_for_root(root)
        diff = ranking_rules_diff(db, root, before, after)
        _audit_organization(
            db, actor_user_id, actor_label, action, root.id,
            {"version": before.version, "source": before.source, "fingerprint": before.fingerprint,
             "rules": before.canonical(), "cadre_priority": previous_cadre},
            {"version": after.version, "source": after.source, "fingerprint": after.fingerprint,
             "rules": after.canonical(), "cadre_priority": after_cadre,
             "changed_count": diff["changed_count"]},
        )
        db.commit()
        return {"root_id": root.id, "rules": describe(after), **diff}
    except Exception:
        db.rollback()
        raise


def save_ranking_rules(
    db: Session, node_id: int, payload: object, expected_version: int,
    actor_user_id: int | None = None, actor_label: str = "system",
) -> dict[str, object]:
    """Save the 동대's 1·2·3순위·기타 rule set (optimistic version check, audited)."""
    from user.app.services.ranking_rules import storage_json, validate_rules

    def build(before: RankingRules, version: int):
        rules = validate_rules(payload, before, version=version)
        # The legacy 부사관·장교 order is superseded by the saved rules.
        return storage_json(rules), None

    return _save_rules(db, node_id, expected_version, actor_user_id, actor_label, build,
                       "organization.ranking_rules")


def reset_ranking_rules(
    db: Session, node_id: int, expected_version: int,
    actor_user_id: int | None = None, actor_label: str = "system",
) -> dict[str, object]:
    """Return the 동대 to the built-in default ranking (audited; the version keeps counting)."""
    def build(before: RankingRules, version: int):
        return json.dumps({"version": version, "reset": True}), None

    return _save_rules(db, node_id, expected_version, actor_user_id, actor_label, build,
                       "organization.ranking_rules_reset")


def undo_formation_auto_fill(
    db: Session, selected_id: int, trace_id: str,
    actor_user_id: int, actor_label: str,
) -> dict[str, object]:
    """Undo only unchanged, still-eligible members from the latest scoped auto-fill."""
    try:
        begin_assignment_write_lock(db)
        auto_fill_logs = list(db.scalars(
            select(AuditLog).where(
                AuditLog.action == "assign",
                AuditLog.table_name == "assignment",
                AuditLog.summary.like("전투편성 자동편성 %"),
            ).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        ))
        latest_trace = None
        for row in auto_fill_logs:
            try:
                data = json.loads(row.after_data or "{}")
            except json.JSONDecodeError as error:
                raise ValueError("자동편성 감사 기록을 읽을 수 없습니다.") from error
            if data.get("scope_id") == selected_id:
                latest_trace = row.trace_id
                break
        if latest_trace is None or latest_trace != trace_id:
            raise ValueError("마지막 자동편성만 되돌릴 수 있습니다. 편제 정보를 새로고침하세요.")
        if db.scalar(select(AuditLog.id).where(
            AuditLog.action == "organization.auto_fill_undo",
            AuditLog.trace_id == trace_id,
        )) is not None:
            raise ValueError("이 자동편성은 이미 되돌렸습니다.")
        logs = [row for row in auto_fill_logs if row.trace_id == trace_id]
        if not logs:
            raise ValueError("되돌릴 자동편성 기록을 찾을 수 없습니다.")

        entries = []
        for row in logs:
            try:
                data = json.loads(row.after_data or "{}")
                detail = json.loads(row.detail or "[]")
            except json.JSONDecodeError as error:
                raise ValueError("자동편성 감사 기록을 읽을 수 없습니다.") from error
            if data.get("scope_id") != selected_id or len(detail) != 1:
                raise ValueError("자동편성 감사 기록이 예상한 형식과 다릅니다.")
            entries.append(detail[0])

        people = {person.military_number: person for person in db.scalars(select(Person))}
        from user.app.services.person_status import assignment_blockers, assignment_exclusion_reason

        present = [people[item["military_number"]] for item in entries
                   if item["military_number"] in people]
        blockers = assignment_blockers(db, present)
        undone = []
        skipped = []
        for item in entries:
            person = people.get(item["military_number"])
            if person is None:
                skipped.append({"military_number": item["military_number"], "reason": "인원 정보가 없습니다."})
                continue
            if person.squad_id != item["squad_id"]:
                skipped.append({
                    "military_number": person.military_number,
                    "name": person.name,
                    "reason": "자동편성 후 해제되었거나 다른 분대로 이동했습니다.",
                })
                continue
            blocker = blockers.get(person.military_number)
            if blocker:
                skipped.append({
                    "military_number": person.military_number,
                    "name": person.name,
                    "reason": assignment_exclusion_reason(blocker) or "편성 확인 필요",
                })
                continue
            db.execute(delete(Assignment).where(
                Assignment.person_id == person.military_number,
                Assignment.squad_id == item["squad_id"],
            ))
            person.squad_id = None
            undone.append({
                "military_number": person.military_number,
                "name": person.name,
                "squad_id": item["squad_id"],
            })

        restored = []
        release_logs = list(db.scalars(select(AuditLog).where(
            AuditLog.action == "release", AuditLog.table_name == "assignment",
            AuditLog.trace_id == trace_id,
        ).order_by(AuditLog.id)))
        if release_logs:
            # Members swapped out by this confirm go back to their squad when the shared rules allow it.
            db.flush()
            context = PlacementContext.load(db)
            context.add_people(db, [person for person in people.values() if person.squad_id is None])
            members = _copy_members(context)
            for row in release_logs:
                try:
                    item = json.loads(row.detail or "[]")[0]
                except (json.JSONDecodeError, IndexError) as error:
                    raise ValueError("자동편성 감사 기록을 읽을 수 없습니다.") from error
                person = people.get(item["military_number"])
                from_squad = item.get("from_squad_id")
                if person is None or from_squad is None:
                    skipped.append({"military_number": item["military_number"], "reason": "인원 정보가 없습니다."})
                    continue
                if person.squad_id is not None:
                    skipped.append({"military_number": person.military_number, "name": person.name,
                                    "reason": "교체 후 다른 분대에 편성되어 원래 분대로 되돌리지 않았습니다."})
                    continue
                error = context.placement_error(person, from_squad, members)
                if error is not None:
                    skipped.append({"military_number": person.military_number, "name": person.name,
                                    "reason": error})
                    continue
                place_person(db, context, person, from_squad, members)
                restored.append({"military_number": person.military_number, "name": person.name,
                                 "squad_id": from_squad})
        db.add(AuditLog(
            user_id=actor_user_id,
            action="organization.auto_fill_undo",
            table_name="assignment",
            entity_key=trace_id,
            actor_label=actor_label,
            before_data=json.dumps({"trace_id": trace_id}, ensure_ascii=False),
            after_data=json.dumps({"undone": len(undone), "restored": len(restored), "skipped": skipped},
                                  ensure_ascii=False),
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            source="화면",
            trace_id=trace_id,
            summary=f"전투편성 자동편성 되돌리기 {len(undone)}명",
            detail=json.dumps(undone, ensure_ascii=False),
        ))
        db.commit()
        return {"trace_id": trace_id, "undone": undone, "skipped": skipped, "restored": restored,
                "undone_count": len(undone), "skipped_count": len(skipped)}
    except Exception:
        db.rollback()
        raise


def root_node_id(db: Session) -> int | None:
    return db.scalar(select(OrganizationNode.id).where(OrganizationNode.kind == "root")
                     .order_by(OrganizationNode.id).limit(1))


def expand_formation(
    db: Session, selected_id: int,
    actor_user_id: int | None = None, actor_label: str = "system",
) -> dict[str, object]:
    """Create the standard 10-platoon, 4-squad formation without assigning people."""
    nodes = _nodes(db)
    selected = _get(nodes, selected_id)
    if selected.kind != "root":
        raise ValueError("소대와 분대 확장은 최상위 편제에서만 실행할 수 있습니다.")

    created_platoons: list[dict[str, object]] = []
    created_squads: list[dict[str, object]] = []
    try:
        platoons = [node for node in nodes.values()
                    if node.parent_id == selected.id and node.kind == "platoon"]
        platoon_number = 1
        while len(platoons) < 10:
            names = {node.name for node in nodes.values() if node.parent_id == selected.id}
            while f"{platoon_number}소대" in names:
                platoon_number += 1
            platoon = OrganizationNode(parent_id=selected.id, kind="platoon",
                                       name=f"{platoon_number}소대")
            db.add(platoon)
            db.flush()
            nodes[platoon.id] = platoon
            platoons.append(platoon)
            created_platoons.append({"id": platoon.id, "name": platoon.name})
            platoon_number += 1

        for platoon in platoons:
            squads = [node for node in nodes.values()
                      if node.parent_id == platoon.id and node.kind == "squad"]
            squad_number = 1
            while len(squads) < 4:
                names = {node.name for node in nodes.values() if node.parent_id == platoon.id}
                while f"{squad_number}분대" in names:
                    squad_number += 1
                squad = Squad(name=f"{squad_number}분대", description="기본 편제")
                db.add(squad)
                db.flush()
                node = OrganizationNode(parent_id=platoon.id, kind="squad", name=squad.name,
                                        squad_id=squad.id, planned_strength=DEFAULT_SQUAD_CAPACITY)
                db.add(node)
                db.flush()
                nodes[node.id] = node
                squads.append(node)
                created_squads.append({"id": node.id, "squad_id": squad.id, "name": node.name})
                squad_number += 1
        result = {"created_platoons": created_platoons, "created_squads": created_squads,
                  "total_platoons": len(platoons), "total_squads": sum(
                    1 for node in nodes.values() if node.kind == "squad"
                  )}
        if created_platoons or created_squads:
            _audit_organization(
                db, actor_user_id, actor_label, "organization.expand", selected_id,
                None, {"created_platoons": len(created_platoons), "created_squads": len(created_squads)},
            )
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
