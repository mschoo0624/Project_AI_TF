"""Historical prosecution examples and targeted replacement of the retired ten."""

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
import sqlite3

import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session

import demo_prosecution as examples
from demo_training_dates import demo_operation_dates, demo_training_location
from user.app import database, models  # noqa: F401
from user.app.api.reservists import list_prosecution_targets
from user.app.database import Base
from user.app.models.annual_status import AnnualStatus
from user.app.models.audit_log import AuditLog
from user.app.models.education import Education
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.training_recalculation import TrainingCarryover
from user.app.models.training_schedule import TrainingNotification, TrainingSchedule, TrainingSession
from user.app.services import training, training_recalculation
from user.app.services.prosecution_draft import draft_sources
from user.app.worklog.repository import SCHEMA


TODAY = date(2026, 12, 10)
KST = timezone(timedelta(hours=9))
PROFILES = {
    "14-DEMO0001": ("백진호", "중사", 4, "동원지정", "동원훈련Ⅰ형", 1),
    "23-DEMO0002": ("김동원", "병장", 1, "동원지정", "동원훈련Ⅰ형", 1),
    "23-DEMO0003": ("이동미", "병장", 1, "동원미지정", "동원훈련Ⅱ형", 3),
    "19-DEMO0004": ("박기본", "병장", 5, "동원미지정", "기본훈련", 3),
    "19-DEMO0005": ("최작계", "병장", 5, "동원미지정", "작계훈련", 3),
    "23-DEMO0006": ("정학생", "병장", 1, "학생예비군", "기본훈련", 3),
}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(training, "_today_korea", lambda: TODAY)
    monkeypatch.setattr(training_recalculation, "_today_korea", lambda: TODAY)
    path = tmp_path / "examples.db"
    engine = create_engine(f"sqlite:///{path}")

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with sqlite3.connect(path) as raw:
        raw.executescript(SCHEMA)
    with Session(engine) as db, db.begin():
        db.add(OrganizationNode(kind="root", name="검증동대"))
    yield engine, path
    engine.dispose()


def seed(engine):
    with Session(engine) as db, db.begin():
        return examples.seed_prosecution_examples(db, today=TODAY)


def replace(engine):
    with Session(engine) as db, db.begin():
        return examples.replace_prosecution_examples(db, today=TODAY)


def snapshot(path):
    with sqlite3.connect(path) as raw:
        return tuple(raw.iterdump())


def test_six_historical_people_are_the_actual_prosecution_targets(store):
    engine, _ = store
    seed(engine)
    with Session(engine) as db:
        targets = {row["military_number"]: row for row in list_prosecution_targets(db)}
        assert set(targets) == set(PROFILES) == examples.EXAMPLE_PERSON_IDS
        assert not set(targets) & examples.LEGACY_PERSON_IDS
        for person_id, (name, rank, year, mobilization, kind, rounds) in PROFILES.items():
            person = db.get(Person, person_id)
            assert (person.name, person.rank, person.service_year, person.mobilization_status) == (
                name, rank, year, mobilization,
            )
            assert person.branch == "육군"
            assert person.is_test_data and person.squad_id is None
            assert person.callup_unit is None and person.assembly_time is None
            assert person.response_time is None and person.callup_release_date is None
            if person_id != "14-DEMO0001":
                assert person.unit is None and person.specialty is None and person.position == ""
            source = draft_sources(db, person, today=TODAY)
            assert source["is_target"] and source["repeat"] == "first"
            assert source["person"]["reserve_unit"] == ""
            assert len(source["records"]) == rounds
            assert {row["training_type"] for row in source["records"]} == {kind}
            assert [row["training_round"] for row in source["records"]] == list(range(1, rounds + 1))
            assert all(row["attendance_status"] == "무단불참" for row in source["records"])
            assert all(row["completed_hours"] == 0 and not row["postponement_approved"]
                       for row in source["records"])
            assert targets[person_id]["prosecution_absence_count"] == rounds
            assert targets[person_id]["target_years"] == [year]


def test_previous_years_are_complete_without_artificial_absence_debts(store):
    engine, _ = store
    seed(engine)
    with Session(engine) as db:
        records = list(db.scalars(select(Education)))
        assert len(records) == 29
        assert Counter(row.attendance_status == "무단불참" for row in records) == {True: 14, False: 15}
        assert len(list(db.scalars(select(AnnualStatus)))) == 17
        for person in db.scalars(select(Person)):
            prior = [row for row in records if row.person_id == person.military_number
                     and row.education_year < person.service_year]
            assert {row.education_year for row in prior} == set(range(1, person.service_year))
            assert all(row.training_hours == sum(day.credited_hours for day in row.schedule.sessions)
                       and row.attendance_status in {"completed", "이수"} for row in prior)
            progress = training.all_training_progress(db, person)
            for row in progress:
                if 1 <= row["service_year"] < person.service_year:
                    assert row["unmet_required_hours"] == 0
                    assert row["remaining_hours"] == 0
                    assert not row["needs_review_reason"]
            assert not db.scalar(select(TrainingCarryover.id).where(
                TrainingCarryover.person_id == person.military_number,
                TrainingCarryover.origin_year < person.service_year,
                TrainingCarryover.remaining_hours > 0,
            ))


def test_later_year_seed_advances_service_year_without_shifting_historical_training(store, monkeypatch):
    engine, _ = store

    def history(db):
        return [
            (row.person_id, row.education_year, row.training_year, row.scheduled_date,
             row.training_type, row.training_round, row.attendance_status, row.training_hours,
             tuple((day.session_date, day.credited_hours) for day in row.schedule.sessions))
            for row in db.scalars(select(Education).order_by(Education.id))
        ]

    with Session(engine) as db:
        examples.seed_prosecution_examples(db, today=TODAY)
        original_history = history(db)
        original_profiles = {person.military_number: (person.service_year, person.discharge_date)
                             for person in db.scalars(select(Person))}
        db.rollback()
    next_year = date(2027, 12, 10)
    monkeypatch.setattr(training, "_today_korea", lambda: next_year)
    monkeypatch.setattr(training_recalculation, "_today_korea", lambda: next_year)
    with Session(engine) as db, db.begin():
        examples.seed_prosecution_examples(db, today=next_year)
        assert history(db) == original_history
        assert len(original_history) == 29
        for person in db.scalars(select(Person)):
            old_year, discharge = original_profiles[person.military_number]
            assert person.service_year == old_year + 1
            assert person.discharge_date == discharge
        assert {row["military_number"] for row in list_prosecution_targets(db)} == examples.EXAMPLE_PERSON_IDS
        assert not set(db.scalars(select(Person.military_number))) & examples.LEGACY_PERSON_IDS


def test_sessions_venues_and_notice_receipts_remain_consistent(store):
    engine, _ = store
    seed(engine)
    with Session(engine) as db:
        occupied, person_days, shared = {}, set(), Counter()
        for row in db.scalars(select(Education)):
            sessions = row.schedule.sessions
            required = sum(day.credited_hours for day in sessions)
            assert row.schedule.location == demo_training_location(row.training_type, required, "검증동대")
            assert row.scheduled_date == sessions[0].session_date
            assert row.training_year == row.scheduled_date.year == 2026 - (
                row.person.service_year - row.education_year)
            if row.training_type in {"동원훈련Ⅰ형", "동원훈련Ⅱ형"}:
                assert len(sessions) == (3 if required == 28 else 4)
                assert [day.session_date.weekday() for day in sessions] == list(range(len(sessions)))
            elif row.training_type == "기본훈련":
                assert len(sessions) == 1 and sessions[0].session_date.weekday() == 4
            else:
                assert row.training_type.startswith("작계훈련") and required == 6
                assert len(sessions) == 1
                assert sessions[0].session_date.weekday() < 5
                if row.training_round == 1:
                    half = 0 if "전반기" in (row.notes or "") else 1
                    week = sessions[0].session_date - timedelta(days=sessions[0].session_date.weekday())
                    assert week == demo_operation_dates(row.training_year)[half]
            for day in sessions:
                place_day = (row.schedule.location, day.session_date)
                assert occupied.setdefault(place_day, row.training_type) == row.training_type
                person_day = (row.person_id, day.session_date)
                assert person_day not in person_days
                person_days.add(person_day)
            shared[row.schedule_id] += 1
            notification = db.get(TrainingNotification, row.id)
            assert notification.status == "sent"
            delivered = notification.delivered_at.replace(tzinfo=timezone.utc).astimezone(KST)
            assert delivered.time() == time(14, 30)
            assert delivered.weekday() < 5
            assert (row.scheduled_date - delivered.date()).days >= 14
            assert notification.recipient == f"{row.person.name}(본인)"
            assert notification.deliverer == "홍길동"
        assert max(shared.values()) > 1
        assert not db.execute(text("PRAGMA foreign_key_check")).all()


def test_targeted_seed_preserves_other_marked_training_dates(store):
    engine, _ = store
    with Session(engine) as db, db.begin():
        person = Person(military_number="TEST-9999", name="가상 보존 대상", is_test_data=True,
                        service_year=5, rank="병장", unit="검증동대", mobilization_status="동원미지정")
        schedule = TrainingSchedule(title="직접 조정한 예시 일정", training_type="기본훈련",
                                    training_round=1, service_year=5, location="기존 훈련장",
                                    sessions=[TrainingSession(day_number=1,
                                              session_date=date(2026, 11, 18), credited_hours=8)])
        db.add_all([person, schedule])
        db.flush()
        record = Education(person_id=person.military_number, education_year=5, training_year=2026,
                           training_type="기본훈련", training_round=1, scheduled_date=date(2026, 11, 18),
                           schedule=schedule, attendance_status="completed", training_hours=8,
                           notes="가상 테스트 자료")
        db.add(record)
        db.flush()
        record_id, schedule_id = record.id, schedule.id
        before = {
            "education": db.execute(select(Education.__table__).where(Education.id == record_id)).all(),
            "schedule": db.execute(select(TrainingSchedule.__table__).where(TrainingSchedule.id == schedule_id)).all(),
            "sessions": db.execute(select(TrainingSession.__table__).where(TrainingSession.schedule_id == schedule_id)).all(),
        }
    seed(engine)
    with Session(engine) as db:
        assert db.execute(select(Education.__table__).where(Education.id == record_id)).all() == before["education"]
        assert db.execute(select(TrainingSchedule.__table__).where(TrainingSchedule.id == schedule_id)).all() == before["schedule"]
        assert db.execute(select(TrainingSession.__table__).where(TrainingSession.schedule_id == schedule_id)).all() == before["sessions"]


def legacy_setup(engine):
    """Ten retired people, a shared event, and historical records outside the replacement."""
    with Session(engine) as db, db.begin():
        shared = TrainingSchedule(title="공유 훈련", training_type="기본훈련", training_round=1,
                                  service_year=1, sessions=[TrainingSession(
                                      day_number=1, session_date=date(2026, 3, 6), credited_hours=8)])
        orphan = TrainingSchedule(title="교체할 훈련", training_type="동원훈련Ⅰ형", training_round=1,
                                  service_year=1, sessions=[TrainingSession(
                                      day_number=1, session_date=date(2026, 3, 9), credited_hours=8)])
        db.add_all([shared, orphan])
        people = []
        for index, person_id in enumerate(sorted(examples.LEGACY_PERSON_IDS)):
            label = "일형고발" if index < 5 else "이형3회고발"
            person = Person(military_number=person_id, name=f"가상{label}{index % 5 + 1}",
                            is_test_data=True, service_year=1, rank="병장",
                            mobilization_status="동원미지정")
            db.add(person)
            people.append(person)
        outside = Person(military_number="OUTSIDE", name="보존할 인원", service_year=1)
        db.add(outside)
        db.flush()
        for person in [*people, outside]:
            db.add(AnnualStatus(person_id=person.military_number, service_year=1,
                                mobilization_status="동원미지정"))
            schedule = shared if person in (people[0], outside) else orphan
            row = Education(person_id=person.military_number, education_year=1,
                            training_year=2026, scheduled_date=schedule.sessions[0].session_date,
                            schedule_id=schedule.id, training_type=schedule.training_type,
                            training_hours=8, attendance_status="completed")
            db.add(row)
            db.flush()
            db.add(TrainingNotification(education_id=row.id, status="sent"))
        db.add(AuditLog(action="historical", table_name="person", entity_key=people[0].military_number))
        db.execute(text("INSERT INTO worklog_day(date, created_at) VALUES ('2026-03-01', '2026-03-01')"))
        db.execute(text("INSERT INTO worklog_event(date, occurred_at, category, action, summary, actor, "
                        "people_json, details_json) VALUES ('2026-03-01','2026-03-01','training','old',"
                        "'보존할 기록','담당자',:people,'{}')"), {"people": '["TEST-0031"]'})
        return shared.id, orphan.id


def test_replacement_preserves_unrelated_people_shared_schedule_and_history(store):
    engine, _ = store
    shared_id, _ = legacy_setup(engine)
    with Session(engine) as db:
        preserved = {name: db.execute(text(f"SELECT * FROM {name}")).all()
                     for name in ("audit_log", "worklog_day", "worklog_event", "organization_node")}
        outside = db.scalar(select(Education).where(Education.person_id == "OUTSIDE"))
        outside_id = outside.id
        outside_notification = db.get(TrainingNotification, outside_id).status
    replace(engine)
    with Session(engine) as db:
        assert set(db.scalars(select(Person.military_number))) == examples.EXAMPLE_PERSON_IDS | {"OUTSIDE"}
        assert db.get(TrainingSchedule, shared_id) is not None
        # SQLite may reuse deleted IDs; the retired schedule itself must be absent.
        assert db.scalar(select(TrainingSchedule.id).where(TrainingSchedule.title == "교체할 훈련")) is None
        assert db.get(Education, outside_id).person_id == "OUTSIDE"
        assert db.get(Education, outside_id).schedule_id == shared_id
        assert db.get(TrainingNotification, outside_id).status == outside_notification
        for name, rows in preserved.items():
            current = db.execute(text(f"SELECT * FROM {name}")).all()
            if name == "audit_log":
                assert all(row in current for row in rows)
                assert len(current) == len(rows) + 6
            else:
                assert current == rows
        assert not db.execute(text("PRAGMA foreign_key_check")).all()


def test_repeating_completed_replacement_does_not_rewrite_database(store):
    engine, path = store
    legacy_setup(engine)
    replace(engine)
    before = path.read_bytes()
    replace(engine)
    assert path.read_bytes() == before


@pytest.mark.parametrize("conflict", ["partial_legacy", "foreign_legacy", "example_collision"])
def test_replacement_rejects_ambiguous_people_without_changes(store, conflict):
    engine, path = store
    if conflict != "partial_legacy":
        legacy_setup(engine)
    with Session(engine) as db, db.begin():
        if conflict == "partial_legacy":
            db.add(Person(military_number="TEST-0031", name="가상일형고발1", is_test_data=True))
        elif conflict == "foreign_legacy":
            db.get(Person, "TEST-0031").name = "실제 사용자 데이터"
            db.get(Person, "TEST-0031").is_test_data = False
        else:
            db.add(Person(military_number="14-DEMO0001", name="동일 군번의 다른 인원", is_test_data=False))
    before = snapshot(path)
    with pytest.raises(ValueError):
        replace(engine)
    assert snapshot(path) == before


def test_failed_seed_rolls_back_replacement_and_can_be_retried(store, monkeypatch):
    engine, path = store
    legacy_setup(engine)
    before = snapshot(path)
    real_seed = examples.seed_prosecution_examples

    def fail_after_seed(db, *, today):
        real_seed(db, today=today)
        raise RuntimeError("simulated seed failure")

    with monkeypatch.context() as patch:
        patch.setattr(examples, "seed_prosecution_examples", fail_after_seed)
        with pytest.raises(RuntimeError, match="simulated seed failure"):
            replace(engine)
    assert snapshot(path) == before
    replace(engine)
    with Session(engine) as db:
        assert set(db.scalars(select(Person.military_number))) == examples.EXAMPLE_PERSON_IDS | {"OUTSIDE"}


def test_prepared_database_startup_preserves_six_without_recreating_retired_people(store, monkeypatch):
    engine, _ = store
    seed(engine)
    with Session(engine) as db:
        before = {table: db.execute(Base.metadata.tables[table].select()).all()
                  for table in ("person", "education", "annual_status", "training_schedule", "training_session")}
    monkeypatch.setattr(database, "engine", engine)
    database.init_db(repair_legacy_data=False)
    database.init_db(repair_legacy_data=False)
    with Session(engine) as db:
        for table, rows in before.items():
            assert db.execute(Base.metadata.tables[table].select()).all() == rows
        assert not set(db.scalars(select(Person.military_number))) & examples.LEGACY_PERSON_IDS
