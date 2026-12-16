"""Annual detail edits reuse canonical result rules without preview writes."""

import json

import pytest
from sqlalchemy import select

from backend.tests.support.database import make_session
from backend.tests.support.training_api import authenticated_client, make_result_record
from user.app.database import Base
from user.app.main import app
from user.app.models import Person
from user.app.models.audit_log import AuditLog
from user.app.models.education import Education
from user.app.models.user import User
from user.app.services.auth import hash_password


def snapshot(db):
    return {
        table.name: sorted(
            (json.dumps(dict(row), default=str, sort_keys=True) for row in db.execute(select(table)).mappings())
        )
        for table in Base.metadata.sorted_tables
    }


@pytest.fixture
def correction():
    db = make_session()
    people = [
        Person(military_number=number, name=number, branch="육군", rank="병장",
               service_year=2, mobilization_status="동원미지정", status="active")
        for number in ("SYNTHETIC-EDIT", "SYNTHETIC-OTHER")
    ]
    db.add_all(people)
    db.flush()
    record = make_result_record(db, people[0].military_number)
    other = make_result_record(db, people[1].military_number)
    actor = User(username="annual-editor", password_hash=hash_password("long-enough-password"), role="scheduler")
    client, headers = authenticated_client(db, actor)
    payload = {
        "idempotency_key": "annual-correction-0001", "correction_reason": "원본 자료 대조",
        "entry": {
            "education_id": record.id, "expected_version": 1, "attendance_status": "참석",
            "training_hours": 8, "notes": "수정 메모",
        },
    }
    yield db, client, headers, payload, record.id, other.id
    app.dependency_overrides.clear()
    db.close()


def test_preview_is_read_only_and_confirm_matches_all_previewed_rows(correction):
    db, client, headers, payload, record_id, other_id = correction
    before = snapshot(db)
    db.rollback()
    path = "/reservists/training-results/people/SYNTHETIC-EDIT"
    response = client.post(path + "/preview", headers=headers, json=payload)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["changes"]
    repeated = client.post(path + "/preview", headers=headers, json=payload)
    assert repeated.json()["preview_token"] == preview["preview_token"]
    assert snapshot(db) == before
    db.rollback()
    payload["preview_token"] = preview["preview_token"]
    saved = client.post(path + "/confirm", headers=headers, json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()["preview"]["changes"] == preview["changes"]
    record, other = db.get(Education, record_id), db.get(Education, other_id)
    assert (record.training_hours, record.notes, record.version) == (8, "수정 메모", 2)
    assert (other.training_hours, other.version) == (0, 1)
    for table in Base.metadata.tables.values():
        if "person_id" in table.c:
            other_rows = [row for row in snapshot(db)[table.name] if "SYNTHETIC-OTHER" in row]
            assert other_rows == [row for row in before[table.name] if "SYNTHETIC-OTHER" in row]
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "training_result.bulk_confirm"))
    assert json.loads(audit.after_data)["source"] == "훈련현황"
    assert json.loads(audit.after_data)["correction_reason"] == "원본 자료 대조"
    assert json.loads(audit.before_data)["training_hours"] == 0
    db.rollback()
    retry = client.post(path + "/confirm", headers=headers, json=payload)
    assert retry.status_code == 200, retry.text
    assert retry.json()["replayed"] is True


@pytest.mark.parametrize("change", ["record", "person", "payload"])
def test_stale_preview_is_rejected_without_writing(correction, change):
    db, client, headers, payload, record_id, _ = correction
    path = "/reservists/training-results/people/SYNTHETIC-EDIT"
    preview = client.post(path + "/preview", headers=headers, json=payload)
    assert preview.status_code == 200, preview.text
    payload["preview_token"] = preview.json()["preview_token"]
    if change == "record":
        db.get(Education, record_id).version += 1
    elif change == "person":
        db.get(Person, "SYNTHETIC-EDIT").mobilization_status = "동원지정"
    else:
        payload["entry"]["notes"] = "미리보기 이후 변경"
    db.commit()
    before = snapshot(db)
    db.rollback()
    response = client.post(path + "/confirm", headers=headers, json=payload)
    assert response.status_code == 409, response.text
    assert snapshot(db) == before


def test_past_year_reason_and_person_scope_are_required(correction):
    db, client, headers, payload, _, other_id = correction
    path = "/reservists/training-results/people/SYNTHETIC-EDIT"
    payload["correction_reason"] = ""
    response = client.post(path + "/preview", headers=headers, json=payload)
    assert response.status_code == 422
    assert "정정 사유" in response.text
    payload["correction_reason"] = "자료 확인"
    payload["entry"]["education_id"] = other_id
    assert client.post(path + "/preview", headers=headers, json=payload).status_code == 404


def test_canonical_limits_locks_and_permission_checks_are_preserved(correction):
    db, client, headers, payload, record_id, _ = correction
    path = "/reservists/training-results/people/SYNTHETIC-EDIT"
    payload["entry"]["training_hours"] = 33
    assert client.post(path + "/preview", headers=headers, json=payload).status_code == 422
    payload["entry"]["training_hours"] = 8
    record = db.get(Education, record_id)
    record.schedule.status = "completed"
    db.commit()
    assert client.post(path + "/preview", headers=headers, json=payload).status_code == 422
    user = db.scalar(select(User).where(User.username == "annual-editor"))
    user.role = "viewer"
    db.commit()
    assert client.post(path + "/preview", headers=headers, json=payload).status_code == 403
    assert client.post(path + "/confirm", headers=headers, json=payload).status_code == 403


def test_same_input_matches_canonical_result_service(correction):
    from user.app.schemas.training_results import TrainingResultBatchConfirm
    from user.app.services.person_training_results import _memory_copy, _state, _changes
    from user.app.services.training_results import confirm_result_batch

    db, client, headers, payload, _, _ = correction
    path = "/reservists/training-results/people/SYNTHETIC-EDIT"
    preview = client.post(path + "/preview", headers=headers, json=payload)
    assert preview.status_code == 200
    actor = db.scalar(select(User).where(User.username == "annual-editor"))
    with _memory_copy(db) as copy:
        before = _state(copy, "SYNTHETIC-EDIT")
        confirm_result_batch(copy, TrainingResultBatchConfirm(
            idempotency_key="canonical-golden-0001", entries=[payload["entry"]],
        ), actor)
        assert _changes(before, _state(copy, "SYNTHETIC-EDIT")) == preview.json()["changes"]


def test_confirm_failure_rolls_back_original_rows(correction, monkeypatch):
    import user.app.services.training_results as service

    db, client, headers, payload, _, _ = correction
    path = "/reservists/training-results/people/SYNTHETIC-EDIT"
    preview = client.post(path + "/preview", headers=headers, json=payload)
    payload["preview_token"] = preview.json()["preview_token"]
    before = snapshot(db)
    db.rollback()
    original = service.recalculate_person
    calls = 0

    def fail_original(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("synthetic transaction failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "recalculate_person", fail_original)
    with pytest.raises(RuntimeError, match="synthetic transaction failure"):
        client.post(path + "/confirm", headers=headers, json=payload)
    assert snapshot(db) == before


def test_confirm_without_preview_cannot_write(correction):
    db, client, headers, payload, _, _ = correction
    before = snapshot(db)
    db.rollback()
    response = client.post("/reservists/training-results/people/SYNTHETIC-EDIT/confirm", headers=headers, json=payload)
    assert response.status_code == 409
    assert snapshot(db) == before


def test_memory_preview_supports_wal_and_immediate_write_lock(correction, tmp_path):
    import sqlite3
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session
    from user.app.schemas.training_results import PersonResultCorrection
    from user.app.services.person_training_results import preview_person_result, save_person_result

    db, _, _, payload, _, _ = correction
    path = tmp_path / "synthetic-wal.sqlite3"
    with sqlite3.connect(path) as target:
        db.connection().connection.driver_connection.backup(target)
    engine = create_engine(f"sqlite:///{path}")
    try:
        with Session(engine) as copy:
            copy.execute(text("PRAGMA journal_mode=WAL"))
            copy.commit()
            actor = copy.scalar(select(User).where(User.username == "annual-editor"))
            request = PersonResultCorrection.model_validate(payload)
            before = snapshot(copy)
            preview = preview_person_result(copy, "SYNTHETIC-EDIT", request, actor)
            assert snapshot(copy) == before
            copy.rollback()
            copy.execute(text("BEGIN IMMEDIATE"))
            request.preview_token = preview["preview_token"]
            result = save_person_result(copy, "SYNTHETIC-EDIT", request, actor)
            assert result["preview"]["changes"] == preview["changes"]
            copy.rollback()
            assert snapshot(copy) == before
    finally:
        engine.dispose()
