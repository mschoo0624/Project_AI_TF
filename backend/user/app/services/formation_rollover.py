"""Review and apply year transitions without silently changing squad membership."""

from __future__ import annotations

from collections import defaultdict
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
from user.app.services.assignment import begin_assignment_write_lock, formation_group
from user.app.services.formation_designation import restore_on_release
from user.app.services.formation_year import formation_year_band
from user.app.services.person_status import resolve_person_status
from user.app.services.training import load_training_inputs
from user.app.services.training_recalculation import _base_date, _today_korea, recalculate_person, service_year_for_date


def preview_rollover(db: Session, today: date | None = None) -> dict[str, object]:
    today = today or _today_korea()
    people = list(db.scalars(select(Person).order_by(Person.military_number)))
    last_year = db.scalar(select(func.max(TrainingRolloverRun.calendar_year)))
    squads = {squad.id: squad.name for squad in db.scalars(select(Squad))}
    projected: dict[str, int | None] = {}
    changes = []
    members: dict[int, list[Person]] = defaultdict(list)
    for person in people:
        year = person.service_year
        base_date = _base_date(person)
        if base_date is not None:
            target = service_year_for_date(base_date, today)
        elif year is not None and last_year is not None and last_year < today.year:
            target = year + today.year - last_year
        elif year is not None and last_year is None and (today.month, today.day) == (1, 1):
            target = year + 1
        else:
            target = year
        projected[person.military_number] = target
        if person.squad_id is not None:
            members[person.squad_id].append(person)
        if target != year:
            changes.append({
                "military_number": person.military_number, "name": person.name, "rank": person.rank,
                "old_year": year, "new_year": target,
                "old_band": formation_year_band(year, person.rank),
                "new_band": formation_year_band(target, person.rank),
                "squad_id": person.squad_id,
                "squad_name": squads.get(person.squad_id),
            })

    releases = []
    mixed = []
    sources = load_training_inputs(db, [person for group in members.values() for person in group])
    for squad_id, squad_people in sorted(members.items()):
        projected_groups = {
            (formation_group(person)[:3], formation_year_band(projected[person.military_number], person.rank))
            for person in squad_people
            if projected[person.military_number] is not None and projected[person.military_number] < 7
        }
        mixed_bands = len({band for _, band in projected_groups if band is not None}) > 1
        if mixed_bands:
            mixed.append({"squad_id": squad_id, "squad_name": squads.get(squad_id)})
        for person in squad_people:
            old_year = person.service_year
            new_year = projected[person.military_number]
            old_band = formation_year_band(old_year, person.rank)
            new_band = formation_year_band(new_year, person.rank)
            if new_year is not None and new_year >= 7:
                reason = "7년차 이상"
            elif mixed_bands and old_band != new_band and old_year != new_year:
                reason = "연차 구간 변경으로 분대 혼합"
            elif old_year != new_year:
                values = {column.name: getattr(person, column.name) for column in Person.__table__.columns}
                values["service_year"] = new_year
                reason = resolve_person_status(Person(**values), sources[person.military_number], today).assignment_blocker
                if reason is None:
                    continue
            else:
                continue
            releases.append({
                "military_number": person.military_number, "name": person.name,
                "squad_id": squad_id, "squad_name": squads.get(squad_id), "reason": reason,
            })

    snapshot = {
        "date": today.isoformat(), "last_year": last_year,
        "people": [
            {column.name: getattr(person, column.name) for column in Person.__table__.columns}
            for person in people
        ],
        "audit": db.scalar(select(func.max(AuditLog.id))),
        "changes": changes, "releases": releases, "mixed_squads": mixed,
    }
    token = sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    return {"preview_id": token, "calendar_year": today.year, "changes": changes,
            "releases": releases, "mixed_squads": mixed}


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
            restore_on_release(db, person, squad_id, actor_user_id, actor_label, today=today)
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
