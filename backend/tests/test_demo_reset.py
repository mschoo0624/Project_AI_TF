"""Reset safety and real page linkage using only isolated, fictional data."""

from datetime import timedelta
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session

import reset_test_data as seed
from user.app.api import auth, dashboard, postponements, reservists, training, training_results, transfers, travel, unit_schedules
from user.app.database import Base, get_db
from user.app.models.education import Education
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.models.user import User
from user.app.services.auth import issue_session, resolve_session
from user.app.services.person_status import operational_statuses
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


def make_client(engine):
    app = FastAPI()
    for router in (auth.router, dashboard.router, training_results.router, reservists.persons_router, reservists.router,
                   training.router, training.persons_training_router, postponements.router,
                   transfers.router, travel.router, unit_schedules.router):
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
    assert len(schedules) == 10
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
    pending_transfer = next(row for row in get_json(client, "/transfers") if row["status"] == "pending")
    response = client.patch(f"/transfers/{pending_transfer['id']}/confirm")
    assert response.status_code == 200, response.text
    assert len(get_json(client, "/persons/roster")) == 121


def test_badges_use_current_approved_period_and_canonical_prosecution(database):
    engine, _, _ = database
    today = _today_korea()
    with Session(engine) as db:
        person = db.get(Person, "OLD")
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
        assert operational_statuses(db, [person])["OLD"] == ["연기", "편성 가능"]
