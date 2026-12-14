"""Sessions, bootstrap, account administration, and development access behavior."""

from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import hashlib
from threading import Barrier
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request
from user.app.database import Base, get_db
from user.app.models import Person
from user.app.models.user import User
from user.app.models.auth_session import AuthSession
from user.app.models.auth_login_failure import AuthLoginFailure
from user.app.models.audit_log import AuditLog
from user.app.models.postpoment import Postponement
from user.app.schemas.auth import BootstrapRequest
from user.app.services.auth import hash_password, issue_session, resolve_session, verify_password
from user.app.api.auth import bootstrap_first_approver
from user.app.main import app
from backend.tests.support.database import make_session


def test_password_hash_and_active_session() -> None:
    db = make_session()
    password_hash = hash_password("a-long-test-password")
    user = User(username="scheduler", password_hash=password_hash, role="scheduler")
    db.add(user)
    db.flush()

    token, expires_at = issue_session(db, user)
    db.commit()

    assert password_hash.startswith("$argon2id$")
    assert verify_password("a-long-test-password", password_hash)
    assert not verify_password("wrong-password", password_hash)
    assert resolve_session(db, token) == user
    assert expires_at > datetime.now(timezone.utc).replace(tzinfo=None)
    db.close()


def test_concurrent_bootstrap_creates_only_one_first_approver(tmp_path) -> None:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'bootstrap-race.db'}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(engine, expire_on_commit=False)
    start_together = Barrier(2)
    request_scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/bootstrap",
        "raw_path": b"/auth/bootstrap",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
    }

    def bootstrap(username: str) -> int:
        with session_factory() as db:
            request = Request(dict(request_scope))
            payload = BootstrapRequest(
                username=username, password="long-enough-bootstrap-password", unit_code="TEST-UNIT",
            )
            start_together.wait(timeout=5)
            try:
                bootstrap_first_approver(payload, request, db)
                return 201
            except HTTPException as error:
                return error.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(bootstrap, ("initial-approver-a", "initial-approver-b")))

    with session_factory() as db:
        assert sorted(statuses) == [201, 409]
        assert db.scalar(select(func.count(User.id))) == 1
        assert db.scalar(select(func.count(AuditLog.id)).where(
            AuditLog.action == "auth.bootstrap",
        )) == 1
    engine.dispose()


def test_bearer_authentication_is_optional_for_api_identity() -> None:
    db = make_session()
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app, client=("127.0.0.1", 55002))

    bootstrapped = client.post("/auth/bootstrap", json={
        "username": "first-approver", "password": "long-enough-password",
        "unit_code": "TEST-UNIT",
    })
    duplicate = client.post("/auth/bootstrap", json={
        "username": "second-approver", "password": "long-enough-password",
        "unit_code": "TEST-UNIT",
    })
    login = client.post("/auth/login", json={
        "username": "first-approver", "password": "long-enough-password",
    })
    assert bootstrapped.status_code == 201
    assert bootstrapped.json()["user"]["role"] == "approver"
    assert duplicate.status_code == 409
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    valid_token_response = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert valid_token_response.status_code == 200
    assert valid_token_response.json()["username"] == "first-approver"
    assert valid_token_response.json()["id"] is not None
    anonymous = client.get("/auth/me").json()
    assert anonymous["username"] == "unauthenticated"
    assert anonymous["last_login_at"] is None
    assert client.post("/auth/logout").status_code == 204

    session = db.get(AuthSession, hashlib.sha256(token.encode("ascii")).hexdigest())
    assert session is not None
    session.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
    db.commit()
    expired = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert expired.status_code == 200
    assert expired.json()["username"] == "unauthenticated"
    assert expired.json()["last_login_at"] is None
    app.dependency_overrides.clear()
    db.close()


def test_me_returns_latest_login_only_for_authenticated_account(monkeypatch) -> None:
    with make_session() as db:
        owner = User(username="owner", password_hash="unused", role="viewer")
        other = User(username="other", password_hash="unused", role="viewer")
        db.add_all([owner, other])
        db.flush()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        token, _ = issue_session(db, owner, now - timedelta(hours=2))
        latest = now - timedelta(hours=1)
        issue_session(db, owner, latest)
        issue_session(db, other, now)
        db.commit()
        monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)

        response = TestClient(app).get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        assert datetime.fromisoformat(response.json()["last_login_at"]) == latest.replace(tzinfo=timezone.utc)


def test_login_rate_limits_repeated_failures_per_client() -> None:
    db = make_session()
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app, client=("192.0.2.55", 55003))

    for _ in range(5):
        assert client.post("/auth/login", json={
            "username": "unknown-rate-limit-user", "password": "wrong-password",
        }).status_code == 401
    second_client = TestClient(app, client=("192.0.2.55", 55004))
    limited = second_client.post("/auth/login", json={
        "username": "unknown-rate-limit-user", "password": "wrong-password",
    })

    assert limited.status_code == 429
    assert limited.headers["retry-after"] == "900"
    assert db.scalar(select(func.count(AuthLoginFailure.id))) == 10
    app.dependency_overrides.clear()
    db.close()


def test_postponement_writes_work_without_authentication_and_are_marked_anonymous() -> None:
    db = make_session()
    person = Person(
        military_number="26-RESULT-020", name="보류 권한", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    postponement = Postponement(
        person_id=person.military_number, type="delay", reason="시험 응시", status="pending",
    )
    scheduler = User(
        username="scheduler-postponement", password_hash=hash_password("long-enough-password"),
        role="scheduler",
    )
    approver = User(
        username="approver-postponement", password_hash=hash_password("long-enough-password"),
        role="approver",
    )
    db.add_all([person, postponement, scheduler, approver])
    db.flush()
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    route = f"/postponements/{postponement.id}/approve"

    created = client.post("/postponements", json={
        "person_id": person.military_number, "type": "delay", "reason": "시험 응시",
        "category": "시험응시",
        "start_date": "2026-02-01", "end_date": "2026-02-02",
    })
    assert created.status_code == 201, created.text
    approved = client.patch(f"/postponements/{created.json()['id']}/approve")

    assert approved.status_code == 200, approved.text
    assert approved.json()["decided_by"] == "unauthenticated"
    audit = db.scalars(select(AuditLog).where(
        AuditLog.entity_key == person.military_number,
        AuditLog.action == "training.recalculate.deferral_approved",
    )).one()
    assert audit.user_id is None
    assert audit.actor_label == "unauthenticated"
    app.dependency_overrides.clear()
    db.close()


def test_local_bootstrap_needs_no_token_and_only_runs_once() -> None:
    db = make_session()
    app.dependency_overrides[get_db] = lambda: db
    remote_client = TestClient(app, client=("198.51.100.20", 55000))
    local_client = TestClient(app, client=("127.0.0.1", 55001))
    payload = {"username": "first-approver", "password": "a-long-test-password", "unit_code": "TEST-UNIT"}

    denied = remote_client.post("/auth/bootstrap", json=payload)
    created = local_client.post("/auth/bootstrap", json=payload)
    repeated = local_client.post("/auth/bootstrap", json={
        "username": "second-approver", "password": "another-long-test-password",
        "unit_code": "TEST-UNIT",
    })

    assert denied.status_code == 403
    assert created.status_code == 201, created.text
    assert created.json()["user"]["role"] == "approver"
    assert repeated.status_code == 409
    app.dependency_overrides.clear()
    db.close()


def test_bootstrap_is_disabled_when_any_account_already_exists() -> None:
    db = make_session()
    db.add(User(username="legacy-admin", password_hash=hash_password("legacy-password"), role="admin"))
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app, client=("127.0.0.1", 55004))

    response = client.post("/auth/bootstrap", json={
        "username": "first-approver", "password": "a-long-test-password",
        "unit_code": "TEST-UNIT",
    })

    assert response.status_code == 409
    assert db.scalar(select(func.count(User.id))) == 1
    app.dependency_overrides.clear()
    db.close()


def test_user_password_reset_is_callable_without_auth_and_revokes_sessions_with_audit() -> None:
    db = make_session()
    viewer = User(username="viewer-reset", password_hash=hash_password("long-enough-password"), role="viewer")
    scheduler = User(username="scheduler-reset", password_hash=hash_password("long-enough-password"), role="scheduler")
    approver = User(username="approver-reset", password_hash=hash_password("long-enough-password"), role="approver")
    target = User(username="target-reset", password_hash=hash_password("long-enough-password"), role="scheduler")
    db.add_all([viewer, scheduler, approver, target])
    db.flush()
    tokens = {}
    for user in (viewer, scheduler, approver, target):
        tokens[user.role if user is not target else "target"], _ = issue_session(db, user)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    path = f"/auth/users/{target.id}/password-reset"
    payload = {"password": "replacement-password-12"}

    reset = client.post(path, json=payload)

    assert reset.status_code == 200, reset.text
    assert resolve_session(db, tokens["target"]) is None
    audit = db.scalars(select(AuditLog).where(
        AuditLog.action == "auth.password_reset", AuditLog.record_id == target.id,
    )).one()
    assert audit.user_id is None
    assert audit.actor_label == "unauthenticated"
    assert verify_password(payload["password"], target.password_hash)
    app.dependency_overrides.clear()
    db.close()


def test_user_role_update_is_callable_without_auth_and_protects_last_approver() -> None:
    db = make_session()
    viewer = User(username="viewer-role", password_hash=hash_password("long-enough-password"), role="viewer")
    scheduler = User(username="scheduler-role", password_hash=hash_password("long-enough-password"), role="scheduler")
    approver = User(username="approver-role", password_hash=hash_password("long-enough-password"), role="approver")
    second_approver = User(username="approver-role-two", password_hash=hash_password("long-enough-password"), role="approver")
    target = User(username="target-role", password_hash=hash_password("long-enough-password"), role="scheduler")
    db.add_all([viewer, scheduler, approver, second_approver, target])
    db.flush()
    tokens = {}
    for user, key in ((viewer, "viewer"), (scheduler, "scheduler"), (approver, "approver")):
        tokens[key], _ = issue_session(db, user)
    tokens["target"], _ = issue_session(db, target)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    path = f"/auth/users/{target.id}"
    updated = client.patch(path, json={"role": "viewer"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["role"] == "viewer"
    assert resolve_session(db, tokens["target"]) is None
    assert client.patch(path, json={"role": None}).status_code == 422
    assert db.get(User, target.id).role == "viewer"
    audit = db.scalars(select(AuditLog).where(
        AuditLog.action == "auth.user.update", AuditLog.record_id == target.id,
    )).one()
    assert audit.user_id is None
    assert audit.actor_label == "unauthenticated"

    demote_second = client.patch(f"/auth/users/{second_approver.id}", json={"is_active": False})
    assert demote_second.status_code == 200, demote_second.text
    last_approver = client.patch(f"/auth/users/{approver.id}", json={"role": "scheduler"})
    assert last_approver.status_code == 409
    assert db.get(User, approver.id).role == "approver"
    app.dependency_overrides.clear()
    db.close()


def test_user_creation_is_callable_without_authentication() -> None:
    db = make_session()
    viewer = User(username="viewer-create-user", password_hash=hash_password("long-enough-password"), role="viewer")
    scheduler = User(username="scheduler-create-user", password_hash=hash_password("long-enough-password"), role="scheduler")
    approver = User(username="approver-create-user", password_hash=hash_password("long-enough-password"), role="approver")
    db.add_all([viewer, scheduler, approver])
    db.flush()
    tokens = {}
    for user, key in ((viewer, "viewer"), (scheduler, "scheduler"), (approver, "approver")):
        tokens[key], _ = issue_session(db, user)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    payload = {
        "username": "created-viewer", "password": "a-long-created-password",
        "unit_code": "TEST-UNIT", "position": "감사실",
    }

    created = client.post("/auth/users", json=payload)
    assert created.status_code == 201, created.text
    assert created.json()["is_active"] is True
    app.dependency_overrides.clear()
    db.close()
