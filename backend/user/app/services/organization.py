"""Editable unit hierarchy and scoped, non-destructive vacancy filling."""
from __future__ import annotations

import json
import unicodedata
from collections import Counter, defaultdict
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
    FormationGroup, POSITION_SPECIALTIES, _audit_assignment, begin_assignment_write_lock, classify_person_specialty,
    formation_group, personnel_category, rank_candidates_for_position,
)
from user.app.services.audit import record_change
from user.app.services.formation_designation import designate_for_assignment, restore_on_release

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


def _normalized_unit(value: str | None) -> str:
    return unicodedata.normalize("NFC", value.strip()) if value else ""


def _candidate_pool(
    root_name: str,
    people: list[Person],
    blockers: dict[str, str],
) -> tuple[list[Person], dict[str, str], dict[str, int]]:
    from user.app.services.person_status import assignment_exclusion_reason

    normalized_root = _normalized_unit(root_name)
    if not normalized_root:
        raise ValueError("동대 최상위 편제 이름을 확인할 수 없습니다.")

    eligible: list[Person] = []
    reasons: dict[str, str] = {}
    reason_counts: Counter[str] = Counter()
    for person in people:
        if person.squad_id is not None:
            continue
        blocker = blockers.get(person.military_number)
        if blocker and "7년차 이상" in blocker.split(" · "):
            reason = "7년차 이상"
        elif _normalized_unit(person.unit) != normalized_root:
            reason = "소속 불일치"
        else:
            if blocker is None:
                eligible.append(person)
                continue
            reason = assignment_exclusion_reason(blocker) or "편성 확인 필요"
        reasons[person.military_number] = reason
        reason_counts[reason] += 1
    return eligible, reasons, dict(reason_counts)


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
            previous_squad = person.squad_id
            person.squad_id = None
            restore_on_release(db, person, previous_squad, actor_user_id, actor_label)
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
    root = _root_node(nodes, selected_id)
    target_squads = [node for node in [selected, *_descendants(nodes, selected_id)]
                     if node.kind == "squad" and node.squad_id is not None]
    if not target_squads:
        raise ValueError("선택한 단위에 분대가 없습니다. 분대를 추가하세요.")

    members = list(db.scalars(select(Person).order_by(Person.military_number)))
    squad_members: dict[int, list[Person]] = {}
    for person in members:
        if person.squad_id is not None:
            squad_members.setdefault(person.squad_id, []).append(person)

    position_order = {position: index for index, position in enumerate(POSITION_SPECIALTIES)}
    pool = members if people is None else people
    unassigned = [person for person in pool if person.squad_id is None]
    from user.app.services.person_status import assignment_blockers

    in_unit = [
        person for person in unassigned
        if _normalized_unit(person.unit) == _normalized_unit(root.name)
    ]
    blockers = assignment_blockers(db, in_unit)
    available, _, excluded_by_reason = _candidate_pool(root.name, unassigned, blockers)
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
    remaining_eligible = len(available) - len(planned)
    unplaced_reason = (
        "선택한 단위에 남은 빈자리가 없습니다." if shortfall == 0
        else "군별·인원구분·직책·연차 구간이 호환되는 빈자리가 없습니다."
    )
    return {"planned": planned, "shortfall": shortfall,
            "eligible_candidates": len(available),
            "excluded_candidates": sum(excluded_by_reason.values()),
            "excluded_by_reason": excluded_by_reason,
            "remaining_eligible": remaining_eligible,
            "unplaced_by_reason": ({unplaced_reason: remaining_eligible}
                                   if remaining_eligible else {})}


def _formation_plan_data(db: Session, selected_id: int) -> dict[str, object]:
    from user.app.services.person_status import (
        assignment_blockers, operational_statuses,
    )

    nodes = _nodes(db)
    selected = _get(nodes, selected_id)
    root = _root_node(nodes, selected_id)
    target_nodes = [node for node in [selected, *_descendants(nodes, selected_id)]
                    if node.kind == "squad" and node.squad_id is not None]
    people = list(db.scalars(select(Person).order_by(Person.military_number)))
    blockers = assignment_blockers(db, people)
    statuses = operational_statuses(db, people)
    unassigned = [person for person in people if person.squad_id is None]
    eligible, exclusion_reasons, excluded_by_reason = _candidate_pool(root.name, unassigned, blockers)
    excluded = [person for person in unassigned if person.military_number in exclusion_reasons]
    squads = {
        squad.id: squad for squad in db.scalars(
            select(Squad).where(Squad.id.in_([node.squad_id for node in target_nodes]))
        )
    }
    squad_names = {squad_id: squad.name for squad_id, squad in squads.items()}
    plan = plan_vacancies(db, selected_id, people=people)
    planned = plan["planned"]
    planned_by_squad: dict[int, list[Person]] = defaultdict(list)
    planned_by_group: Counter[FormationGroup] = Counter()
    for person, squad_id in planned:
        planned_by_squad[squad_id].append(person)
        planned_by_group[formation_group(person)] += 1

    existing_by_squad: dict[int, list[Person]] = defaultdict(list)
    for person in people:
        if person.squad_id is not None:
            existing_by_squad[person.squad_id].append(person)

    group_capacity: Counter[FormationGroup] = Counter()
    group_existing: Counter[FormationGroup] = Counter()
    candidate_counts = Counter(formation_group(person) for person in eligible)
    remaining_slots = 0
    for node in target_nodes:
        squad_id = node.squad_id
        current = existing_by_squad.get(squad_id, [])
        virtual = [*current, *planned_by_squad.get(squad_id, [])]
        groups = {formation_group(person) for person in virtual}
        capacity = node.planned_strength or DEFAULT_SQUAD_CAPACITY
        remaining_slots += max(0, capacity - len(virtual))
        if len(groups) != 1:
            continue
        group = next(iter(groups))
        group_capacity[group] += capacity
        group_existing[group] += len(current)

    gap_groups = set(candidate_counts) | set(group_capacity)
    gaps = []
    for group in sorted(gap_groups, key=lambda group: tuple(value or "" for value in group)):
        vacancy_count = max(0, group_capacity[group] - group_existing[group])
        candidate_count = candidate_counts[group]
        difference = candidate_count - vacancy_count
        gaps.append({
            "branch": group[0],
            "category": group[1],
            "position": group[2],
            "year_band": group[3],
            "vacancies": vacancy_count,
            "compatible_candidates": candidate_count,
            "gap": difference,
            "shortage": max(0, -difference),
            "surplus": max(0, difference),
            "planned_assignments": planned_by_group[group],
        })

    assignment_rows = [
        {
            "military_number": person.military_number,
            "name": person.name,
            "branch": person.branch,
            "category": personnel_category(person.rank),
            "position": person.position,
            "squad_id": squad_id,
            "squad_name": squad_names.get(squad_id, str(squad_id)),
            "tier": classify_person_specialty(person, person.position or ""),
        }
        for person, squad_id in planned
    ]
    planned_ids = {person.military_number for person, _ in planned}
    unplaced = []
    for person in eligible:
        if person.military_number in planned_ids:
            continue
        group = formation_group(person)
        reason = ("선택한 단위에 남은 빈자리가 없습니다." if remaining_slots == 0
                  else "군별·인원구분·직책·연차 구간이 호환되는 빈자리가 없습니다.")
        unplaced.append({
            "military_number": person.military_number,
            "name": person.name,
            "branch": person.branch,
            "category": personnel_category(person.rank),
            "position": person.position,
            "reason": reason,
            "group": {"branch": group[0], "category": group[1], "position": group[2], "year_band": group[3]},
        })

    rows = []
    for person in people:
        is_assigned = person.squad_id is not None
        exclusion_reason = exclusion_reasons.get(person.military_number) if not is_assigned else None
        rows.append({
            "military_number": person.military_number,
            "name": person.name,
            "branch": person.branch,
            "rank": person.rank,
            "category": personnel_category(person.rank),
            "position": person.position,
            "specialty": person.specialty,
            "service_year": person.service_year,
            "squad_id": person.squad_id,
            "squad_name": squads[person.squad_id].name if person.squad_id in squads else None,
            "operational_statuses": list(statuses[person.military_number]),
            "assignment_state": "assigned" if is_assigned else (
                "excluded" if exclusion_reason else "eligible"
            ),
            "exclusion_reason": exclusion_reason,
        })

    target_node_ids = sorted(node.id for node in [selected, *_descendants(nodes, selected_id)])
    snapshot = {
        "scope_id": selected_id,
        "nodes": [
            {"id": node.id, "parent_id": node.parent_id, "kind": node.kind,
             "squad_id": node.squad_id, "planned_strength": node.planned_strength}
            for node in (nodes[node_id] for node_id in target_node_ids)
        ],
        "people": [
            {column.name: getattr(person, column.name) for column in Person.__table__.columns}
            for person in people
        ],
        "blockers": blockers,
        "statuses": statuses,
        "audit_log_watermark": db.scalar(select(func.max(AuditLog.id))) or 0,
    }
    snapshot_digest = sha256(json.dumps(
        snapshot, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    preview_id = sha256(json.dumps({
        "snapshot": snapshot_digest,
        "assignments": [(row["military_number"], row["squad_id"]) for row in assignment_rows],
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

    assigned_count = sum(person.squad_id is not None for person in people)
    return {
        "scope_id": selected_id,
        "preview_id": preview_id,
        "counts": {
            "total_people": len(people),
            "assigned": assigned_count,
            "eligible_candidates": len(eligible),
            "excluded_candidates": len(excluded),
            "remaining_eligible": len(eligible) - len(planned),
        },
        "excluded_by_reason": excluded_by_reason,
        "unplaced_by_reason": plan["unplaced_by_reason"],
        "people": rows,
        "gap_analysis": gaps,
        "assignments": assignment_rows,
        "unplaced": unplaced,
        "total_shortfall": plan["shortfall"],
    }


def formation_overview(db: Session, selected_id: int) -> dict[str, object]:
    """Read the roster pool, shared eligibility reasons, and scoped vacancy plan."""
    return _formation_plan_data(db, selected_id)


def confirm_formation_preview(
    db: Session, selected_id: int, preview_id: str,
    actor_user_id: int, actor_label: str,
) -> dict[str, object]:
    """Revalidate and atomically apply the exact current preview under a SQLite write lock."""
    try:
        begin_assignment_write_lock(db)
        current = _formation_plan_data(db, selected_id)
        if current["preview_id"] != preview_id:
            raise FormationPreviewChanged(
                "미리보기 후 인원·자격·분대 정보가 변경되었습니다. 다시 미리보기해 주세요."
            )
        if not current["assignments"]:
            raise ValueError("편성할 호환 후보가 없습니다.")

        from user.app.services.person_status import prosecution_review_people

        by_id = {person.military_number: person for person in db.scalars(select(Person))}
        flagged = prosecution_review_people(
            db, [by_id[row["military_number"]] for row in current["assignments"]],
        )
        trace_id = uuid4().hex
        for row in current["assignments"]:
            person = by_id[row["military_number"]]
            squad_id = row["squad_id"]
            person.squad_id = squad_id
            db.add(Assignment(
                person_id=person.military_number, squad_id=squad_id,
                assigned_date=date.today(), status="assigned",
            ))
            designate_for_assignment(db, person, squad_id, actor_user_id, actor_label)
            after: dict[str, int | str] = {"squad_id": squad_id, "scope_id": selected_id}
            if person.military_number in flagged:
                after["review_warning"] = "고발 검토 대상"
            detail = [{
                "military_number": person.military_number,
                "name": person.name,
                "squad_id": squad_id,
                "from_squad_id": None,
            }]
            db.add(AuditLog(
                user_id=actor_user_id,
                action="assign",
                table_name="assignment",
                entity_key=person.military_number,
                actor_label=actor_label,
                before_data=json.dumps({"squad_id": None}, ensure_ascii=False),
                after_data=json.dumps(after, ensure_ascii=False),
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                source="화면",
                trace_id=trace_id,
                summary=f"전투편성 자동편성 {person.name} → {row['squad_name']}",
                detail=json.dumps(detail, ensure_ascii=False),
            ))
        db.commit()
        return {
            "trace_id": trace_id,
            "scope_id": selected_id,
            "total_assigned": len(current["assignments"]),
            "total_shortfall": current["total_shortfall"],
            "assigned": current["assignments"],
            "remaining_eligible": current["counts"]["remaining_eligible"],
            "excluded_candidates": current["counts"]["excluded_candidates"],
            "excluded_by_reason": current["excluded_by_reason"],
            "unplaced_by_reason": current["unplaced_by_reason"],
        }
    except Exception:
        db.rollback()
        raise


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
            restore_on_release(db, person, item["squad_id"], actor_user_id, actor_label)
            undone.append({
                "military_number": person.military_number,
                "name": person.name,
                "squad_id": item["squad_id"],
            })

        db.add(AuditLog(
            user_id=actor_user_id,
            action="organization.auto_fill_undo",
            table_name="assignment",
            entity_key=trace_id,
            actor_label=actor_label,
            before_data=json.dumps({"trace_id": trace_id}, ensure_ascii=False),
            after_data=json.dumps({"undone": len(undone), "skipped": skipped}, ensure_ascii=False),
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            source="화면",
            trace_id=trace_id,
            summary=f"전투편성 자동편성 되돌리기 {len(undone)}명",
            detail=json.dumps(undone, ensure_ascii=False),
        ))
        db.commit()
        return {"trace_id": trace_id, "undone": undone, "skipped": skipped,
                "undone_count": len(undone), "skipped_count": len(skipped)}
    except Exception:
        db.rollback()
        raise


def root_node_id(db: Session) -> int | None:
    return db.scalar(select(OrganizationNode.id).where(OrganizationNode.kind == "root")
                     .order_by(OrganizationNode.id).limit(1))


def assign_vacancies(
    db: Session, selected_id: int,
    actor_user_id: int | None = None, actor_label: str = "system",
) -> dict[str, object]:
    """Fill vacancies in existing squads without changing the hierarchy."""
    try:
        begin_assignment_write_lock(db)
        plan = plan_vacancies(db, selected_id)
        assignments: list[dict[str, object]] = []
        for candidate, squad_id in plan["planned"]:
            candidate.squad_id = squad_id
            db.add(Assignment(person_id=candidate.military_number, squad_id=squad_id,
                              assigned_date=date.today(), status="assigned"))
            designate_for_assignment(db, candidate, squad_id, actor_label=actor_label,
                                     actor_user_id=actor_user_id)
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
                "remaining_eligible": plan["remaining_eligible"],
                "excluded_by_reason": plan["excluded_by_reason"],
                "unplaced_by_reason": plan["unplaced_by_reason"]}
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
