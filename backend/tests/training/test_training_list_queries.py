"""Read-only training lists batch related rows and reuse person calculations."""

from datetime import date

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from user.app import models
from user.app.api.training_results import list_training_schedules
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.training_schedule import (
    TrainingNotification,
    TrainingSchedule,
    TrainingSession,
)
from user.app.schemas.training_results import TrainingScheduleRead
from user.app.services import training_results


@pytest.fixture
def db():
    engine = create_engine('sqlite://')
    models.Person.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def add_schedule(db, index):
    row = TrainingSchedule(title=f'training-{index}', training_type='동원훈련Ⅰ형',
                           training_round=1, service_year=1)
    row.sessions = [
        TrainingSession(day_number=2, session_date=date(2025, 5, 2), credited_hours=8),
        TrainingSession(day_number=1, session_date=date(2025, 5, 1), credited_hours=8),
    ]
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize('size', [1, 30])
def test_schedule_list_loads_sessions_in_one_batch(db, size):
    for index in range(size):
        add_schedule(db, index)
    db.commit()
    db.expunge_all()
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db.bind, 'before_cursor_execute', capture)
    try:
        result = [TrainingScheduleRead.model_validate(row) for row in list_training_schedules(db)]
    finally:
        event.remove(db.bind, 'before_cursor_execute', capture)
    assert [row.title for row in result] == [f'training-{index}' for index in reversed(range(size))]
    assert all([session.day_number for session in row.sessions] == [1, 2] for row in result)
    assert len(statements) == 2


@pytest.mark.parametrize('size', [1, 30])
def test_worklist_related_queries_do_not_grow_per_person_or_schedule(db, monkeypatch, size):
    monkeypatch.setattr(training_results, 'EARLY_DISMISSAL_ADVANCES_ROUND', False)
    for index in range(size):
        schedule = add_schedule(db, index)
        person = Person(military_number=f'test-{index}', name=f'name-{index}',
                        branch='육군', rank='병장', service_year=1)
        db.add(person)
        db.flush()
        db.add(Education(person_id=person.military_number, education_year=1,
                         training_type=schedule.training_type, training_round=1,
                         attendance_status='scheduled', training_hours=0, schedule_id=schedule.id))
    db.commit()
    db.expunge_all()
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db.bind, 'before_cursor_execute', capture)
    try:
        result = training_results.result_worklists(db, today=date(2026, 1, 1))
    finally:
        event.remove(db.bind, 'before_cursor_execute', capture)
    assert len(result['missing_results']) == size
    assert {row['name'] for row in result['missing_results']} == {f'name-{index}' for index in range(size)}
    assert all(row['last_session_date'] == date(2025, 5, 2) for row in result['missing_results'])
    assert all(not rows for key, rows in result.items() if key != 'missing_results')
    assert len(statements) == 5
    assert not db.new and not db.dirty and not db.deleted


def test_roster_reuses_progress_and_preserves_each_record_and_notification(db, monkeypatch):
    schedule = add_schedule(db, 0)
    person = Person(military_number='test-person', name='test-name', branch='육군',
                    rank='병장', service_year=1, mobilization_status='동원지정')
    db.add(person)
    db.flush()
    records = [Education(person_id=person.military_number, education_year=1,
                         training_type=schedule.training_type, training_round=1,
                         attendance_status=status, training_hours=0, schedule_id=schedule.id)
               for status in ('scheduled', '무단불참')]
    db.add_all(records)
    db.flush()
    db.add(TrainingNotification(education_id=records[0].id, status='pending'))
    schedule_id = schedule.id
    record_ids = [record.id for record in records]
    db.commit()
    db.expunge_all()
    calls = []
    original = training_results.all_training_progress

    def track_progress(session, owner, **kwargs):
        calls.append(owner.military_number)
        return original(session, owner, **kwargs)

    monkeypatch.setattr(training_results, 'all_training_progress', track_progress)
    result = training_results.schedule_roster(db, schedule_id, today=date(2026, 1, 1))
    assert calls == ['test-person']
    assert [row['education_id'] for row in result['roster']] == record_ids
    assert all(row['name'] == 'test-name' for row in result['roster'])
    assert result['roster'][0]['notification']['status'] == 'pending'
    assert result['roster'][1]['notification'] is None
    assert result['counts'] == {'attended': 0, 'completed': 0, 'absent': 1, 'missing': 1, 'deferred': 0}
    assert not db.new and not db.dirty and not db.deleted


def test_small_remainder_worklist_reuses_progress_for_same_person(db, monkeypatch):
    monkeypatch.setattr(training_results, 'EARLY_DISMISSAL_ADVANCES_ROUND', True)
    monkeypatch.setattr(training_results, 'SMALL_REMAINDER_REVIEW_HOURS', 4)
    person = Person(military_number='partial-person', name='partial-name', branch='육군',
                    rank='병장', service_year=1, mobilization_status='동원미지정')
    db.add(person)
    db.flush()
    db.add_all([
        Education(person_id=person.military_number, education_year=1, training_year=2025,
                  training_type='동원훈련Ⅱ형', training_round=training_round,
                  attendance_status='조기퇴소', training_hours=hours)
        for training_round, hours in [(1, 31), (2, 30)]
    ])
    db.commit()
    db.expunge_all()
    calls = []
    original = training_results.all_training_progress

    def track_progress(session, owner, **kwargs):
        calls.append(owner.military_number)
        return original(session, owner, **kwargs)

    monkeypatch.setattr(training_results, 'all_training_progress', track_progress)
    result = training_results.result_worklists(db, today=date(2026, 1, 1))
    assert calls == ['partial-person']
    assert [row['remaining_hours'] for row in result['small_remainder_reviews']] == [1, 2]
