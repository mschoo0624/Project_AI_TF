"""Batch reads must preserve training rules and reload after source changes."""

from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from user.app import models
from user.app.models.annual_status import AnnualStatus
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.training_schedule import TrainingSchedule, TrainingSession
from user.app.services import training


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    models.Person.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def make_person(db, key, rank="병장", year=3):
    person = Person(military_number=key, name=key, branch="육군", rank=rank,
                    service_year=year, mobilization_status="동원미지정")
    db.add(person)
    db.flush()
    return person


def make_record(db, person, year=1, status="무단불참", **values):
    fields = dict(person_id=person.military_number, education_year=year,
                  training_type="동원훈련Ⅱ형", training_round=1,
                  attendance_status=status, confirmed_by="reviewer", training_hours=0)
    fields.update(values)
    record = Education(**fields)
    db.add(record)
    db.flush()
    return record


def test_batch_inputs_match_direct_helper_queries(db):
    person = make_person(db, "officer", rank="중사", year=10)
    first = make_record(db, person, training_year=None)
    make_record(db, person, training_year=2025, training_round=2)
    make_record(db, person, year=2, status="이수", training_hours=8, source_kind="estimated")
    make_record(db, person, year=2, status="참석", training_hours=7)
    make_record(db, person, year=3, confirmed_by="")
    make_record(db, person, year=4, scheduled_date=date(2025, 5, 1), training_year=2025)
    db.add_all([
        AnnualStatus(person_id=person.military_number, service_year=5,
                     mobilization_status="학생예비군", semester_completed=False),
        Postponement(person_id=person.military_number, type="delay", status="approved",
                     reason="synthetic", education_record_id=first.id),
        Postponement(person_id=person.military_number, type="hold", status="approved",
                     reason="synthetic", start_date=date(2025, 4, 1), end_date=date(2025, 6, 1),
                     training_year=2025),
    ])
    schedule = TrainingSchedule(title="synthetic", training_type="동원훈련Ⅱ형",
                                training_round=1, service_year=3)
    db.add(schedule)
    db.flush()
    today = training._today_korea()
    db.add(TrainingSession(schedule_id=schedule.id, day_number=1,
                           session_date=today + timedelta(days=1)))
    make_record(db, person, year=3, status="scheduled", schedule_id=schedule.id,
                scheduled_date=today - timedelta(days=30))
    db.commit()

    inputs = training.load_training_inputs(db, [person])[person.military_number]
    assert inputs.overdue_count == training.reconcile_due_training_absences(db, person, today) == 0
    for year in range(11):
        status = training.mobilization_status_for_year(db, person, year)
        assert status == training.mobilization_status_for_year(db, person, year, inputs=inputs)
        assert training.completed_training_hours(db, person.military_number, year) == training.completed_training_hours(
            db, person.military_number, year, inputs=inputs)
        assert training.consecutive_unexcused_absences(db, person.military_number, year) == training.consecutive_unexcused_absences(
            db, person.military_number, year, inputs=inputs)
        assert training.training_completion_risk(db, person.military_number, year) == training.training_completion_risk(
            db, person.military_number, year, inputs=inputs)
        for carryover in (0, 8):
            makeup = training.officer_type_ii_makeup_required(db, person, year, status, carryover)
            assert makeup == training.officer_type_ii_makeup_required(db, person, year, status, carryover, inputs=inputs)
            assert training.training_absence_prosecution_reason(db, person, year, status, makeup) == training.training_absence_prosecution_reason(
                db, person, year, status, makeup, inputs=inputs)


def test_shared_inputs_keep_query_count_constant_and_default_calls_reload(db):
    people = [make_person(db, f"person-{index}", year=index % 11) for index in range(30)]
    record = make_record(db, people[0], training_type="동원훈련Ⅰ형", year=0)
    db.commit()
    for person in people:
        _ = person.military_number
    queries = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            queries.append(statement)

    event.listen(db.bind, "before_cursor_execute", capture)
    try:
        for count in (1, len(people)):
            queries.clear()
            inputs = training.load_training_inputs(db, people[:count])
            loaded_query_count = len(queries)
            results = [training.all_training_progress(db, person, inputs=inputs[person.military_number])
                       for person in people[:count]]
            assert len(queries) == loaded_query_count == 4
            assert results[0][0]["prosecution_risk"] is True
    finally:
        event.remove(db.bind, "before_cursor_execute", capture)

    record.attendance_status = "completed"
    record.training_hours = 28
    db.commit()
    changed = training.all_training_progress(db, people[0])[0]
    assert changed["prosecution_risk"] is False
    assert changed["completed_hours"] == 28
    record.attendance_status = "무단불참"
    record.training_hours = 0
    db.add(Postponement(person_id=people[0].military_number, type="hold", status="approved",
                        reason="synthetic", education_record_id=record.id))
    db.commit()
    approved = training.all_training_progress(db, people[0])[0]
    assert approved["prosecution_risk"] is False
    assert approved["absence_recorded"] is False
