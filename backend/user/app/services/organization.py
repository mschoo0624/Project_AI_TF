"""Editable unit hierarchy and scoped, non-destructive vacancy filling."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from datetime import datetime, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from user.app.models.assignment import Assignment
from user.app.models.audit_log import AuditLog
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import DEFAULT_SQUAD_CAPACITY, Squad
from user.app.services.assignment import (
    POSITION_SPECIALTIES, _audit_assignment, eligible_assignment_people, formation_group, rank_candidates_for_position,
)
from user.app.services.audit import record_change

KINDS = {"root", "company", "platoon", "squad"}
ALLOWED_CHILDREN = {
    "root": {"company", "platoon", "squad"},
    "company": {"platoon", "squad"},
    "platoon": {"squad"},
    "squad": set(),
}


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
        results.append({
            "id": node.id, "parent_id": node.parent_id, "kind": node.kind,
            "name": node.name,
            "squad_id": node.squad_id, "person_count": total,
            "planned_strength": planned, "planned_actual": planned_actual, "shortfall": shortage,
        })
    return results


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

def plan_vacancies(db: Session, selected_id: int,
                   people: list[Person] | None = None) -> dict[str, object]:
    """Plan how to fill vacancies in existing squads without saving anything.

    people limits who may be placed (default: everyone). Candidates are ordered by
    position and specialty priority; each squad has one compatible branch group,
    personnel category and position.
    """
    nodes = _nodes(db)
    selected = _get(nodes, selected_id)
    target_squads = [node for node in [selected, *_descendants(nodes, selected_id)]
                     if node.kind == "squad" and node.squad_id is not None]
    if not target_squads:
        raise ValueError("선택한 단위에 분대가 없습니다. 분대를 추가하세요.")

    members = db.scalars(select(Person)).all()
    squad_members: dict[int, list[Person]] = {}
    for person in members:
        if person.squad_id is not None:
            squad_members.setdefault(person.squad_id, []).append(person)

    position_order = {position: index for index, position in enumerate(POSITION_SPECIALTIES)}
    pool = members if people is None else people
    unassigned = [person for person in pool if person.squad_id is None]
    available = eligible_assignment_people(db, unassigned)
    ordered: list[Person] = []
    for position in sorted({person.position or "" for person in available},
                           key=lambda p: (position_order.get(p, len(position_order)), p)):
        ordered.extend(candidate.person for candidate in rank_candidates_for_position(
            [person for person in available if (person.position or "") == position], position))

    used: set[str] = set()
    planned: list[tuple[Person, int]] = []
    for node in target_squads:
        squad_id = node.squad_id
        current = list(squad_members.get(squad_id, []))
        remaining = max(0, (node.planned_strength or DEFAULT_SQUAD_CAPACITY) - len(current))
        for _ in range(remaining):
            existing_groups = {formation_group(person)
                               for person in current}
            candidate = next((person for person in ordered if person.military_number not in used
                              and (not existing_groups or existing_groups == {
                                  formation_group(person)})), None)
            if candidate is None:
                break
            current.append(candidate)
            used.add(candidate.military_number)
            planned.append((candidate, squad_id))
        squad_members[squad_id] = current
    shortfall = sum(max(0, (node.planned_strength or DEFAULT_SQUAD_CAPACITY) - len(squad_members[node.squad_id]))
                    for node in target_squads)
    return {"planned": planned, "shortfall": shortfall,
            "eligible_candidates": len(available), "excluded_candidates": len(unassigned) - len(available),
            "remaining_eligible": len(available) - len(planned)}


def root_node_id(db: Session) -> int | None:
    return db.scalar(select(OrganizationNode.id).where(OrganizationNode.kind == "root")
                     .order_by(OrganizationNode.id).limit(1))


def assign_vacancies(
    db: Session, selected_id: int,
    actor_user_id: int | None = None, actor_label: str = "system",
) -> dict[str, object]:
    """Fill vacancies in existing squads without changing the hierarchy."""
    plan = plan_vacancies(db, selected_id)
    assignments: list[dict[str, object]] = []
    try:
        for candidate, squad_id in plan["planned"]:
            candidate.squad_id = squad_id
            db.add(Assignment(person_id=candidate.military_number, squad_id=squad_id,
                              assigned_date=date.today(), status="assigned"))
            assignments.append({"military_number": candidate.military_number,
                                "name": candidate.name, "squad_id": squad_id})
        if assignments:
            record_change(db, "assign", f"빈자리 자동 편성 {len(assignments)}명", assignments)
            _audit_organization(
                db, actor_user_id, actor_label, "organization.assign_vacancies", selected_id,
                {"total_assigned": 0}, {"total_assigned": len(assignments), "scope_id": selected_id},
            )
            _audit_assignment(
                db, actor_user_id, actor_label, "assignment.scoped_auto_fill",
                {"scope_id": selected_id}, {"scope_id": selected_id, "total_assigned": len(assignments)},
                [person for person, _ in plan["planned"]],
            )
        db.commit()
        return {"total_assigned": len(assignments), "total_shortfall": plan["shortfall"],
                "assigned": assignments, "scope_id": selected_id,
                "eligible_candidates": plan["eligible_candidates"],
                "excluded_candidates": plan["excluded_candidates"],
                "remaining_eligible": plan["remaining_eligible"]}
    except Exception:
        db.rollback()
        raise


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
