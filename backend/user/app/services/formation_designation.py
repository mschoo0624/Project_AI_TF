"""Synchronize designation with squad membership without changing eligibility."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.models.annual_status import AnnualStatus
from user.app.models.audit_log import AuditLog
from user.app.models.formation_designation import FormationDesignation
from user.app.models.formation_history_status import FormationHistoryStatus
from user.app.models.person import Person

DESIGNATED = "동원지정"


def _freeze_previous_years(db: Session, person: Person, year: int) -> None:
    rows = {
        row.service_year
        for row in db.scalars(select(AnnualStatus).where(
            AnnualStatus.person_id == person.military_number,
            AnnualStatus.service_year < year,
        ))
    }
    rows.update(db.scalars(select(FormationHistoryStatus.service_year).where(
        FormationHistoryStatus.person_id == person.military_number,
        FormationHistoryStatus.service_year < year,
    )))
    for previous_year in range(1, year):
        if previous_year not in rows:
            db.add(FormationHistoryStatus(
                person_id=person.military_number,
                service_year=previous_year,
                mobilization_status=person.mobilization_status,
            ))
    db.flush()


def _audit(
    db: Session, person: Person, squad_id: int, action: str,
    before: dict[str, object], after: dict[str, object],
    actor_user_id: int | None, actor_label: str,
) -> None:
    db.add(AuditLog(
        user_id=actor_user_id, actor_label=actor_label, action=action,
        table_name="person", entity_key=person.military_number,
        before_data=json.dumps({**before, "squad_id": squad_id}, ensure_ascii=False),
        after_data=json.dumps({**after, "squad_id": squad_id}, ensure_ascii=False),
        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
    ))


def designate_for_assignment(
    db: Session, person: Person, squad_id: int,
    actor_user_id: int | None = None, actor_label: str = "system",
) -> None:
    """Capture the original values once; moves keep the same provenance."""
    from user.app.services.training_recalculation import (
        _current_service_year, _today_korea, recalculate_person,
    )

    year, _ = _current_service_year(person, _today_korea())
    annual = db.get(AnnualStatus, (person.military_number, year))
    original = person.mobilization_status
    annual_original = annual.mobilization_status if annual else None
    changed = original != DESIGNATED
    annual_changed = annual_original != DESIGNATED
    snapshot = db.get(FormationDesignation, person.military_number)
    if snapshot is None:
        snapshot = FormationDesignation(
            person_id=person.military_number, service_year=year,
            previous_status=original, previous_annual_status=annual_original,
            previous_annual_exists=annual is not None, changed=changed,
        )
        db.add(snapshot)
    else:
        if changed and not snapshot.changed:
            snapshot.previous_status = original
            snapshot.changed = True
        if annual_changed and snapshot.previous_annual_status == DESIGNATED:
            snapshot.previous_annual_status = annual_original
            snapshot.previous_annual_exists = annual is not None
    if not changed and not annual_changed:
        db.flush()
        return
    _freeze_previous_years(db, person, year)
    if annual is None:
        annual = AnnualStatus(person_id=person.military_number, service_year=year,
                              mobilization_status=DESIGNATED)
        db.add(annual)
    else:
        annual.mobilization_status = DESIGNATED
    person.mobilization_status = DESIGNATED
    db.flush()
    _audit(db, person, squad_id, "assignment.designation",
           {"mobilization_status": original, "annual_status": annual_original,
            "annual_exists": annual_original is not None, "service_year": year},
           {"mobilization_status": DESIGNATED, "annual_status": DESIGNATED,
            "service_year": year}, actor_user_id, actor_label)
    recalculate_person(db, person.military_number, max(1, year), "formation_designation",
                       actor_label, actor_user_id=actor_user_id, preserve_history=True)
    if person.squad_id != squad_id:
        raise ValueError("재계산 후 편성 자격이 변경되었습니다. 인원 정보를 확인하세요.")


def restore_on_release(
    db: Session, person: Person, squad_id: int,
    actor_user_id: int | None = None, actor_label: str = "system",
    *, today: date | None = None,
) -> None:
    """Restore only fields that still hold the value written by assignment."""
    from user.app.services.training_recalculation import (
        _current_service_year, _today_korea, recalculate_person,
    )

    snapshot = db.get(FormationDesignation, person.military_number)
    if snapshot is None:
        return
    annual_changed = (
        not snapshot.previous_annual_exists
        or snapshot.previous_annual_status != DESIGNATED
    )
    today = today or _today_korea()
    year, _ = _current_service_year(person, today)
    annual = db.get(AnnualStatus, (person.military_number, year))
    restore_person = snapshot.changed and person.mobilization_status == DESIGNATED
    restore_annual = (
        annual_changed and year == snapshot.service_year and annual is not None
        and annual.mobilization_status == DESIGNATED
    )
    if not restore_person and not restore_annual:
        db.delete(snapshot)
        db.flush()
        return
    _freeze_previous_years(db, person, year)
    before = {"mobilization_status": person.mobilization_status,
              "annual_status": annual.mobilization_status if annual else None,
              "annual_exists": annual is not None, "service_year": year}
    if restore_person:
        person.mobilization_status = snapshot.previous_status
    annual_status_after = annual.mobilization_status if annual else None
    annual_exists_after = annual is not None
    if restore_annual and snapshot.previous_annual_exists:
        annual.mobilization_status = snapshot.previous_annual_status
        annual_status_after = snapshot.previous_annual_status
    elif restore_annual:
        if annual.semester_completed is not None:
            raise ValueError("학기 이수 기록이 있어 기존 연차 동원 상태를 안전하게 복원할 수 없습니다.")
        db.delete(annual)
        annual_status_after = None
        annual_exists_after = False
    after = {"mobilization_status": person.mobilization_status,
             "annual_status": annual_status_after,
             "annual_exists": annual_exists_after,
             "service_year": year}
    db.delete(snapshot)
    db.flush()
    _audit(db, person, squad_id, "assignment.designation_restore", before, after,
           actor_user_id, actor_label)
    recalculate_person(db, person.military_number, max(1, year), "formation_release",
                       actor_label, today, actor_user_id=actor_user_id, preserve_history=True)
