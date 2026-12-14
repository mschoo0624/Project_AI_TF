"""Training review batching, read-only fallback and result allocation."""

from datetime import date

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from user.app import models
from user.app.api.reservists import list_training_review_targets
from user.app.models.education import Education
from user.app.models.training_recalculation import (
    TrainingCarryover, TrainingCarryoverResolution, TrainingYearResult,
)
from user.app.services.training import all_training_progress, load_training_inputs
from backend.tests.support.query_counter import select_queries
from backend.tests.support.training_data import add_person, add_result


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    models.Person.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_persisted_review_queries_do_not_grow_per_person_and_refresh_after_changes(db):
    first = add_person(db, "person-0")
    first_result = add_result(db, first, unmet_hours=32)
    db.commit()
    observed = []
    for size in (1, 25):
        if size > 1:
            for index in range(1, size):
                add_result(db, add_person(db, f"person-{index}"), unmet_hours=32)
            db.commit()
        with select_queries(db) as queries:
            review = list_training_review_targets(db)
        assert len(review) == size
        assert all(row["remaining_hours"] == 32 for row in review)
        observed.append(len(queries))
    assert observed[0] == observed[1]
    assert observed[1] <= 8

    first_result.counted_hours = 32
    first_result.unmet_hours = 0
    db.commit()
    assert "person-0" not in {row["military_number"] for row in list_training_review_targets(db)}


def test_batched_derived_records_preserve_allocations_and_review_states(db):
    person = add_person(db, "carryover", year=2)
    other = add_person(db, "review", year=1)
    add_result(db, person, unmet_hours=32)
    add_result(db, person, year=2, counted_hours=16, credited_hours=8, unmet_hours=8)
    add_result(db, other, needs_review_reason="student_semester_data_missing")
    carryover = TrainingCarryover(person_id=person.military_number, origin_year=1,
                                 training_type="동원훈련Ⅱ형", original_hours=32, remaining_hours=24)
    record = Education(person_id=person.military_number, education_year=2,
                       attendance_status="completed", training_hours=24)
    db.add_all([carryover, record])
    db.flush()
    db.add(TrainingCarryoverResolution(carryover_id=carryover.id, education_id=record.id, hours=8))
    db.commit()
    with select_queries(db) as queries:
        inputs = load_training_inputs(db, [person, other])
        loaded = len(queries)
        progress = all_training_progress(db, person, inputs=inputs[person.military_number])
        review = all_training_progress(db, other, inputs=inputs[other.military_number])
        assert len(queries) == loaded
    assert progress[2]["carryover_hours"] == 24
    assert progress[2]["recognized_hours"] == 24
    assert progress[2]["remaining_hours"] == 32
    assert review[1]["training_status"] == "NEEDS_REVIEW"
    assert review[1]["carryover_hours"] == 0
    assert review[1]["remaining_hours"] == 0
    assert review[1]["completed"] is False


def test_review_without_aggregates_never_changes_assignment_or_persists_results(db):
    person = add_person(db, "new")
    squad = models.Squad(name='1분대')
    db.add(squad)
    db.flush()
    person.squad_id = squad.id
    assignment = models.Assignment(person_id=person.military_number, squad_id=squad.id,
                                   assigned_date=date(2026, 1, 1), status='assigned')
    db.add(assignment)
    db.commit()
    writes = []
    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE')):
            writes.append(statement)
    event.listen(db.bind, 'before_cursor_execute', capture)
    try:
        result = list_training_review_targets(db)
        assert list_training_review_targets(db) == result
    finally:
        event.remove(db.bind, 'before_cursor_execute', capture)
    assert result[0]["military_number"] == "new"
    assert result[0]["remaining_hours"] == 32
    assert writes == []
    assert db.query(TrainingYearResult).count() == 0
    db.refresh(person)
    db.refresh(assignment)
    assert person.squad_id == squad.id
    assert assignment.status == 'assigned'
    assert not db.new and not db.dirty and not db.deleted


def test_read_only_fallback_offsets_old_unmet_hours_with_later_extra_hours(db):
    owner = add_person(db, 'later-completion', year=2)
    db.add(Education(person_id=owner.military_number, education_year=2,
                     training_type='동원훈련Ⅱ형', attendance_status='completed', training_hours=64))
    db.commit()
    assert list_training_review_targets(db) == []


def test_review_fallback_queries_stay_constant_without_persisting_aggregates(db):
    observed = []
    for size in (1, 25):
        for index in range(0 if size == 1 else 1, size):
            add_person(db, f'new-{index}')
        db.commit()
        with select_queries(db) as queries:
            result = list_training_review_targets(db)
        observed.append(len(queries))
        assert len(result) == size
        assert all(row['remaining_hours'] == 32 for row in result)
    assert observed[0] == observed[1]
    assert db.query(TrainingYearResult).count() == 0
