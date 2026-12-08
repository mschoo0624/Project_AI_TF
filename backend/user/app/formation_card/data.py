"""Read stored personnel and training facts without recalculating or saving them."""

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from user.app.models.assignment import Assignment
from user.app.models.education import Education
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.models.training_recalculation import TrainingYearResult
from user.app.models.training_schedule import TrainingSchedule
from user.app.services.training import UNEXCUSED_ABSENCE
from user.app.services.training_recalculation import (
    _current_service_year, _today_korea, _training_type_key,
)

from .models import FormationCard, TrainingRecord, TrainingYear


def _date(value: date | None) -> str:
    return value.strftime('%Y.%m.%d') if value else ''


def _dates(days: list[date], training_type: str) -> str:
    """Mobilization training uses the whole period, including non-training days."""
    if days and _training_type_key(training_type) in {'동원훈련Ⅰ형', '동원훈련Ⅱ형'}:
        return f'{_date(min(days))} ~ {_date(max(days))}'
    periods: list[str] = []
    start = end = None
    for day in sorted(set(days)):
        if end is not None and day != end + timedelta(days=1):
            periods.append(_date(start) if start == end else f'{_date(start)} ~ {_date(end)}')
            start = None
        if start is None:
            start = day
        end = day
    if start is not None:
        periods.append(_date(start) if start == end else f'{_date(start)} ~ {_date(end)}')
    return ', '.join(periods)


def _formation_fields(db: Session, person: Person) -> dict[str, str]:
    fields = {'formation_unit': '', 'assigned_on': ''}
    squad = db.get(Squad, person.squad_id) if person.squad_id is not None else None
    if squad is None:
        return fields
    nodes = {node.id: node for node in db.scalars(select(OrganizationNode))}
    node = next((item for item in nodes.values() if item.squad_id == squad.id), None)
    names: list[str] = []
    visited: set[int] = set()
    while node is not None and node.id not in visited:
        visited.add(node.id)
        names.append(node.name)
        node = nodes.get(node.parent_id)
    fields['formation_unit'] = ' > '.join(reversed(names)) if names else squad.name
    assignment = db.scalar(select(Assignment).where(
        Assignment.person_id == person.military_number,
        Assignment.squad_id == person.squad_id,
        Assignment.status == 'assigned',
    ).order_by(Assignment.assigned_date.desc(), Assignment.id.desc()).limit(1))
    if assignment is not None:
        fields['assigned_on'] = _date(assignment.assigned_date)
    return fields


def _excusal_fields(db: Session, person: Person, today: date,
                    records: list[Education]) -> dict[str, str]:
    holds: list[Postponement] = []
    delays: list[Postponement] = []
    for row in db.scalars(select(Postponement).where(
        Postponement.person_id == person.military_number,
        Postponement.status == 'approved',
    ).order_by(Postponement.start_date, Postponement.id)):
        if ((row.training_year is not None and row.training_year != today.year)
                or (row.start_date is not None and row.start_date > today)
                or (row.end_date is not None and row.end_date < today)):
            continue
        if row.type in {'hold', '보류', '법규보류', '방침보류'}:
            holds.append(row)
        elif row.type in {'delay', '연기'}:
            delays.append(row)

    def period(row: Postponement) -> str:
        if row.start_date is None and row.end_date is None:
            return ''
        return f'{_date(row.start_date)} ~ {_date(row.end_date)}'

    by_id = {record.id: record for record in records if record.source_kind != 'estimated'}
    return {
        'hold_kind': '\n'.join(row.type if row.type != 'hold' else '보류' for row in holds),
        'hold_period': '\n'.join(period(row) for row in holds),
        # An application reason does not establish the person's occupation.
        'delay_type': '\n'.join(by_id[row.education_record_id].training_type
                                if row.education_record_id in by_id else '' for row in delays),
        'delay_reason': '\n'.join(row.reason for row in delays),
        'delay_period': '\n'.join(period(row) for row in delays),
    }


def _training_record(record: Education) -> TrainingRecord:
    if record.source_kind == 'estimated':
        # Imports with hours only contain synthetic type, round and calendar year.
        return TrainingRecord(completed_hours=str(record.training_hours))
    sessions = record.schedule.sessions if record.schedule is not None else []
    days = [session.session_date for session in sessions]
    if not days and record.scheduled_date is not None:
        days = [record.scheduled_date]
    planned = sum(session.credited_hours for session in sessions)
    completed = record.training_hours or 0
    result = {'completed': '이수', 'attended': '참석',
              'scheduled': '훈련 예정', 'postponed': '연기', 'round_hold': '보류'}.get(
                  record.attendance_status, record.attendance_status or '')
    if record.attendance_status in UNEXCUSED_ABSENCE:
        result = '무단불참'
    return TrainingRecord(
        training_type=record.training_type or '', dates=_dates(days, record.training_type or ''),
        progress=f'{completed}/{planned}' if planned > 0 else '',
        planned_hours=str(planned) if planned > 0 else '',
        completed_hours=str(completed),
        remaining_hours=str(max(0, planned - completed)) if planned > 0 else '',
        result=result,
        location=(record.schedule.location or '') if record.schedule is not None else '',
    )


def build_card(db: Session, person: Person, *, today: date | None = None) -> FormationCard:
    today = today or _today_korea()
    current_year, _ = _current_service_year(person, today)
    records = list(db.scalars(select(Education).where(
        Education.person_id == person.military_number,
    ).options(selectinload(Education.schedule).selectinload(TrainingSchedule.sessions))
        .order_by(Education.education_year, Education.scheduled_date, Education.id)))

    years: dict[int, list[TrainingRecord]] = defaultdict(list)
    detailed_keys = {(row.education_year, _training_type_key(row.training_type or ''))
                     for row in records}
    estimated_years: set[int] = set()
    for row in records:
        has_training = (row.training_hours or 0) > 0 or (
            row.source_kind != 'estimated' and row.attendance_status in UNEXCUSED_ABSENCE
        )
        if 1 <= row.education_year <= current_year and has_training:
            years[row.education_year].append(_training_record(row))
            if row.source_kind == 'estimated':
                estimated_years.add(row.education_year)

    for row in db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.service_year.between(1, current_year),
        TrainingYearResult.counted_hours > 0,
    ).order_by(TrainingYearResult.service_year, TrainingYearResult.training_type)):
        key = (row.service_year, _training_type_key(row.training_type))
        if key not in detailed_keys and row.service_year not in estimated_years:
            # A stored total can supply hours, but not an event date or attendance result.
            years[row.service_year].append(TrainingRecord(
                training_type=row.training_type, completed_hours=str(row.counted_hours),
            ))

    fields = {
        'name': person.name, 'military_number': person.military_number,
        'address': person.address or '', 'position': person.position or '',
        'callup_unit': person.callup_unit or '', 'branch': person.branch or '',
        'rank': person.rank or '', 'discharge_date': _date(person.discharge_date),
    }
    fields.update(_formation_fields(db, person))
    fields.update(_excusal_fields(db, person, today, records))
    return FormationCard(
        fields=fields,
        years=[TrainingYear(year, years[year]) for year in range(1, current_year + 1)],
        printed_on=today,
    )
