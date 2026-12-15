"""Training-result entry, corrections, transactions, and worklists."""

from datetime import date, datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from user.app.database import Base, get_db
from user.app.models import Education, Person, TrainingSchedule, TrainingSession
from user.app.models.user import User
from user.app.models.audit_log import AuditLog
from user.app.models.postpoment import Postponement
from user.app.models.training_recalculation import TrainingRoundState
from user.app.models.training_schedule import TrainingResultBatch
from user.app.models.training_recalculation import TrainingRolloverRun
from user.app.schemas.training_results import TrainingResultBatchConfirm
from user.app.services.auth import hash_password, issue_session
from user.app.services.training import training_progress, training_round_satisfied
from user.app.services.training_results import result_state_hours_error, result_worklists
import user.app.services.training_results as training_results_service
from user.app.api.training_results import bulk_confirm_training_results
from user.app.services.training_recalculation import run_jan1_rollover
from user.app.main import app
from backend.tests.support.database import make_session
from backend.tests.support.training_api import authenticated_client, make_result_record


def test_bulk_result_updates_existing_row_and_is_safe_to_retry() -> None:
    db = make_session()
    user = User(username="scheduler-bulk", password_hash=hash_password("long-enough-password"), role="scheduler")
    person = Person(
        military_number="26-RESULT-002", name="예비군", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    record = make_result_record(db, person.military_number)
    record_id = record.id
    client, headers = authenticated_client(db, user)
    payload = {
        "idempotency_key": "result-batch-0001",
        "source_kind": "manual",
        "entries": [{
            "education_id": record_id,
            "expected_version": 1,
            "attendance_status": "참석",
            "training_hours": 32,
            "notes": "현장 확인",
        }],
    }

    response = client.post("/reservists/training-results/bulk-confirm", json=payload, headers=headers)
    retry = client.post("/reservists/training-results/bulk-confirm", json=payload, headers=headers)
    history = client.get(
        f"/reservists/training-results/people/{person.military_number}", headers=headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["updated"][0]["education_id"] == record_id
    assert retry.status_code == 200, retry.text
    assert retry.json()["replayed"] is True
    assert history.status_code == 200, history.text
    assert history.json()["records"][0]["education_id"] == record_id
    assert history.json()["records"][0]["audit"][0]["action"] == "training_result.bulk_confirm"
    db.refresh(record)
    assert record.attendance_status == "참석"
    assert record.version == 2
    assert db.scalar(select(func.count(Education.id)).where(Education.schedule_id == record.schedule_id)) == 1
    app.dependency_overrides.clear()
    db.close()


def test_demo_early_result_save_is_consumed_after_one_successful_batch() -> None:
    db = make_session()
    approver = User(username="demo-approver", password_hash=hash_password("long-enough-password"), role="approver")
    person = Person(
        military_number="26-TEST-EARLY-001", name="데모 예비군", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    future_day = date.today() + timedelta(days=2)
    schedule = TrainingSchedule(
        title="DEMO-TEST 조기 결과 저장",
        training_type="동원훈련Ⅱ형",
        training_round=1,
        service_year=1,
        sessions=[TrainingSession(day_number=1, session_date=future_day, credited_hours=32)],
    )
    db.add_all([person, schedule])
    db.flush()
    record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=future_day.year,
        scheduled_date=future_day,
        schedule_id=schedule.id,
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
        version=1,
    )
    db.add(record)
    db.flush()
    schedule_id = schedule.id
    record_id = record.id
    client, headers = authenticated_client(db, approver)

    enabled = client.post(
        f"/reservists/training-schedules/{schedule_id}/enable-demo-early-save",
        headers=headers,
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["demo_early_save_enabled"] is True

    payload = {
        "idempotency_key": "demo-early-save-0001",
        "source_kind": "manual",
        "entries": [{
            "education_id": record_id,
            "expected_version": 1,
            "attendance_status": "이수",
            "training_hours": 32,
        }],
    }
    saved = client.post("/reservists/training-results/bulk-confirm", json=payload, headers=headers)
    assert saved.status_code == 200, saved.text
    db.refresh(schedule)
    db.refresh(record)
    assert schedule.demo_early_save_enabled is False
    assert schedule.demo_early_save_used is True
    assert record.attendance_status == "이수"

    second_payload = {
        "idempotency_key": "demo-early-save-0002",
        "source_kind": "manual",
        "entries": [{
            "education_id": record_id,
            "expected_version": 2,
            "attendance_status": "참석",
            "training_hours": 32,
        }],
    }
    second_save = client.post(
        "/reservists/training-results/bulk-confirm", json=second_payload, headers=headers,
    )
    assert second_save.status_code == 422
    assert "훈련 종료일 이후에만 결과를 저장할 수 있습니다." in str(second_save.json())
    app.dependency_overrides.clear()
    db.close()


def test_result_batch_recalculation_failure_rolls_back_every_write(monkeypatch: pytest.MonkeyPatch) -> None:
    db = make_session()
    person = Person(
        military_number="26-RESULT-ROLLBACK", name="재계산 롤백", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    record = make_result_record(db, person.military_number)
    record_id = record.id
    scheduler = User(username="scheduler-rollback", password_hash=hash_password("long-enough-password"), role="scheduler")
    db.add(scheduler)
    db.flush()
    token, _ = issue_session(db, scheduler)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db

    def fail_recalculation(*args, **kwargs):
        raise RuntimeError("forced recalculation failure")

    monkeypatch.setattr(training_results_service, "recalculate_person", fail_recalculation)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post("/reservists/training-results/bulk-confirm", headers={"Authorization": f"Bearer {token}"}, json={
        "idempotency_key": "result-batch-rollback",
        "entries": [{
            "education_id": record_id,
            "expected_version": 1,
            "attendance_status": "참석",
            "training_hours": 32,
            "notes": "재계산 오류 시험",
        }],
    })

    db.expire_all()
    persisted = db.get(Education, record_id)
    assert response.status_code == 500
    assert persisted is not None
    assert persisted.attendance_status == "scheduled"
    assert persisted.version == 1
    assert db.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.action == "training_result.bulk_confirm",
        AuditLog.record_id == record_id,
    )) == 0
    assert db.get(TrainingResultBatch, "result-batch-rollback") is None
    app.dependency_overrides.clear()
    db.close()


def test_simultaneous_result_batches_serialize_and_reject_the_stale_writer(tmp_path) -> None:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'simultaneous-results.db'}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(engine, expire_on_commit=False)
    with session_factory() as db:
        person = Person(
            military_number="26-RESULT-RACE", name="동시 저장", branch="육군", rank="병장",
            service_year=1, mobilization_status="동원미지정", status="active",
        )
        db.add(person)
        db.flush()
        record = make_result_record(db, person.military_number)
        record_id = record.id
        db.commit()

    start_together = Barrier(2)
    actor = User(username="race-approver", password_hash="", role="approver")

    def submit(key: str) -> int:
        with session_factory() as db:
            payload = TrainingResultBatchConfirm.model_validate({
                "idempotency_key": key,
                "entries": [{
                    "education_id": record_id,
                    "expected_version": 1,
                    "attendance_status": "참석",
                    "training_hours": 32,
                }],
            })
            start_together.wait(timeout=5)
            try:
                bulk_confirm_training_results(payload, db, actor)
                return 200
            except HTTPException as error:
                return error.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(submit, ("result-race-first", "result-race-second")))

    with session_factory() as db:
        persisted = db.get(Education, record_id)
        assert sorted(statuses) == [200, 409]
        assert persisted is not None
        assert persisted.version == 2
        assert db.scalar(select(func.count(AuditLog.id)).where(
            AuditLog.action == "training_result.bulk_confirm",
            AuditLog.record_id == record_id,
        )) == 1
        assert db.scalar(select(func.count(TrainingResultBatch.idempotency_key))
                         .where(TrainingResultBatch.idempotency_key.in_(
                             ("result-race-first", "result-race-second")
                         ))) == 1
    engine.dispose()


def test_rollover_waits_for_result_save_transaction(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'rollover-result-race.db'}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(engine, expire_on_commit=False)
    with session_factory() as db:
        person = Person(
            military_number="26-RESULT-ROLLOVER-RACE", name="저장 중 연도 변경",
            branch="육군", rank="병장", service_year=1,
            mobilization_status="동원미지정", status="active",
        )
        db.add(person)
        db.flush()
        record = make_result_record(db, person.military_number)
        record_id = record.id
        db.commit()

    recalculation_started = Event()
    allow_save_to_finish = Event()
    rollover_started = Event()
    original_recalculate = training_results_service.recalculate_person

    def pause_recalculation(*args, **kwargs):
        recalculation_started.set()
        if not allow_save_to_finish.wait(timeout=8):
            raise TimeoutError("result-save test was not released")
        return original_recalculate(*args, **kwargs)

    monkeypatch.setattr(training_results_service, "recalculate_person", pause_recalculation)
    payload = TrainingResultBatchConfirm.model_validate({
        "idempotency_key": "rollover-result-race",
        "entries": [{
            "education_id": record_id,
            "expected_version": 1,
            "attendance_status": "참석",
            "training_hours": 32,
        }],
    })
    actor = User(username="rollover-race-approver", password_hash="", role="approver")

    def save_result() -> dict[str, object]:
        with session_factory() as db:
            return bulk_confirm_training_results(payload, db, actor)

    def rollover() -> int:
        rollover_started.set()
        with session_factory() as db:
            changed = run_jan1_rollover(db, date(2027, 1, 1))
            db.commit()
            return changed

    with ThreadPoolExecutor(max_workers=2) as executor:
        save_future = executor.submit(save_result)
        assert recalculation_started.wait(timeout=5)
        rollover_future = executor.submit(rollover)
        assert rollover_started.wait(timeout=5)
        allow_save_to_finish.set()
        saved = save_future.result(timeout=12)
        changed = rollover_future.result(timeout=12)

    with session_factory() as db:
        persisted = db.get(Education, record_id)
        person = db.get(Person, "26-RESULT-ROLLOVER-RACE")
        assert saved["updated"][0]["education_id"] == record_id
        assert changed == 1
        assert persisted is not None and persisted.attendance_status == "참석"
        assert person is not None and person.service_year == 2
        assert db.get(TrainingRolloverRun, 2027) is not None
    engine.dispose()


def test_absence_confirmation_and_reversal_require_reason_and_are_audited() -> None:
    db = make_session()
    person = Person(
        military_number="26-RESULT-ABSENCE", name="불참 확인", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원지정", status="active",
    )
    approver = User(
        username="approver-absence", password_hash=hash_password("long-enough-password"), role="approver",
    )
    db.add(person)
    db.flush()
    record = make_result_record(db, person.military_number)
    record.training_type = "동원훈련Ⅰ형"
    record.schedule.training_type = "동원훈련Ⅰ형"
    client, headers = authenticated_client(db, approver)

    confirmed = client.post("/reservists/training-results/bulk-confirm", headers=headers, json={
        "idempotency_key": "type-i-absence-0001",
        "entries": [{
            "education_id": record.id, "expected_version": 1,
            "attendance_status": "무단불참", "training_hours": 0,
        }],
    })

    assert confirmed.status_code == 200, confirmed.text
    db.refresh(record)
    assert record.confirmed_by == "approver-absence"
    assert record.confirmed_at is not None
    audit = db.scalars(select(AuditLog).where(
        AuditLog.action == "training_result.bulk_confirm", AuditLog.record_id == record.id,
    )).one()
    assert audit.user_id == approver.id
    assert audit.actor_label == "approver-absence"

    base = {
        "education_id": record.id, "expected_version": 2,
        "attendance_status": "참석", "training_hours": 28,
    }
    missing_reason = client.post("/reservists/training-results/bulk-confirm", headers=headers, json={
        "idempotency_key": "type-i-reversal-0001", "entries": [base],
    })
    assert missing_reason.status_code == 422

    reversed_result = client.post("/reservists/training-results/bulk-confirm", headers=headers, json={
        "idempotency_key": "type-i-reversal-0002",
        "entries": [{**base, "reversal_reason": "확인 자료 재검토로 정정"}],
    })
    assert reversed_result.status_code == 200, reversed_result.text
    db.refresh(record)
    assert record.confirmed_by is None
    assert record.confirmed_at is None
    reversal_audit = db.scalars(select(AuditLog).where(
        AuditLog.action == "training_result.bulk_confirm",
        AuditLog.record_id == record.id,
    ).order_by(AuditLog.id.desc())).first()
    assert reversal_audit.user_id == approver.id
    assert reversal_audit.actor_label == "approver-absence"
    assert '확인 자료 재검토로 정정' in reversal_audit.after_data
    app.dependency_overrides.clear()
    db.close()


def test_manual_absence_reversal_requires_reason_without_authentication() -> None:
    db = make_session()
    person = Person(
        military_number="26-RESULT-MANUAL-REVERSAL", name="정정 확인", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원지정", status="active",
    )
    scheduler = User(
        username="scheduler-manual-reversal", password_hash=hash_password("long-enough-password"), role="scheduler",
    )
    approver = User(
        username="approver-manual-reversal", password_hash=hash_password("long-enough-password"), role="approver",
    )
    db.add_all([person, scheduler, approver])
    db.flush()
    record = make_result_record(db, person.military_number)
    record.training_type = "동원훈련Ⅰ형"
    record.schedule.training_type = "동원훈련Ⅰ형"
    record.attendance_status = "무단불참"
    record.confirmed_by = approver.username
    record.confirmed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    path = f"/reservists/{person.military_number}/training-hours/{record.id}"
    payload = {"expected_version": 1, "attendance_status": "참석", "training_hours": 28}

    missing_reason = client.patch(path, json=payload)
    corrected = client.patch(path, json={**payload, "reversal_reason": "근거 재확인"})

    assert missing_reason.status_code == 422
    assert corrected.status_code == 200, corrected.text
    db.refresh(record)
    assert record.confirmed_by is None
    assert record.confirmed_at is None
    audit = db.scalars(select(AuditLog).where(
        AuditLog.action == "training_record.update", AuditLog.record_id == record.id,
    )).one()
    assert audit.user_id is None
    assert audit.actor_label == "unauthenticated"
    assert "근거 재확인" in audit.after_data
    app.dependency_overrides.clear()
    db.close()


def test_bulk_result_stale_version_rejects_entire_batch() -> None:
    db = make_session()
    user = User(username="scheduler-stale", password_hash=hash_password("long-enough-password"), role="scheduler")
    people = [Person(
        military_number=f"26-RESULT-00{index}", name=f"예비군{index}", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    ) for index in (3, 4)]
    db.add_all(people)
    db.flush()
    records = [make_result_record(db, person.military_number) for person in people]
    client, headers = authenticated_client(db, user)
    response = client.post("/reservists/training-results/bulk-confirm", headers=headers, json={
        "idempotency_key": "result-batch-stale",
        "entries": [
            {"education_id": records[0].id, "expected_version": 1,
             "attendance_status": "참석", "training_hours": 32},
            {"education_id": records[1].id, "expected_version": 99,
             "attendance_status": "참석", "training_hours": 32},
        ],
    })

    assert response.status_code == 409
    db.refresh(records[0])
    db.refresh(records[1])
    assert [record.attendance_status for record in records] == ["scheduled", "scheduled"]
    assert [record.version for record in records] == [1, 1]
    app.dependency_overrides.clear()
    db.close()


def test_partial_attendance_hours_are_saved_exactly_and_partial_completion_cannot_be_이수() -> None:
    db = make_session()
    scheduler = User(
        username="scheduler-partial-hours",
        password_hash=hash_password("long-enough-password"),
        role="scheduler",
    )
    person = Person(
        military_number="26-PARTIAL-HOURS",
        name="부분 참석",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    db.add(person)
    db.flush()
    record = make_result_record(db, person.military_number)
    client, headers = authenticated_client(db, scheduler)

    partial_as_complete = client.post("/reservists/training-results/bulk-confirm", headers=headers, json={
        "idempotency_key": "partial-cannot-be-complete",
        "entries": [{
            "education_id": record.id,
            "expected_version": record.version,
            "attendance_status": "이수",
            "training_hours": 5,
        }],
    })
    partial_attendance = client.post("/reservists/training-results/bulk-confirm", headers=headers, json={
        "idempotency_key": "partial-hours-exact",
        "entries": [{
            "education_id": record.id,
            "expected_version": record.version,
            "attendance_status": "참석",
            "training_hours": 5,
        }],
    })

    assert partial_as_complete.status_code == 422
    assert "최소 32시간" in partial_as_complete.text
    assert partial_attendance.status_code == 200, partial_attendance.text
    db.refresh(record)
    assert record.attendance_status == "참석"
    assert record.training_hours == 5
    assert not training_round_satisfied(record.attendance_status, record.training_hours, 32)
    app.dependency_overrides.clear()
    db.close()


def test_type_i_absence_confirmation_requires_a_logged_in_scheduler() -> None:
    db = make_session()
    scheduler = User(username="scheduler-absence", password_hash=hash_password("long-enough-password"), role="scheduler")
    approver = User(username="approver-absence", password_hash=hash_password("long-enough-password"), role="approver")
    person = Person(
        military_number="26-RESULT-005", name="예비군", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원지정", status="active",
    )
    db.add(person)
    db.flush()
    record = make_result_record(db, person.military_number, training_type="동원훈련Ⅰ형", credited_hours=28)
    record_id = record.id
    client, headers = authenticated_client(db, approver, scheduler)
    payload = {
        "idempotency_key": "result-type-i-absence",
        "entries": [{"education_id": record_id, "expected_version": 1,
                     "attendance_status": "무단불참", "training_hours": 0}],
    }

    anonymous = client.post("/reservists/training-results/bulk-confirm", json=payload)
    assert anonymous.status_code == 401
    db.refresh(record)
    assert record.attendance_status == "scheduled"

    allowed = client.post("/reservists/training-results/bulk-confirm", json=payload, headers=headers)

    assert allowed.status_code == 200, allowed.text
    db.refresh(record)
    assert record.attendance_status == "무단불참"
    assert record.confirmed_by == "approver-absence"
    app.dependency_overrides.clear()
    db.close()


def test_result_worklist_uses_seven_days_after_last_session() -> None:
    db = make_session()
    person = Person(
        military_number="26-RESULT-006", name="예비군", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    last_day = date(2026, 1, 1)
    schedule = TrainingSchedule(
        title="결과 미입력", training_type="동원훈련Ⅱ형", training_round=1, service_year=1,
        sessions=[TrainingSession(day_number=1, session_date=last_day, credited_hours=32)],
    )
    db.add(schedule)
    db.flush()
    db.add(Education(
        person_id=person.military_number, education_year=1, training_year=2026,
        scheduled_date=last_day, schedule_id=schedule.id, training_type=schedule.training_type,
        training_round=1, attendance_status="scheduled", training_hours=0,
    ))
    db.flush()

    on_due_day = result_worklists(db, last_day + timedelta(days=7))
    after_due_day = result_worklists(db, last_day + timedelta(days=8))

    assert on_due_day["missing_results"] == []
    assert len(after_due_day["missing_results"]) == 1
    assert after_due_day["missing_results"][0]["result_status"] == "결과 미입력"
    assert after_due_day["missing_results"][0]["attendance_status"] == "scheduled"
    db.close()


def test_unconfirmed_absence_does_not_affect_progress_or_prosecution() -> None:
    db = make_session()
    person = Person(
        military_number="26-RESULT-007", name="미확인", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원지정", status="active",
    )
    db.add(person)
    db.add(Education(
        person_id=person.military_number, education_year=1, training_year=2026,
        scheduled_date=date.today() - timedelta(days=1), training_type="동원훈련Ⅰ형",
        training_round=1, attendance_status="무단불참", training_hours=0,
        confirmed_by=None,
    ))
    db.commit()

    progress = training_progress(db, person, 1)

    assert progress["absence_recorded"] is False
    assert progress["round_escalated"] is False
    assert progress["prosecution_status"] is None
    assert progress["current_zero_training_hours"] is False
    db.close()


@pytest.mark.parametrize(
    ("state", "hours", "valid"),
    [
        ("이수", 8, True),
        ("참석", 8, True),
        ("무단불참", 0, True),
        ("연기", 0, True),
        ("보류", 0, True),
        ("조기퇴소", 8, True),
        ("이수", 0, False),
        ("참석", 0, False),
        ("무단불참", 1, False),
        ("연기", 1, False),
        ("보류", 1, False),
        ("조기퇴소", 0, False),
        ("결과 미입력", 0, False),
    ],
)
def test_state_hour_validation(state: str, hours: int, valid: bool) -> None:
    assert (result_state_hours_error(state, hours) is None) is valid


def test_future_session_result_is_rejected() -> None:
    db = make_session()
    user = User(username="scheduler-future", password_hash=hash_password("long-enough-password"), role="scheduler")
    person = Person(
        military_number="26-RESULT-009", name="미래 훈련", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    record = make_result_record(db, person.military_number)
    future = date.today() + timedelta(days=1)
    db.get(TrainingSchedule, record.schedule_id).sessions[0].session_date = future
    record.scheduled_date = future
    record.training_year = future.year
    client, headers = authenticated_client(db, user)

    response = client.post("/reservists/training-results/bulk-confirm", headers=headers, json={
        "idempotency_key": "future-result-0001",
        "entries": [{"education_id": record.id, "expected_version": 1,
                     "attendance_status": "참석", "training_hours": 8}],
    })

    assert response.status_code == 422
    db.refresh(record)
    assert record.attendance_status == "scheduled"
    assert record.version == 1
    app.dependency_overrides.clear()
    db.close()


def test_approved_late_deferral_reverses_absence_and_reassigns_same_round() -> None:
    db = make_session()
    scheduler = User(username="scheduler-delay", password_hash=hash_password("long-enough-password"), role="scheduler")
    person = Person(
        military_number="26-RESULT-010", name="연기 대상", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    record = make_result_record(db, person.military_number)
    record.attendance_status = "무단불참"
    record.confirmed_by = "기존 확인자"
    db.add(Postponement(
        person_id=person.military_number,
        type="delay",
        reason="승인된 늦은 연기",
        status="approved",
        education_record_id=record.id,
        training_year=date.today().year,
    ))
    round_two_schedule = TrainingSchedule(
        title="연기 후 1차 재부과", training_type="동원훈련Ⅱ형", training_round=1, service_year=1,
        sessions=[TrainingSession(day_number=1, session_date=date.today() + timedelta(days=10), credited_hours=32)],
    )
    db.add(round_two_schedule)
    db.flush()
    round_two_schedule_id = round_two_schedule.id
    record_id = record.id
    client, approver_headers = authenticated_client(db, User(
        username="approver-delay", password_hash=hash_password("long-enough-password"), role="approver",
    ))

    updated = client.post("/reservists/training-results/bulk-confirm", headers=approver_headers, json={
        "idempotency_key": "late-deferral-0001",
        "entries": [{"education_id": record_id, "expected_version": 1,
                     "attendance_status": "연기", "training_hours": 0,
                     "reversal_reason": "승인된 연기에 따른 무단불참 정정"}],
    })

    assert updated.status_code == 200, updated.text
    db.refresh(record)
    assert record.attendance_status == "연기"
    assert record.confirmed_by is None
    assert db.scalar(select(TrainingRoundState.current_round).where(
        TrainingRoundState.person_id == person.military_number,
        TrainingRoundState.training_type == "동원훈련Ⅱ형",
    )) == 1
    assert db.scalar(select(func.count(Education.id)).where(
        Education.person_id == person.military_number,
        Education.training_round == 2,
    )) == 0
    assigned = client.post(
        f"/reservists/training-schedules/{round_two_schedule_id}/roster",
        headers=approver_headers,
        json={"person_ids": [person.military_number]},
    )
    assert assigned.status_code == 201, assigned.text
    assert len(assigned.json()["assigned"]) == 1
    db.refresh(record)
    assert record.attendance_status == "연기"
    app.dependency_overrides.clear()
    db.close()


def test_legacy_training_write_routes_work_without_authentication() -> None:
    db = make_session()
    person = Person(
        military_number="26-RESULT-011", name="권한 확인", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    viewer = User(username="viewer-legacy", password_hash=hash_password("long-enough-password"), role="viewer")
    db.add(person)
    client, headers = authenticated_client(db, viewer)
    root = f"/reservists/{person.military_number}/training-hours"
    payload = {
        "service_year": 1, "training_year": date.today().year,
        "scheduled_date": (date.today() - timedelta(days=1)).isoformat(),
        "training_type": "기본훈련", "training_round": 1,
        "attendance_status": "참석", "training_hours": 8,
    }

    created = client.post(root, json=payload)
    assert created.status_code == 201, created.text
    record_id = created.json()["id"]
    updated = client.patch(f"{root}/{record_id}", json={
        "expected_version": created.json()["version"], "notes": "익명 수정",
    })
    assert updated.status_code == 200, updated.text
    deleted = client.delete(f"{root}/{record_id}")
    assert deleted.status_code == 204
    app.dependency_overrides.clear()
    db.close()


def test_logged_in_approver_can_override_annual_hour_allowance_with_reason() -> None:
    db = make_session()
    scheduler = User(username="scheduler-override", password_hash=hash_password("long-enough-password"), role="scheduler")
    approver = User(username="approver-override", password_hash=hash_password("long-enough-password"), role="approver")
    person = Person(
        military_number="26-RESULT-012", name="초과 확인", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    record = make_result_record(db, person.military_number)
    db.add(Education(
        person_id=person.military_number, education_year=1,
        training_year=date.today().year - 1, scheduled_date=date.today() - timedelta(days=30),
        training_type="기본훈련", training_round=1, attendance_status="이수", training_hours=8,
    ))
    client, headers = authenticated_client(db, approver, scheduler)
    payload = {
        "entries": [{
            "education_id": record.id, "expected_version": 1,
            "attendance_status": "참석", "training_hours": 32,
            "override_allowance": True, "override_reason": "예외 승인 시험",
        }],
    }

    allowed = client.post("/reservists/training-results/bulk-confirm", headers=headers,
                          json={**payload, "idempotency_key": "anonymous-override-0001"})

    assert allowed.status_code == 200, allowed.text
    app.dependency_overrides.clear()
    db.close()
