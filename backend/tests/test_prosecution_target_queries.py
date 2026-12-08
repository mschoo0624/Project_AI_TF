"""Candidate filtering and query reuse, using only synthetic in-memory records."""

from datetime import date

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from user.app import models
from user.app.api import reservists
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.services.training import all_training_progress, training_absence_prosecution_reason


@pytest.fixture
def db():
    engine = create_engine('sqlite://')
    models.Person.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def person(db, key, year=1):
    row = Person(military_number=key, name=key, branch='육군', rank='병장',
                 service_year=year, mobilization_status='동원미지정')
    db.add(row)
    db.flush()
    return row


def record(db, owner, year=1, training_type='동원훈련Ⅰ형', training_round=1,
           status='무단불참', confirmer='reviewer', hours=0):
    row = Education(person_id=owner.military_number, education_year=year,
                    training_type=training_type, training_round=training_round,
                    attendance_status=status, confirmed_by=confirmer, training_hours=hours,
                    scheduled_date=date(2025, 5, 1), training_year=2025)
    db.add(row)
    db.flush()
    return row


def test_candidate_filter_preserves_full_scan_results_and_skips_unrelated_people(db, monkeypatch):
    person(db, 'no-record')
    record(db, person(db, 'unconfirmed'), confirmer=None)
    record(db, person(db, 'empty-confirmer'), confirmer='')
    record(db, person(db, 'year-zero', 0), year=0)
    record(db, person(db, 'year-two', 2), year=2, status='unexcused_absence')
    historical = person(db, 'historical', 5)
    for number in (1, 2, 3):
        row = record(db, historical, training_type='동원훈련Ⅱ형',
                     training_round=number, status='무단_불참')
        row.scheduled_date = date(2025, number, 1)

    fulfilled = person(db, 'fulfilled')
    record(db, fulfilled, training_type='동원훈련Ⅱ형', training_round=3,
           status='이수', hours=32)
    record(db, fulfilled, training_type='동원훈련Ⅱ형', training_round=3)
    corrected = person(db, 'latest-fixed')
    # A later, separate completion does not amend the earlier absence incident.
    record(db, corrected, training_type='동원훈련Ⅱ형', training_round=3)
    record(db, corrected, training_type='동원훈련Ⅱ형', training_round=3,
           status='이수', hours=32)

    held = person(db, 'hold')
    held_record = record(db, held)
    db.add(Postponement(person_id=held.military_number, type='hold', status='approved',
                        reason='test', education_record_id=held_record.id))
    delayed = person(db, 'delay')
    record(db, delayed)
    db.add(Postponement(person_id=delayed.military_number, type='delay', status='approved',
                        reason='test', start_date=date(2025, 4, 1), end_date=date(2025, 6, 1)))
    multiple = person(db, 'multiple', 2)
    record(db, multiple, confirmer=' ')
    record(db, multiple, year=2)
    db.commit()

    expected = []
    for owner in db.scalars(select(Person).order_by(Person.military_number)):
        targets = [row for row in all_training_progress(db, owner)
                   if row['prosecution_status'] == '고발대상자']
        if targets:
            expected.append((owner.military_number, [row['service_year'] for row in targets],
                             targets[-1]['prosecution_reason'],
                             max(row['consecutive_unexcused_absences'] for row in targets)))

    evaluated = []

    def track_progress(session, owner, *, inputs=None):
        evaluated.append(owner.military_number)
        return all_training_progress(session, owner, inputs=inputs)

    monkeypatch.setattr(reservists, 'all_training_progress', track_progress)
    actual = reservists.list_prosecution_targets(db)
    assert [(row['military_number'], row['target_years'], row['prosecution_reason'],
             row['consecutive_unexcused_absences']) for row in actual] == expected
    assert [row['military_number'] for row in actual] == ['historical', 'latest-fixed', 'multiple', 'year-two', 'year-zero']
    assert next(row['target_years'] for row in actual if row['military_number'] == 'multiple') == [2]
    assert evaluated == ['delay', 'fulfilled', 'historical', 'hold', 'latest-fixed', 'multiple', 'year-two', 'year-zero']
    assert not db.new and not db.dirty and not db.deleted


def test_excusal_lookup_does_not_repeat_for_each_training_record(db):
    owner = person(db, 'held-with-many-records')
    absent = record(db, owner)
    db.add(Postponement(person_id=owner.military_number, type='hold', status='approved',
                        reason='test', education_record_id=absent.id))
    db.commit()
    queries = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if 'FROM postponement' in statement:
            queries.append(statement)

    event.listen(db.bind, 'before_cursor_execute', capture)
    try:
        for extra_records in (0, 30):
            for _ in range(extra_records):
                record(db, owner, status='이수', hours=1)
            db.commit()
            queries.clear()
            assert training_absence_prosecution_reason(db, owner, 1, '동원미지정', False) is None
            assert len(queries) == 1
    finally:
        event.remove(db.bind, 'before_cursor_execute', capture)


def test_prosecution_queries_are_batched_and_unit_names_are_not_ids(db):
    squad = models.Squad(id=17, name='1분대')
    root = models.OrganizationNode(name='가상동대', kind='root')
    db.add_all([squad, root])
    db.flush()
    platoon = models.OrganizationNode(name='2소대', kind='platoon', parent_id=root.id)
    db.add(platoon)
    db.flush()
    db.add(models.OrganizationNode(name='1분대', kind='squad', parent_id=platoon.id, squad_id=squad.id))
    observed, queries = [], []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith('SELECT'):
            queries.append(statement)

    event.listen(db.bind, 'before_cursor_execute', capture)
    try:
        for size in (1, 25):
            for index in range(0 if size == 1 else 1, size):
                owner = person(db, f'batch-{index}')
                owner.squad_id = squad.id
                record(db, owner)
            db.commit()
            queries.clear()
            result = reservists.list_prosecution_targets(db)
            observed.append(len(queries))
            assert len(result) == size
            assert all(row['reserve_unit'] == '가상동대 > 2소대 > 1분대' for row in result)
        assert observed[0] == observed[1]
        assert observed[0] <= 10
    finally:
        event.remove(db.bind, 'before_cursor_execute', capture)
