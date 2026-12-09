"""Read-only source facts for a staff-reviewed complaint draft."""
from datetime import date, datetime, timezone

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload

from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.training_schedule import TrainingNotification, TrainingSchedule
from user.app.models.prosecution_document import ProsecutionDocument
from user.app.services import prosecution_defaults
from user.app.services.organization_labels import squad_labels
from user.app.services.training import (
    load_training_inputs, training_absence_assessment,
)


def repeat_status(db: Session, person_id: str | None, *, exclude_id: str | None = None) -> str:
    person_id = (person_id or '').strip()
    if not person_id:
        return ''
    query = select(ProsecutionDocument.id).where(or_(
        ProsecutionDocument.person_id == person_id,
        and_(ProsecutionDocument.mode == 'manual',
             func.trim(func.json_extract(ProsecutionDocument.fields_json, '$.military_number')) == person_id),
    ))
    if exclude_id is not None:
        query = query.where(ProsecutionDocument.id != exclude_id)
    return 'repeat' if db.scalar(query.limit(1)) is not None else 'first'


def reserve_unit_names(db: Session, people: list[Person]) -> dict[int, str]:
    """Resolve actual unit names once, independent of the number of people."""
    return squad_labels(db, (person.squad_id for person in people), full_path=True)


def draft_sources(db: Session, person: Person, *, unit_code: str | None = None,
                  today: date | None = None) -> dict:
    today = today or prosecution_defaults.korea_today()
    inputs = load_training_inputs(db, [person])[person.military_number]
    records = list(db.scalars(select(Education).where(
        Education.person_id == person.military_number,
    ).options(selectinload(Education.schedule).selectinload(TrainingSchedule.sessions))
        .order_by(Education.scheduled_date, Education.id)).all())
    assessment = training_absence_assessment(db, person, inputs=inputs, today=today)
    evidence_ids = {record_id for trigger in assessment.triggers
                    for record_id in trigger['evidence_record_ids']}
    notifications = {
        row.education_id: row for row in db.scalars(select(TrainingNotification).where(
            TrainingNotification.education_id.in_(evidence_ids),
        )).all()
    } if evidence_ids else {}
    candidates = []
    for record in records:
        if record.id not in evidence_ids:
            continue
        sessions = record.schedule.sessions if record.schedule else []
        dates = sorted({session.session_date for session in sessions})
        if not dates and record.scheduled_date:
            dates = [record.scheduled_date]
        notification = notifications.get(record.id)
        candidates.append({
            'id': record.id, 'training_type': record.training_type,
            'training_round': record.training_round, 'service_year': record.education_year,
            'dates': [day.isoformat() for day in dates],
            'attendance_status': record.attendance_status,
            'confirmed_by': record.confirmed_by,
            'schedule_title': record.schedule.title if record.schedule else '',
            'training_year': record.training_year,
            # Session credited_hours is the allowed credit ceiling, not attended hours.
            'scheduled_hours': sum(session.credited_hours for session in sessions) if sessions else None,
            'completed_hours': record.training_hours,
            'confirmed_at': _utc_iso(record.confirmed_at),
            'location': (record.schedule.location or '') if record.schedule else '',
            'delivered_at': _utc_iso(notification.delivered_at) if notification else None,
            'recipient': (notification.recipient or '') if notification else '',
            'deliverer': (notification.deliverer or '') if notification else '',
            'absence_reason': record.absence_reason or '',
            'postponement_approved': record.id in inputs.excused_record_ids,
        })
    return {
        'document_defaults': prosecution_defaults.document_defaults(db, unit_code=unit_code, today=today),
        'repeat': repeat_status(db, person.military_number),
        'person': {'military_number': person.military_number, 'name': person.name,
                   'rank': person.rank or '', 'address': person.address or '',
                   'reserve_unit': reserve_unit_names(db, [person]).get(person.squad_id, '')},
        'is_target': bool(assessment.triggers),
        'reasons': list(dict.fromkeys(trigger['reason'] for trigger in assessment.triggers)),
        'records': candidates,
    }


def _utc_iso(value: datetime | None) -> str | None:
    # Training timestamps use UTC-naive values in SQLite.
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()
