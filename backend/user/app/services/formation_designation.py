"""Undo designation changes written by the retired assign-sets-동원지정 logic.

Formation no longer changes designation. People assigned under the old rule
still carry 동원지정 values plus a FormationDesignation snapshot of what they
had before. This revert restores a value only while it still holds the
동원지정 written by assignment and nothing edited that person's designation
afterwards; every other case is skipped and listed for review.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from user.app.models.annual_status import AnnualStatus
from user.app.models.audit_log import AuditLog
from user.app.models.formation_designation import FormationDesignation
from user.app.models.person import Person

DESIGNATED = "동원지정"
DESIGNATION_ACTION = "assignment.designation"
REVERT_ACTION = "formation.designation_revert"


@dataclass
class RevertItem:
    person_id: str
    name: str | None
    service_year: int
    person_before: str | None = None
    person_after: str | None = None
    annual_before: str | None = None
    annual_after: str | None = None
    annual_removed: bool = False
    reason: str = ""


@dataclass
class RevertReport:
    reverted: list[RevertItem] = field(default_factory=list)
    unchanged: list[RevertItem] = field(default_factory=list)
    conflicts: list[RevertItem] = field(default_factory=list)

    def as_dict(self) -> dict[str, list[dict[str, object]]]:
        return {key: [asdict(item) for item in getattr(self, key)]
                for key in ("reverted", "unchanged", "conflicts")}


def _designation_time(db: Session, person_id: str) -> datetime | None:
    return db.scalar(
        select(AuditLog.created_at)
        .where(AuditLog.action == DESIGNATION_ACTION, AuditLog.entity_key == person_id)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(1)
    )


def _later_designation_edit(db: Session, person_id: str, since: datetime) -> str | None:
    """Return the action of a later manual edit, failing closed on unattributed rows."""
    rows = db.scalars(
        select(AuditLog).where(
            AuditLog.created_at > since,
            or_(
                AuditLog.entity_key == person_id,
                # Older annual_status.update rows carry no entity key; they
                # cannot be ruled out, so treat them as a possible edit.
                (AuditLog.action == "annual_status.update") & AuditLog.entity_key.is_(None),
            ),
        ).order_by(AuditLog.created_at, AuditLog.id)
    )
    for row in rows:
        if row.action.startswith("assignment.") or row.action == REVERT_ACTION:
            continue
        payload = " ".join(filter(None, (row.before_data, row.after_data, row.detail)))
        if row.entity_key is None or "mobilization_status" in payload or row.action == "annual_status.update":
            return row.action
    return None


def revert_formation_designations(
    db: Session, *, apply: bool = False,
    actor_user_id: int | None = None, actor_label: str = "system: designation revert",
) -> RevertReport:
    """Plan (and with apply=True, perform) the revert; the caller commits."""
    from user.app.services.training_recalculation import recalculate_person

    report = RevertReport()
    snapshots = list(db.scalars(select(FormationDesignation).order_by(FormationDesignation.person_id)))
    for snapshot in snapshots:
        person = db.get(Person, snapshot.person_id)
        year = snapshot.service_year
        annual = db.get(AnnualStatus, (snapshot.person_id, year))
        item = RevertItem(
            person_id=snapshot.person_id, name=person.name if person else None,
            service_year=year,
            person_before=person.mobilization_status if person else None,
            annual_before=annual.mobilization_status if annual else None,
        )
        item.person_after, item.annual_after = item.person_before, item.annual_before
        if person is None:
            item.reason = "인원 없음"
            report.conflicts.append(item)
            continue
        annual_changed = not snapshot.previous_annual_exists or snapshot.previous_annual_status != DESIGNATED
        restore_person = bool(snapshot.changed) and person.mobilization_status == DESIGNATED
        restore_annual = annual_changed and annual is not None and annual.mobilization_status == DESIGNATED
        if not restore_person and not restore_annual:
            item.reason = "되돌릴 값 없음 (이미 변경되었거나 지정이 바뀌지 않음)"
            report.unchanged.append(item)
            if apply:
                db.delete(snapshot)
            continue
        since = _designation_time(db, person.military_number)
        if since is None:
            item.reason = "편성 지정 변경 기록 없음"
            report.conflicts.append(item)
            continue
        later = _later_designation_edit(db, person.military_number, since)
        if later is not None:
            item.reason = f"이후 수동 변경 기록 ({later})"
            report.conflicts.append(item)
            continue
        if restore_annual and not snapshot.previous_annual_exists and annual.semester_completed is not None:
            item.reason = "편성이 만든 연차 기록에 학기 이수 값이 있음"
            report.conflicts.append(item)
            continue
        if restore_person:
            item.person_after = snapshot.previous_status
        if restore_annual and snapshot.previous_annual_exists:
            item.annual_after = snapshot.previous_annual_status
        elif restore_annual:
            item.annual_after = None
            item.annual_removed = True
        item.reason = "복원"
        report.reverted.append(item)
        if not apply:
            continue
        if restore_person:
            person.mobilization_status = snapshot.previous_status
        if restore_annual and snapshot.previous_annual_exists:
            annual.mobilization_status = snapshot.previous_annual_status
        elif restore_annual:
            db.delete(annual)
        db.delete(snapshot)
        db.flush()
        db.add(AuditLog(
            user_id=actor_user_id, actor_label=actor_label, action=REVERT_ACTION,
            table_name="person", entity_key=person.military_number,
            before_data=json.dumps({"mobilization_status": item.person_before,
                                    "annual_status": item.annual_before,
                                    "service_year": year}, ensure_ascii=False),
            after_data=json.dumps({"mobilization_status": item.person_after,
                                   "annual_status": item.annual_after,
                                   "annual_removed": item.annual_removed,
                                   "service_year": year}, ensure_ascii=False),
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        ))
        recalculate_person(db, person.military_number, max(1, year), "formation_designation_revert",
                           actor_label, actor_user_id=actor_user_id,
                           preserve_history=True, reconcile_assignments=False)
    db.flush()
    return report
