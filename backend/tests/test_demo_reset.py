"""Reset safety and real page linkage using only isolated, fictional data."""

from collections import Counter
from datetime import date, timedelta
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session

from demo_training_dates import demo_operation_dates, demo_training_location, demo_training_sessions
import reset_test_data as seed
from user.app.api import auth, dashboard, postponements, reservists, squads, training, training_results, transfers, travel, unit_schedules
from user.app.database import Base, get_db
from user.app.models.education import Education
from user.app.models.annual_status import AnnualStatus
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.models.transfer_intake import TransferIntake
from user.app.models.user import User
from user.app.services.auth import issue_session, resolve_session
from user.app.services.person_status import assignment_blockers, operational_statuses
from user.app.services.assignment import (
    auto_assign_people, classify_person_specialty, classify_specialty, confirm_assignment_selections,
    formation_group, is_test_fixture_person,
)
from user.app.services.specialties import SPECIALTY_CATALOG, TEST_POSITION_SPECIALTIES
from user.app.services.person_profile import save_profile
from user.app.services.training_recalculation import _today_korea
from user.app.worklog.repository import SCHEMA


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "demo.db"
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with sqlite3.connect(path) as raw:
        raw.executescript(SCHEMA)
        raw.execute("CREATE TABLE submissions(id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        raw.execute("INSERT INTO submissions VALUES ('old', '{}')")
        raw.execute("INSERT INTO worklog_day(date, created_at) VALUES ('2000-01-01', '2000-01-01')")
    with Session(engine) as db:
        squads = [Squad(name=f"가상분대{i}") for i in range(5)]
        db.add_all(squads)
        db.flush()
        db.add_all(OrganizationNode(kind="squad", name=row.name, squad_id=row.id) for row in squads)
        db.add(Person(military_number="OLD", name="old", branch="육군", service_year=1,
                      rank="병장", position="소총수", mobilization_status="동원미지정"))
        user = User(username="old", password_hash="old", role="approver")
        db.add(user)
        db.flush()
        token, _ = issue_session(db, user)
        db.commit()
    yield engine, path, token
    engine.dispose()


def perform_reset(engine):
    with Session(engine) as db:
        with db.begin():
            return seed.reset_test_data(db, _today_korea())


@pytest.mark.parametrize("hours,expected_hours", [(28, (8, 12, 8)), (32, (8, 8, 8, 8))])
@pytest.mark.parametrize("kind", ["동원훈련Ⅰ형", "동원훈련Ⅱ형"])
@pytest.mark.parametrize("offset", range(7))
def test_demo_training_week_is_monday_based(kind, hours, expected_hours, offset):
    sessions = demo_training_sessions(date(2026, 12, 7) + timedelta(days=offset), kind, hours)
    assert tuple(day.weekday() for day, _ in sessions) == tuple(range(len(expected_hours)))
    assert tuple(credit for _, credit in sessions) == expected_hours
    assert sessions[0][0] == date(2026, 12, 7)


def test_demo_training_dates_keep_year_and_future_boundaries():
    assert demo_training_sessions(date(2026, 1, 1), "동원훈련Ⅰ형", 28)[0][0] == date(2026, 1, 5)
    assert demo_training_sessions(date(2025, 12, 31), "동원훈련Ⅱ형", 32)[-1][0] == date(2025, 12, 25)
    assert demo_training_sessions(date(2026, 12, 12), "동원훈련Ⅱ형", 32,
                                  not_before=date(2026, 12, 11))[0][0] == date(2026, 12, 14)
    assert demo_training_sessions(date(2026, 12, 10), "기본훈련", 8) == ((date(2026, 12, 11), 8),)
    assert demo_training_sessions(date(2027, 1, 1), "학생예비군", 8) == ((date(2027, 1, 1), 8),)
    assert demo_training_sessions(date(2026, 12, 28), "기본훈련", 8)[0][0] == date(2026, 12, 25)
    with pytest.raises(ValueError):
        demo_training_sessions(date(2026, 12, 28), "기본훈련", 8, not_before=date(2026, 12, 28))
    assert demo_training_sessions(date(2026, 11, 18), "작계훈련(전·후반기)", 12, completed=True) == (
        (date(2026, 3, 9), 6), (date(2026, 9, 14), 6),
    )
    assert demo_training_sessions(date(2026, 11, 18), "작계훈련(전·후반기)", 12) == (
        (date(2026, 11, 16), 6), (date(2026, 11, 23), 6),
    )


def test_seeded_mobilization_periods_match_records_and_required_hours(database):
    engine, _, _ = database
    today = date(2026, 12, 10)
    with Session(engine) as db:
        with db.begin():
            seed.reset_test_data(db, today)
        records = list(db.scalars(select(Education)))
        assert all(row.schedule is not None for row in records)
        occupied = {}
        person_days = set()
        for row in records:
            sessions = row.schedule.sessions
            required = sum(session.credited_hours for session in sessions)
            assert row.schedule.location == demo_training_location(row.training_type, required, row.person.unit)
            group = "기본훈련" if row.training_type == "학생예비군" else row.training_type
            for session in sessions:
                key = (session.session_date, row.schedule.location)
                assert occupied.setdefault(key, group) == group
                person_day = (row.person_id, session.session_date)
                assert person_day not in person_days
                person_days.add(person_day)
            if row.training_type in {"기본훈련", "학생예비군"}:
                assert sessions[0].session_date.weekday() == 4
            elif row.training_type.startswith("작계훈련"):
                assert len(sessions) == 2
                assert [session.credited_hours for session in sessions] == [6, 6]
                if row.attendance_status == "이수":
                    assert tuple(session.session_date for session in sessions) == demo_operation_dates(row.training_year)
        multi_day = [row for row in records if row.training_type in {"동원훈련Ⅰ형", "동원훈련Ⅱ형"}]
        assert multi_day
        schedules_by_event = {}
        for row in multi_day:
            assert row.schedule is not None
            sessions = row.schedule.sessions
            expected_hours = next(int(item["hours"]) for item in seed._plan(row.person, row.education_year)
                                  if item["name"] == row.training_type)
            assert sum(session.credited_hours for session in sessions) == expected_hours
            assert len(sessions) == (3 if expected_hours == 28 else 4)
            assert [session.session_date.weekday() for session in sessions] == list(range(len(sessions)))
            assert row.scheduled_date == sessions[0].session_date
            assert all(session.session_date.year == row.training_year for session in sessions)
            key = (row.training_type, row.education_year, row.training_round,
                   tuple((session.session_date, session.credited_hours) for session in sessions))
            assert schedules_by_event.setdefault(key, row.schedule_id) == row.schedule_id
            if row.confirmed_at is not None:
                assert row.confirmed_at.date() == sessions[-1].session_date
            if row.person_id in {f"TEST-{i:04d}" for i in range(11, 16)}:
                assert row.scheduled_date > today or row.education_year < row.person.service_year
        for row in db.scalars(select(Postponement).where(Postponement.status == "approved")):
            if row.person_id in {f"TEST-{i:04d}" for i in range(61, 66)}:
                record = db.get(Education, row.education_record_id)
                assert row.start_date <= record.scheduled_date <= row.end_date
                assert row.start_date > today
        assert len(schedules_by_event) < len(multi_day)


def test_spring_seed_does_not_confirm_autumn_operation_training(database):
    engine, _, _ = database
    today = date(2026, 4, 10)
    with Session(engine) as db:
        with db.begin():
            person = Person(military_number="SPRING", name="가상 봄 훈련", unit="가상동대A")
            db.add(person)
            actor = db.scalar(select(User))
            operation = seed._record(
                db, person, 6, "작계훈련(전·후반기)", 12, date(2026, 3, 27),
                required_hours=12, actor=actor, schedules={}, as_of=today,
            )
        assert operation.schedule.sessions[-1].session_date > today
        assert operation.attendance_status == "훈련 예정"
        assert operation.training_hours == 0
        assert operation.confirmed_at is None


def test_reset_is_repeatable_preserves_structure_and_removes_old_history(database):
    engine, path, token = database
    backup = seed.backup_database(path)
    with sqlite3.connect(backup) as old:
        assert old.execute("SELECT military_number FROM person").fetchall() == [("OLD",)]
        assert old.execute("SELECT id FROM submissions").fetchall() == [("old",)]
    for _ in range(2):
        result = perform_reset(engine)
        assert result["reservists"] == 120
        assert result["accounts"] == 6
        with Session(engine) as db:
            assert db.get(Person, "OLD") is None
            assert resolve_session(db, token) is None
            assert list(db.scalars(select(Squad.name))) == [f"가상분대{i}" for i in range(5)]
            assert list(db.scalars(select(OrganizationNode.name))) == [f"가상분대{i}" for i in range(5)]
            assert set(db.scalars(select(User.username))) == {row[0] for row in seed.ACCOUNTS}
            assert not db.execute(text("SELECT * FROM submissions")).all()
            assert not db.execute(text("SELECT * FROM worklog_day")).all()
            assert not db.execute(text("PRAGMA foreign_key_check")).all()


def test_failure_rolls_back_deletions(database, monkeypatch):
    engine, _, token = database

    def fail(*args):
        raise RuntimeError("seed failed")

    monkeypatch.setattr(seed, "_seed_person", fail)
    with pytest.raises(RuntimeError, match="seed failed"):
        perform_reset(engine)
    with Session(engine) as db:
        assert db.get(Person, "OLD") is not None
        assert resolve_session(db, token).username == "old"
        assert db.execute(text("SELECT id FROM submissions")).scalar_one() == "old"


def test_specialty_update_preserves_accounts_and_every_linked_scenario(database):
    engine, _, _ = database
    perform_reset(engine)
    with Session(engine) as db:
        token, _ = issue_session(db, db.scalar(select(User).where(User.username == "demo-chief")))
        unrelated = TransferIntake(military_number="new-user",
                                   person_details={"branch": "unknown", "position": "custom", "specialty": "custom"},
                                   training_records=[], status="pending")
        db.add(unrelated)
        people = list(db.scalars(select(Person)))
        for person in people:
            person.position, person.specialty = "소총수", "행정"
            number = int(person.military_number.removeprefix("TEST-"))
            scenario, variant = divmod(number - 1, 5)
            if variant == 4 and (scenario <= 14 or scenario in {16, 20, 22, 23}):
                person.rank = "대위"
        db.commit()
        preserved = {
            table.name: db.execute(table.select()).all() for table in Base.metadata.sorted_tables
            if table.name not in {"person", "audit_log", "transfer_intake"}
        }
        person_before = {
            person.military_number: {column.name: getattr(person, column.name)
                                     for column in Person.__table__.columns
                                     if column.name not in {"position", "specialty", "rank"}}
            for person in people
        }
        rank_before = {person.military_number: person.rank for person in people}
        audit_before = db.execute(Base.metadata.tables["audit_log"].select()).all()
        intake_before = {
            intake.id: ({column.name: getattr(intake, column.name)
                         for column in TransferIntake.__table__.columns if column.name != "person_details"},
                        {key: value for key, value in intake.person_details.items()
                         if key not in {"position", "specialty"}})
            for intake in db.scalars(select(TransferIntake))
        }
        report = seed.update_test_specialties(db)
        db.commit()
        assert report["positions"] == 6
        assert report["specialties"] >= 40
        assert report["test_data_prefix"] == "TEST-"
        assert set(report["categories"]) == {"전투병과", "기술병과", "행정병과", "특수병과"}
        assert resolve_session(db, token).username == "demo-chief"
        assert unrelated.person_details == {"branch": "unknown", "position": "custom", "specialty": "custom"}
        for intake in db.scalars(select(TransferIntake)):
            assert ({column.name: getattr(intake, column.name) for column in TransferIntake.__table__.columns
                     if column.name != "person_details"},
                    {key: value for key, value in intake.person_details.items()
                     if key not in {"position", "specialty"}}) == intake_before[intake.id]
        audit_after = db.execute(Base.metadata.tables["audit_log"].select()).all()
        assert all(row in audit_after for row in audit_before)
        for table in Base.metadata.sorted_tables:
            if table.name in preserved:
                assert db.execute(table.select()).all() == preserved[table.name], table.name
        for person in people:
            assert {column.name: getattr(person, column.name) for column in Person.__table__.columns
                    if column.name not in {"position", "specialty", "rank"}} == person_before[person.military_number]
            assert person.specialty in SPECIALTY_CATALOG
            assert classify_person_specialty(person, person.position) in {"적소", "유사"}
            number = int(person.military_number.removeprefix("TEST-"))
            scenario, variant = divmod(number - 1, 5)
            expected_rank = "병장" if variant == 4 and (scenario <= 14 or scenario in {16, 20, 22, 23}) \
                else rank_before[person.military_number]
            assert person.rank == expected_rank
            item = SPECIALTY_CATALOG[person.specialty]
            assert item.branch is None or item.branch == person.branch
        person = db.get(Person, "TEST-0001")
        saved = save_profile(db, person, {
            "military_number": person.military_number, "name": person.name, "branch": person.branch,
            "unit": person.unit, "status": person.status, "mobilization_status": person.mobilization_status,
            "position": person.position, "specialty": person.specialty,
        })
        assert saved.military_number == "TEST-0001"
        assert saved.specialty == "1111"


def test_simplified_test_positions_auto_assign_with_branch_and_eligibility_rules(database):
    engine, _, _ = database
    perform_reset(engine)
    with Session(engine) as db:
        people = list(db.scalars(select(Person).order_by(Person.military_number)))
        assert len(people) == 120
        assert all(is_test_fixture_person(person) for person in people)
        assert {person.position for person in people} == set(TEST_POSITION_SPECIALTIES)
        assert set(TEST_POSITION_SPECIALTIES["소총수"][0]) == {
            "1111", "1112", "1113", "1121", "1122", "1123", "1127",
        }
        assert SPECIALTY_CATALOG["1112"].position == "기관총사수"
        assert sum(person.branch == "육군" and person.rank == "병장" and person.position == "소총수"
                   for person in people) >= 22
        assert sum(person.branch == "육군" and person.rank == "병장" and person.position == "보병"
                   for person in people) >= 11
        assert sum(person.branch == "해군" and person.rank == "병장" and person.position == "보병"
                   for person in people) >= 11

        blockers = assignment_blockers(db, people)
        assert any(person.service_year == 0 for person in people)
        assert any(person.status == "inactive" for person in people)
        assert any(person.mobilization_status == "학생예비군" for person in people)
        assert any("보류" in reason for reason in blockers.values())

        result = auto_assign_people(db)
        assigned = result["assigned"]
        assigned_ids = {item["military_number"] for item in assigned}
        assert not assigned_ids.intersection(blockers)
        army_rifle_assigned = [
            item for item in assigned
            if item["branch"] == "육군" and item["category"] == "병사" and item["position"] == "소총수"
        ]
        expected_rifle = {
            person.military_number for person in people
            if person.branch == "육군" and person.rank == "병장" and person.position == "소총수"
            and person.military_number not in blockers
        }
        assert expected_rifle
        assert {item['military_number'] for item in army_rifle_assigned} == expected_rifle
        for branch in ("육군", "해군"):
            expected = {person.military_number for person in people
                        if person.branch == branch and person.rank == "병장" and person.position == "보병"
                        and person.military_number not in blockers}
            assert expected and expected <= assigned_ids
        assert all(item["tier"] == "적소" for item in assigned)
        group_counts = Counter((item["branch"], item["category"], item["position"]) for item in assigned)
        full_groups = {
            ("육군", "병사", "소총수"),
            ("육군", "병사", "보병"),
            ("해군", "병사", "보병"),
        }
        assert all(count < 11 for group, count in group_counts.items() if group not in full_groups)

        groups_by_squad = {}
        counts_by_squad = {}
        for item in assigned:
            person = db.get(Person, item["military_number"])
            groups_by_squad.setdefault(item["squad_id"], set()).add(formation_group(person))
            counts_by_squad[item["squad_id"]] = counts_by_squad.get(item["squad_id"], 0) + 1
        assert all(len(groups) == 1 for groups in groups_by_squad.values())
        assert all(count <= 11 for count in counts_by_squad.values())


def test_specialty_update_requires_existing_fixture_and_does_not_reset(database):
    engine, _, token = database
    with Session(engine) as db:
        with pytest.raises(RuntimeError, match="must exist"):
            seed.update_test_specialties(db)
        assert db.get(Person, "OLD").name == "old"
        assert resolve_session(db, token).username == "old"


def make_client(engine):
    app = FastAPI()
    for router in (auth.router, dashboard.router, training_results.router, reservists.persons_router, reservists.router,
                   training.router, training.persons_training_router, postponements.router,
                   transfers.router, travel.router, unit_schedules.router, squads.router):
        app.include_router(router)

    def database():
        with Session(engine) as db:
            yield db
    app.dependency_overrides[get_db] = database
    return TestClient(app)


def get_json(client, url, **kwargs):
    response = client.get(url, **kwargs)
    assert response.status_code == 200, response.text
    return response.json()


def test_seeded_pages_agree_and_mutations_propagate(database):
    engine, _, _ = database
    perform_reset(engine)
    client = make_client(engine)
    roster = get_json(client, "/persons/roster")
    assert len(roster) == 120
    by_id = {row["military_number"]: row for row in roster}
    targets = get_json(client, "/reservists/prosecution-targets")
    assert {row["military_number"] for row in targets} == {
        row["military_number"] for row in roster if "고발대상자" in row["operational_statuses"]
    }
    assert len(targets) == 10
    with Session(engine) as db:
        for number in range(31, 41):
            absences = list(db.scalars(select(Education).where(
                Education.person_id == f"TEST-{number:04d}",
                Education.attendance_status == "무단불참",
            ).order_by(Education.scheduled_date)))
            assert len(absences) == (1 if number <= 35 else 3)
            assert all(row.confirmed_by for row in absences)
            if number >= 36:
                assert [row.training_round for row in absences] == [1, 2, 3]
    for start in (26, 46, 51, 56, 61, 71, 76):
        assert all(not {"보류", "연기", "고발대상자"} & set(by_id[f"TEST-{i:04d}"]["operational_statuses"])
                   for i in range(start, start + 5))
    for i in range(111, 121):
        summary = by_id[f"TEST-{i:04d}"]["training_hours_summary"]
        assert summary["unmet_required_hours"] == 0
        assert summary["carryover_hours"] > 0
    summary = get_json(client, "/dashboard/summary")
    assert sum(summary["by_branch"].values()) == 120
    assert summary["prosecution_people"] == len(targets)
    assert summary["held_or_delayed"] == sum(
        bool({"보류", "연기"} & set(row["operational_statuses"])) for row in roster
    )
    assert summary["training_completed"] == sum(
        row["training_hours_summary"]["required_hours"] > 0
        and row["training_hours_summary"]["unmet_required_hours"] == 0
        and row["training_hours_summary"]["training_status"] != "NEEDS_REVIEW" for row in roster
    )
    assert get_json(client, "/reservists/training-review-targets")
    assert get_json(client, "/persons/TEST-0016/training-progress")
    assert get_json(client, "/travel-records/overview")
    assert len(get_json(client, "/travel-records/roster")) == 5
    schedules = get_json(client, "/reservists/training-schedules")
    assert len(schedules) > 10
    for schedule in schedules:
        assert all(session["credited_hours"] <= 24 for session in schedule["sessions"])
        assert get_json(client, f"/reservists/training-schedules/{schedule['id']}/roster")
    assert get_json(client, "/reservists/training-results/worklists")
    assert len(get_json(client, "/transfers?status=all")) == 4
    for username, _, _, _, active in seed.ACCOUNTS:
        response = client.post("/auth/login", json={"username": username, "password": seed.TEST_PASSWORD})
        if not active:
            assert response.status_code == 401
            continue
        assert response.status_code == 200, response.text
        headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
        url = "/unit-schedules?unit_code=310101" if username == "demo-audit" else "/unit-schedules"
        if username == "demo-outside":
            assert client.get(url, headers=headers).status_code == 403
        else:
            schedules = get_json(client, url, headers=headers)
            assert len(schedules) == 1
            assert schedules[0]["unit_code"] == ("310102" if username == "demo-other" else "310101")
    pending = next(row for row in get_json(client, "/postponements")
                   if row["person_id"] == "TEST-0046")
    assert "보류" not in by_id["TEST-0046"]["operational_statuses"]
    response = client.patch(f"/postponements/{pending['id']}/approve")
    assert response.status_code == 200, response.text
    changed = {row["military_number"]: row for row in get_json(client, "/persons/roster")}
    assert "보류" in changed["TEST-0046"]["operational_statuses"]
    assert changed["TEST-0046"]["training_hours_summary"]["credited_hours"] > 0
    with Session(engine) as db:
        record = db.scalar(select(Education).where(Education.person_id == "TEST-0081",
                                                   Education.education_year == 1))
        record_id, version = record.id, record.version
    response = client.post("/reservists/training-results/bulk-confirm", json={
        "idempotency_key": "demo-training-result", "entries": [{
            "education_id": record_id, "expected_version": version, "attendance_status": "이수", "training_hours": 32,
        }],
    })
    assert response.status_code == 200, response.text
    changed = {row["military_number"]: row for row in get_json(client, "/persons/roster")}
    assert changed["TEST-0081"]["training_hours_summary"]["unmet_required_hours"] == 0
    trip = next(row for row in get_json(client, "/travel-records") if row["military_number"] == "TEST-0096")
    response = client.put(f"/travel-records/{trip['id']}", json={
        "military_number": "TEST-0096", "name": by_id["TEST-0096"]["name"],
        "country": trip["country"], "departure_date": trip["departure_date"],
        "actual_return_date": _today_korea().isoformat(),
    })
    assert response.status_code == 200, response.text
    changed = {row["military_number"]: row for row in get_json(client, "/persons/roster")}
    assert changed["TEST-0096"]["status"] == "active"
    assert "편성 가능" in changed["TEST-0096"]["operational_statuses"]
    assert changed["TEST-0096"]["mobilization_status"] == "동원미지정"
    pending_transfer = next(row for row in get_json(client, "/transfers") if row["status"] == "pending")
    response = client.patch(f"/transfers/{pending_transfer['id']}/confirm")
    assert response.status_code == 200, response.text
    assert len(get_json(client, "/persons/roster")) == 121


def test_badges_use_current_approved_period_and_canonical_prosecution(database):
    engine, _, _ = database
    today = _today_korea()
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.position, person.mobilization_status = "행정병", "동원지정"
        for state, offset in (("pending", 0), ("rejected", 0), ("approved", -30), ("approved", 30)):
            db.add(Postponement(person_id="OLD", type="hold", status=state, reason="test",
                                start_date=today + timedelta(days=offset),
                                end_date=today + timedelta(days=offset + 2)))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["편성 가능"]
        db.add(Postponement(person_id="OLD", type="delay", status="approved", reason="test",
                            start_date=today, end_date=today))
        db.add(Education(person_id="OLD", education_year=1, training_year=today.year,
                         scheduled_date=today, training_type="동원훈련Ⅰ형",
                         attendance_status="무단불참", training_hours=0, confirmed_by=None))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["연기"]


@pytest.mark.parametrize(("changes", "expected"), [
    ({"mobilization_status": "학생예비군"}, ["학생예비군"]),
    ({"mobilization_status": "동원미지정"}, ["동원미지정", "편성 가능"]),
    ({"mobilization_status": "동원지정"}, ["편성 가능"]),
    ({"service_year": 0}, ["0년차", "동원미지정"]),
    ({"service_year": None}, ["연차 미등록", "동원미지정"]),
    ({"status": "inactive"}, ["비활성", "동원미지정"]),
])
def test_operational_status_describes_real_conditions(database, changes, expected):
    engine, _, _ = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        for key, value in changes.items():
            setattr(person, key, value)
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == expected


def test_student_badge_uses_current_annual_status_and_flags_invalid_membership(database):
    engine, _, _ = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        db.add(AnnualStatus(person_id="OLD", service_year=2, mobilization_status="학생예비군"))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["동원미지정", "편성 가능"]
        db.add(AnnualStatus(person_id="OLD", service_year=1, mobilization_status="학생예비군"))
        person.squad_id = db.scalar(select(Squad.id))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["학생예비군", "동원 상태 확인 필요", "편성 확인 필요"]


def test_profile_and_squad_status_refresh_after_registration_change(database):
    engine, _, _ = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = "동원지정"
        person.specialty = "1111"
        db.flush()
        confirm_assignment_selections(db, [("OLD", db.scalar(select(Squad.id)))])
    client = make_client(engine)
    profile = get_json(client, "/persons/OLD")
    assert profile["operational_statuses"] == ["편성 완료"]
    members = [person for squad in get_json(client, "/squads") for person in squad["roster"]]
    assert members[0]["operational_statuses"] == ["편성 완료"]
    payload = {key: profile[key] or "" for key in (
        "military_number", "name", "unit", "branch", "mobilization_status", "position", "specialty",
    )}
    response = client.patch("/persons/OLD/profile", json={**payload, "status": "inactive"})
    assert response.status_code == 200, response.text
    assert response.json()["operational_statuses"] == ["비활성"]
    assert response.json()["squad_id"] is None
    assert get_json(client, "/persons/OLD")["operational_statuses"] == ["비활성"]
    assert get_json(client, "/persons/roster")[0]["operational_statuses"] == ["비활성"]
    assert not any(squad["roster"] for squad in get_json(client, "/squads"))


@pytest.mark.parametrize(("stored", "annual", "blocker"), [
    ("동원지정", "학생예비군", "학생예비군"),
    ("학생예비군", "동원지정", "학생예비군"),
    ("동원지정", "동원미지정", "동원 상태 확인 필요"),
    ("동원미지정", "동원지정", "동원 상태 확인 필요"),
    ("일부보류", "동원지정", "보류"),
    ("동원지정", "일부보류", "보류"),
])
def test_conflicting_designations_and_real_exclusions_block_assignment(database, stored, annual, blocker):
    from user.app.services.person_status import assignment_blockers

    engine, _, _ = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = stored
        db.add(AnnualStatus(person_id="OLD", service_year=1, mobilization_status=annual))
        db.flush()
        db.commit()
        labels = operational_statuses(db, [person])["OLD"]
        assert "동원 상태 확인 필요" in labels
        blocked = assignment_blockers(db, [person])
        assert ("편성 가능" in labels) == (blocker is None)
        if blocker:
            assert blocker in blocked["OLD"]
            if blocker == "동원 상태 확인 필요":
                assert "동원 상태 확인 필요" in labels
                with pytest.raises(ValueError, match="not eligible for assignment"):
                    confirm_assignment_selections(db, [("OLD", db.scalar(select(Squad.id)))])
        else:
            assert "OLD" not in blocked
            confirm_assignment_selections(db, [("OLD", db.scalar(select(Squad.id)))])
            assert "편성 완료" in operational_statuses(db, [person])["OLD"]
            assert "편성 확인 필요" not in operational_statuses(db, [person])["OLD"]
            assert "동원 상태 확인 필요" not in operational_statuses(db, [person])["OLD"]
        assert person.mobilization_status == (stored if blocker else "동원지정")


@pytest.mark.parametrize(("stored", "annual"), [
    (None, "동원지정"), ("", "동원지정"), ("동원지정", None),
    ("동원지정", ""), ("unknown", None), (None, None),
])
def test_missing_designation_sources_are_not_conflicts_or_formation_blockers(database, stored, annual):
    from user.app.services.person_status import assignment_blockers

    engine, _, _ = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = stored
        if annual is not None:
            db.add(AnnualStatus(person_id="OLD", service_year=1, mobilization_status=annual))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["편성 가능"]
        assert assignment_blockers(db, [person]) == {}


def test_equivalent_designation_aliases_do_not_create_conflict(database):
    engine, _, _ = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = "지정"
        db.add(AnnualStatus(person_id="OLD", service_year=1, mobilization_status="designated"))
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["편성 가능"]


def test_warning_endpoint_and_csv_use_review_only_labels_without_assigning(database):
    import csv
    import io
    from user.app.copilot import exports

    engine, _, _ = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = "동원지정"
        db.add(Education(person_id="OLD", education_year=1, training_year=_today_korea().year,
                         training_type="동원훈련Ⅰ형", attendance_status="무단불참",
                         training_hours=0, confirmed_by="unit-test"))
        db.commit()
    client = make_client(engine)
    warning = client.post("/squads/assignments/review-warning", json=["OLD"])
    assert warning.status_code == 200, warning.text
    assert warning.json() == {"flagged": True}
    assert client.post("/squads/assignments/review-warning", json=["missing"]).status_code == 404
    with Session(engine) as db:
        result = exports.export_list(db, exports.ExportArgs(everyone=True))
        _, content, _ = exports.lookup(result.download.url.rsplit("/", 1)[-1])
        row = next(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
        assert set(row["상태"].split(" · ")) == {"고발 검토 대상", "편성 대상"}
        assert db.get(Person, "OLD").squad_id is None


def test_partial_hold_has_a_visible_hold_reason(database):
    from user.app.services.person_status import assignment_blockers

    engine, _, _ = database
    with Session(engine) as db:
        person = db.get(Person, "OLD")
        person.mobilization_status = "일부보류"
        db.flush()
        assert operational_statuses(db, [person])["OLD"] == ["보류"]
        assert "보류" in assignment_blockers(db, [person])["OLD"]
