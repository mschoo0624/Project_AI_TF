"""Training hours are consumed once; incomplete hours never imply an absence."""

from datetime import date

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from user.app import models
from user.app.api.reservists import _current_roster_hours, list_prosecution_targets
from user.app.api.training import get_training_hours
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.training_recalculation import (
    TrainingCarryover,
    TrainingCarryoverResolution,
    TrainingYearResult,
)
from user.app.models.training_schedule import TrainingSchedule, TrainingSession
from user.app.services.training import all_training_progress
from user.app.services.training_recalculation import recalculate_person


@pytest.fixture
def db():
    engine = create_engine('sqlite://')
    models.Person.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def person(db):
    row = Person(military_number='test', name='시험', branch='육군', rank='병장',
                 service_year=2, discharge_date=date(2024, 1, 1),
                 mobilization_status='동원미지정', position='행정병')
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize('hours,current_unmet,carryover,remaining', [
    (0, 32, 32, 64), (8, 24, 32, 56), (32, 0, 32, 32), (40, 0, 24, 24), (64, 0, 0, 0),
])
def test_current_and_carried_hours_are_not_deducted_twice(db, hours, current_unmet, carryover, remaining):
    owner = person(db)
    if hours:
        db.add(Education(person_id=owner.military_number, education_year=2, training_year=2026,
                         training_type='동원훈련Ⅱ형', attendance_status='참석',
                         scheduled_date=date(2026, 5, 1), training_hours=hours))
    db.flush()
    recalculate_person(db, owner.military_number, today=date(2026, 10, 6))
    db.flush()
    result = db.scalar(select(TrainingYearResult).where(TrainingYearResult.service_year == 2))
    debt = db.scalar(select(TrainingCarryover).where(TrainingCarryover.origin_year == 1))
    assert result.unmet_hours == current_unmet
    assert debt.remaining_hours == carryover
    assert result.counted_hours == min(hours, 32)
    assert sum(row.hours for row in db.scalars(select(TrainingCarryoverResolution))) == max(0, hours - 32)
    current = all_training_progress(db, owner)[2]
    assert current['remaining_hours'] == remaining
    assert current['prosecution_risk'] is False
    assert _current_roster_hours(db, [owner])[owner.military_number]['remaining_hours'] == remaining
    recalculate_person(db, owner.military_number, today=date(2026, 10, 6))
    db.flush()
    assert all_training_progress(db, owner)[2]['remaining_hours'] == remaining


def test_result_correction_restores_only_the_hours_previously_consumed(db):
    owner = person(db)
    record = Education(person_id=owner.military_number, education_year=2, training_year=2026,
                       training_type='동원훈련Ⅱ형', attendance_status='참석', training_hours=40)
    db.add(record)
    db.flush()
    recalculate_person(db, owner.military_number, today=date(2026, 10, 6))
    record.training_hours = 8
    db.flush()
    recalculate_person(db, owner.military_number, today=date(2026, 10, 6))
    db.flush()
    assert all_training_progress(db, owner)[2]['remaining_hours'] == 56
    assert list(db.scalars(select(TrainingCarryoverResolution))) == []


def test_current_year_future_training_stays_scheduled_in_saved_projection_and_roster(db):
    owner = person(db)
    schedule = TrainingSchedule(title='예정 훈련', training_type='동원훈련Ⅱ형', training_round=1, service_year=2)
    schedule.sessions = [TrainingSession(day_number=1, session_date=date(2099, 5, 1), credited_hours=32)]
    db.add(schedule)
    db.flush()
    db.add(Education(person_id=owner.military_number, education_year=2, training_year=2099,
                     training_type='동원훈련Ⅱ형', attendance_status='scheduled', training_hours=0,
                     schedule_id=schedule.id, scheduled_date=date(2099, 5, 1)))
    db.flush()
    recalculate_person(db, owner.military_number, today=date(2026, 10, 6))
    db.flush()
    current = all_training_progress(db, owner)[2]
    assert current['training_status'] == '훈련 예정'
    assert current['remaining_hours'] > 0
    assert current['prosecution_risk'] is False
    summary = _current_roster_hours(db, [owner])[owner.military_number]
    assert summary['training_status'] == '훈련 예정'


def test_history_and_roster_use_the_same_cross_year_absence_incident_without_writes(db):
    owner = person(db)
    records = [Education(person_id=owner.military_number, education_year=1, training_year=year,
                         training_type='동원훈련Ⅱ형', training_round=round_number,
                         attendance_status='무단불참', training_hours=0, confirmed_by='담당자',
                         scheduled_date=date(year, month, 1))
               for year, round_number, month in [(2025, 1, 5), (2025, 2, 6), (2026, 3, 4)]]
    db.add_all(records)
    db.flush()
    cause_id = records[-1].id
    db.add(Education(person_id=owner.military_number, education_year=2, training_year=2026,
                     training_type='동원훈련Ⅱ형', training_round=1, attendance_status='이수',
                     training_hours=64, scheduled_date=date(2026, 5, 1)))
    db.commit()
    data = get_training_hours(owner.military_number, db)
    assert [row['id'] for row in data['records'] if row['prosecution_trigger']] == [cause_id]
    assert list_prosecution_targets(db)[0]['prosecution_absence_count'] == 3
    assert list_prosecution_targets(db)[0]['target_years'] == [1]
    assert list(db.scalars(select(TrainingYearResult))) == []
    assert not db.new and not db.dirty


@pytest.mark.parametrize('confirmed', [False, True])
def test_imported_third_round_is_prosecutable_only_when_absence_is_confirmed(db, confirmed):
    owner = person(db)
    db.add(Education(person_id=owner.military_number, education_year=2, training_year=2026,
                     training_type='동원훈련Ⅱ형', training_round=3, attendance_status='무단불참',
                     training_hours=0, confirmed_by='담당자' if confirmed else None,
                     scheduled_date=date(2026, 5, 1)))
    db.commit()
    data = get_training_hours(owner.military_number, db)
    assert len(data['records']) == 1
    assert data['records'][0]['prosecution_trigger'] is confirmed
    assert len(list_prosecution_targets(db)) == int(confirmed)
