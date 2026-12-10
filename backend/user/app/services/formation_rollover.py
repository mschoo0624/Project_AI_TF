"""Review and apply year transitions without silently changing squad membership."""

from __future__ import annotations

from datetime import date
from hashlib import sha256
import json

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from user.app.models.assignment import Assignment
from user.app.models.audit_log import AuditLog
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.models.training_recalculation import TrainingRolloverRun
from user.app.services.assignment import FLAG_ONLY_LABELS, begin_assignment_write_lock
from user.app.services.formation_rules import designation_value, squad_category_for
from user.app.services.person_status import resolve_person_status
from user.app.services.training import load_training_inputs, training_plan
from user.app.services.training_recalculation import _base_date, _today_korea, recalculate_person, service_year_for_date


def _projected_year(person: Person, last_year: int | None, today: date) -> int | None:
    year = person.service_year
    base_date = _base_date(person)
    if base_date is not None:
        return service_year_for_date(base_date, today)
    if year is not None and last_year is not None and last_year < today.year:
        return year + today.year - last_year
    if year is not None and last_year is None and (today.month, today.day) == (1, 1):
        return year + 1
    return year


def _training_label(year: int | None, designation: str | None, person: Person) -> str:
    if year is None or year < 0:
        return "연차 미등록"
    plan = training_plan(year, designation, person.branch, person.rank, person.position)
    return " + ".join(f"{item['name']} {item['hours']}시간" for item in plan) or "훈련 없음"


def preview_rollover(db: Session, today: date | None = None) -> dict[str, object]:
    """List each 연차 change with old/new category, squad family and training (no writes).

    Releases are proposed only for assigned people whose new category no longer matches their
    squad, who reach 9년차 이상, or who gain a true blocker. Until confirmed they stay in their
    squads and are flagged 편성 확인 필요 by the shared status rules.
    """
    today = today or _today_korea()
    people = list(db.scalars(select(Person).order_by(Person.military_number)))
    last_year = db.scalar(select(func.max(TrainingRolloverRun.calendar_year)))
    squads = {squad.id: squad for squad in db.scalars(select(Squad))}
    sources = load_training_inputs(db, people)
    changes = []
    releases = []
    for person in people:
        year = person.service_year
        target = _projected_year(person, last_year, today)
        source = sources[person.military_number]
        old_annual = source.annual.get(year) if year is not None else None
        new_annual = source.annual.get(target) if target is not None else None
        old_current = old_annual.mobilization_status if old_annual is not None else None
        new_current = new_annual.mobilization_status if new_annual is not None else None
        old = squad_category_for(person.rank, year, person.mobilization_status, old_current)
        new = squad_category_for(person.rank, target, person.mobilization_status, new_current)
        squad = squads.get(person.squad_id) if person.squad_id is not None else None
        row = {
            "military_number": person.military_number, "name": person.name, "rank": person.rank,
            "old_year": year, "new_year": target,
            "old_category": old.category, "new_category": new.category,
            "new_squad_family": new.category or new.problem or "편성 제외",
            "old_training": _training_label(year, designation_value(person.mobilization_status, old_current), person),
            "new_training": _training_label(target, designation_value(person.mobilization_status, new_current), person),
            "squad_id": person.squad_id,
            "squad_name": squad.name if squad is not None else None,
            "squad_category": squad.category if squad is not None else None,
        }
        if target != year:
            changes.append(row)
        if squad is None:
            continue
        reason = None
        if new.problem == "9년차 이상":
            reason = "9년차 이상"
        elif target != year:
            values = {column.name: getattr(person, column.name) for column in Person.__table__.columns}
            values["service_year"] = target
            blocker = resolve_person_status(Person(**values), source, today).assignment_blocker
            hard = [label for label in (blocker or "").split(" · ")
                    if label and label not in FLAG_ONLY_LABELS]
            if hard:
                reason = " · ".join(hard)
        if reason is None and new.category is not None and new.category != squad.category:
            reason = f"분대 구분 변경 ({squad.category or '미지정'} → {new.category})"
        if reason is not None:
            releases.append({**row, "reason": reason})

    snapshot = {
        "date": today.isoformat(), "last_year": last_year,
        "people": [
            {column.name: getattr(person, column.name) for column in Person.__table__.columns}
            for person in people
        ],
        "squads": {squad_id: squad.category for squad_id, squad in squads.items()},
        "audit": db.scalar(select(func.max(AuditLog.id))),
        "changes": changes, "releases": releases,
    }
    token = sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    return {"preview_id": token, "calendar_year": today.year, "changes": changes,
            "releases": releases, "mixed_squads": []}


def confirm_rollover(
    db: Session, preview_id: str, actor_user_id: int | None, actor_label: str, today: date | None = None,
) -> dict[str, object]:
    today = today or _today_korea()
    try:
        begin_assignment_write_lock(db)
        preview = preview_rollover(db, today)
        if preview["preview_id"] != preview_id:
            raise ValueError("연차 검토 후 자료가 변경되었습니다. 다시 미리보기해 주세요.")
        changes = preview["changes"]
        releases = preview["releases"]
        for item in changes:
            person = db.get(Person, item["military_number"])
            person.service_year = item["new_year"]
        db.flush()
        for item in releases:
            person = db.get(Person, item["military_number"])
            squad_id = person.squad_id
            db.execute(update(Assignment).where(
                Assignment.person_id == person.military_number,
                Assignment.squad_id == squad_id, Assignment.status == "assigned",
            ).values(status="released"))
            person.squad_id = None
        for item in changes:
            recalculate_person(db, item["military_number"], max(1, item["old_year"] or 0),
                               "rollover", actor_label, today, actor_user_id=actor_user_id,
                               reconcile_assignments=False)
        if db.get(TrainingRolloverRun, today.year) is None:
            db.add(TrainingRolloverRun(calendar_year=today.year))
        db.add(AuditLog(
            user_id=actor_user_id, actor_label=actor_label, action="formation.year_rollover",
            table_name="person", entity_key=str(today.year), source="화면",
            before_data=json.dumps({"preview_id": preview_id}, ensure_ascii=False),
            after_data=json.dumps({"changes": changes, "releases": releases}, ensure_ascii=False),
            summary=f"연차 변경 {len(changes)}명 · 편성 해제 {len(releases)}명",
        ))
        db.commit()
        return {"changed": len(changes), "released": len(releases)}
    except Exception:
        db.rollback()
        raise
