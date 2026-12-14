"""확인할 일이 남은 채 로그아웃하면 감사 로그(audit_log)에 남는다."""
from __future__ import annotations

import json

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.api import auth
from user.app.copilot import briefing
from user.app.database import Base
from user.app.models.audit_log import AuditLog
from user.app.models.user import User
from user.app.services.audit import LOGOUT_PENDING_ACTION, recent_changes


def make_session() -> Session:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    from user.app import models  # noqa: F401
    Base.metadata.create_all(engine)
    return Session(engine)


def add_user(db: Session) -> User:
    user = User(username="audit1", password_hash="x", role="viewer", unit_code="A", position="감사실", service_number="1")
    db.add(user)
    db.commit()
    return user


def fake_briefing(items):
    return lambda db, owner=None: briefing.Briefing(items=items)


def test_pending_tasks_are_logged_on_logout(monkeypatch):
    db = make_session()
    user = add_user(db)
    monkeypatch.setattr(briefing, "build_briefing", fake_briefing([
        briefing.BriefingItem(text="미편성 인원 3명", prompt="a"),
        briefing.BriefingItem(text="오늘 수정된 인원 1명", prompt="b", task=False),
    ]))
    auth._log_pending_tasks(db, user.id, "auto")
    db.commit()
    row = db.scalars(select(AuditLog).where(AuditLog.action == LOGOUT_PENDING_ACTION)).one()
    body = json.loads(row.after_data)
    assert row.actor_label == "audit1" and row.user_id == user.id
    assert body == {"reason": "auto", "pending_count": 1, "items": [{"text": "미편성 인원 3명"}]}
    assert recent_changes(db) == []  # 편성 변경 이력에는 섞이지 않는다


def test_nothing_logged_without_pending_tasks(monkeypatch):
    db = make_session()
    user = add_user(db)
    monkeypatch.setattr(briefing, "build_briefing", fake_briefing([]))
    auth._log_pending_tasks(db, user.id, "manual")
    db.commit()
    assert db.scalars(select(AuditLog)).all() == []


def test_audit_list_returns_logged_rows(monkeypatch):
    db = make_session()
    user = add_user(db)
    monkeypatch.setattr(briefing, "build_briefing", fake_briefing([briefing.BriefingItem(text="미편성 인원 3명", prompt="a")]))
    auth._log_pending_tasks(db, user.id, "manual")
    db.commit()
    rows = auth.list_logout_audit(limit=10, _=user, db=db)
    assert len(rows) == 1
    row = rows[0]
    assert (row.username, row.unit_code, row.position) == ("audit1", "A", "감사실")
    assert row.reason_label == "직접 로그아웃" and row.pending_count == 1 and row.items == ["미편성 인원 3명"]
