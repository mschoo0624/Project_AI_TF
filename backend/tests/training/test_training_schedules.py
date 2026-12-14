"""Training schedule creation, changes, cancellation, and completion."""

from datetime import date, timedelta
from fastapi import HTTPException
import pytest
from sqlalchemy import func, select
from user.app.models import Education, Person, TrainingSchedule, TrainingSession
from user.app.models.user import User
from user.app.models.audit_log import AuditLog
from user.app.models.training_schedule import TrainingNotification
from user.app.schemas.training_results import TrainingScheduleUpdate
from user.app.services.auth import hash_password
from user.app.services.training_results import result_worklists
import user.app.services.training_results as training_results_service
from user.app.main import app
from backend.tests.support.database import make_session
from backend.tests.support.training_api import authenticated_client


def test_general_schedules_allow_rounds_two_and_three() -> None:
    db = make_session()
    scheduler = User(username="scheduler-round-type", password_hash="test", role="scheduler")
    client, headers = authenticated_client(db, scheduler)
    session_date = date.today() + timedelta(days=2)

    type_ii = client.post("/reservists/training-schedules", headers=headers, json={
        "title": "2형 3차 일정",
        "training_type": "동원훈련Ⅱ형",
        "training_round": 3,
        "service_year": 3,
        "sessions": [{"day_number": 1, "session_date": session_date.isoformat(), "credited_hours": 8}],
    })
    assert type_ii.status_code == 201, type_ii.text

    type_i = client.post("/reservists/training-schedules", headers=headers, json={
        "title": "1형 잘못된 2차 일정", "training_type": "동원훈련Ⅰ형",
        "training_round": 2, "service_year": 3,
        "sessions": [{"day_number": 1, "session_date": session_date.isoformat(), "credited_hours": 8}],
    })
    assert type_i.status_code == 422

    general_create = client.post("/reservists/training-schedules", headers=headers, json={
        "title": "기본훈련 2차 일정",
        "training_type": "기본훈련",
        "training_round": 2,
        "service_year": 3,
        "sessions": [{"day_number": 1, "session_date": session_date.isoformat(), "credited_hours": 8}],
    })
    general_update = client.put(
        f"/reservists/training-schedules/{type_ii.json()['id']}",
        headers=headers,
        json={
            "expected_version": type_ii.json()["version"],
            "title": "기본훈련 2차 일정",
            "training_type": "기본훈련",
            "training_round": 2,
            "service_year": 3,
            "sessions": [{"day_number": 1, "session_date": session_date.isoformat(), "credited_hours": 8}],
        },
    )

    assert general_create.status_code == 201, general_create.text
    assert general_update.status_code == 200, general_update.text
    persisted = db.get(TrainingSchedule, type_ii.json()["id"])
    assert persisted is not None
    assert persisted.training_type == "기본훈련"
    assert persisted.training_round == 2
    assert persisted.version == 2
    app.dependency_overrides.clear()
    db.close()


def test_schedule_can_be_fully_edited_then_deleted_when_unassigned() -> None:
    db = make_session()
    actor = User(username="schedule-editor", password_hash="test", role="scheduler")
    schedule = TrainingSchedule(
        title="기존 일정",
        training_type="기본훈련",
        training_round=1,
        service_year=2,
        sessions=[TrainingSession(day_number=1, session_date=date.today() + timedelta(days=4), credited_hours=8)],
    )
    db.add_all([actor, schedule])
    db.flush()
    next_date = date.today() + timedelta(days=6)
    payload = TrainingScheduleUpdate(
        expected_version=1,
        title="수정 일정",
        training_type="동원훈련Ⅱ형",
        training_round=2,
        service_year=3,
        sessions=[{"day_number": 1, "session_date": next_date, "credited_hours": 8}],
    )

    updated = training_results_service.update_schedule(db, schedule.id, payload, actor)
    schedule_id = schedule.id
    assert updated.title == "수정 일정"
    assert updated.training_type == "동원훈련Ⅱ형"
    assert updated.training_round == 2
    assert updated.service_year == 3
    assert updated.version == 2

    training_results_service.delete_schedule(db, schedule_id, 2, actor)
    assert db.get(TrainingSchedule, schedule_id) is None
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "training_schedule.delete")) is not None
    db.close()


def test_schedule_with_roster_cannot_be_deleted_or_change_training_identity() -> None:
    db = make_session()
    actor = User(username="schedule-editor", password_hash="test", role="scheduler")
    person = Person(
        military_number="26-SCHEDULE-001",
        name="일정 대상",
        branch="육군",
        rank="병장",
        service_year=2,
        status="active",
    )
    session_date = date.today() + timedelta(days=4)
    schedule = TrainingSchedule(
        title="부과된 일정",
        training_type="기본훈련",
        training_round=1,
        service_year=2,
        sessions=[TrainingSession(day_number=1, session_date=session_date, credited_hours=8)],
    )
    db.add_all([actor, person, schedule])
    db.flush()
    db.add(Education(
        person_id=person.military_number,
        education_year=2,
        training_year=session_date.year,
        scheduled_date=session_date,
        schedule_id=schedule.id,
        training_type=schedule.training_type,
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
    ))
    db.commit()
    schedule_id = schedule.id
    payload = TrainingScheduleUpdate(
        expected_version=1,
        title="부과된 일정",
        training_type="동원훈련Ⅱ형",
        training_round=1,
        service_year=2,
        sessions=[{"day_number": 1, "session_date": session_date, "credited_hours": 8}],
    )

    with pytest.raises(HTTPException) as edit_error:
        training_results_service.update_schedule(db, schedule_id, payload, actor)
    assert edit_error.value.status_code == 409
    db.rollback()
    with pytest.raises(HTTPException) as delete_error:
        training_results_service.delete_schedule(db, schedule_id, 1, actor)
    assert delete_error.value.status_code == 409
    db.rollback()
    assert db.get(TrainingSchedule, schedule_id) is not None
    db.close()


def test_schedule_move_updates_roster_and_cancel_removes_event_from_worklists() -> None:
    db = make_session()
    scheduler = User(username="scheduler-lifecycle", password_hash=hash_password("long-enough-password"), role="scheduler")
    person = Person(
        military_number="26-RESULT-013", name="일정 이동", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    client, headers = authenticated_client(db, scheduler)
    day = date.today() + timedelta(days=5)
    create_response = client.post("/reservists/training-schedules", headers=headers, json={
        "title": "변경 가능 일정", "training_type": "동원훈련Ⅱ형",
        "training_round": 1, "service_year": 1,
        "sessions": [
            {"day_number": 1, "session_date": day.isoformat(), "credited_hours": 16},
            {"day_number": 2, "session_date": (day + timedelta(days=1)).isoformat(), "credited_hours": 16},
        ],
    })
    assert create_response.status_code == 201, create_response.text
    created_schedule = create_response.json()
    schedule_id = created_schedule["id"]
    assigned = client.post(
        f"/reservists/training-schedules/{schedule_id}/roster",
        headers=headers, json={"person_ids": [person.military_number]},
    )
    assert assigned.status_code == 201, assigned.text
    education_id = assigned.json()["assigned"][0]["education_id"]
    new_day = day + timedelta(days=4)

    moved = client.post(f"/reservists/training-schedules/{schedule_id}/move", headers=headers, json={
        "expected_version": created_schedule["version"],
        "sessions": [
            {"day_number": 1, "session_date": new_day.isoformat(), "credited_hours": 12},
            {"day_number": 2, "session_date": (new_day + timedelta(days=1)).isoformat(), "credited_hours": 20},
        ],
    })
    assert moved.status_code == 200, moved.text
    record = db.get(Education, education_id)
    assert record is not None
    assert record.scheduled_date == new_day
    assert record.training_year == new_day.year

    cancelled = client.post(f"/reservists/training-schedules/{schedule_id}/cancel", headers=headers, json={
        "expected_version": moved.json()["version"],
    })
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert db.get(TrainingNotification, education_id).status == "cancelled"
    assert all(row["schedule_id"] != schedule_id for row in result_worklists(db, new_day + timedelta(days=10))["missing_results"])
    assert db.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.table_name == "training_schedule",
        AuditLog.record_id == schedule_id,
        AuditLog.action.in_(["training_schedule.move", "training_schedule.cancel"]),
    )) == 2
    app.dependency_overrides.clear()
    db.close()


def test_schedule_can_be_created_and_moved_to_past_dates() -> None:
    db = make_session()
    scheduler = User(username="scheduler-past-schedule", password_hash=hash_password("long-enough-password"), role="scheduler")
    client, headers = authenticated_client(db, scheduler)
    past_date = date.today() - timedelta(days=1)

    created = client.post("/reservists/training-schedules", headers=headers, json={
        "title": "과거 일정 시험",
        "training_type": "기본훈련",
        "training_round": 1,
        "service_year": 1,
        "sessions": [{"day_number": 1, "session_date": past_date.isoformat(), "credited_hours": 8}],
    })
    assert created.status_code == 201, created.text

    earlier_date = past_date - timedelta(days=1)
    moved = client.post(
        f"/reservists/training-schedules/{created.json()['id']}/move",
        headers=headers,
        json={
            "expected_version": created.json()["version"],
            "sessions": [{"day_number": 1, "session_date": earlier_date.isoformat(), "credited_hours": 8}],
        },
    )

    assert moved.status_code == 200, moved.text
    assert moved.json()["sessions"][0]["session_date"] == earlier_date.isoformat()
    app.dependency_overrides.clear()
    db.close()


def test_schedule_move_and_cancel_are_rejected_after_result_confirmation() -> None:
    db = make_session()
    scheduler = User(username="scheduler-final-schedule", password_hash=hash_password("long-enough-password"), role="scheduler")
    person = Person(
        military_number="26-RESULT-014", name="확정 결과", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    client, headers = authenticated_client(db, scheduler)
    session_day = date.today() + timedelta(days=3)
    schedule = client.post("/reservists/training-schedules", headers=headers, json={
        "title": "확정 일정", "training_type": "동원훈련Ⅱ형",
        "training_round": 1, "service_year": 1,
        "sessions": [
            {"day_number": 1, "session_date": session_day.isoformat(), "credited_hours": 16},
            {"day_number": 2, "session_date": (session_day + timedelta(days=1)).isoformat(), "credited_hours": 16},
        ],
    })
    assert schedule.status_code == 201, schedule.text
    schedule_id = schedule.json()["id"]
    assigned = client.post(
        f"/reservists/training-schedules/{schedule_id}/roster",
        headers=headers, json={"person_ids": [person.military_number]},
    )
    record = db.get(Education, assigned.json()["assigned"][0]["education_id"])
    record.attendance_status = "참석"
    record.training_hours = 32
    record.confirmed_by = scheduler.username
    db.commit()

    moved = client.post(f"/reservists/training-schedules/{schedule_id}/move", headers=headers, json={
        "expected_version": schedule.json()["version"],
        "sessions": [{"day_number": 1, "session_date": (session_day + timedelta(days=2)).isoformat(), "credited_hours": 16}],
    })
    cancelled = client.post(f"/reservists/training-schedules/{schedule_id}/cancel", headers=headers, json={
        "expected_version": schedule.json()["version"],
    })
    assert moved.status_code == 409
    assert cancelled.status_code == 409
    app.dependency_overrides.clear()
    db.close()


def test_schedule_move_and_cancel_reject_stale_versions() -> None:
    db = make_session()
    scheduler = User(username="scheduler-schedule-version", password_hash=hash_password("long-enough-password"), role="scheduler")
    client, headers = authenticated_client(db, scheduler)
    session_date = date.today() + timedelta(days=10)
    created = client.post("/reservists/training-schedules", headers=headers, json={
        "title": "버전 일정",
        "training_type": "동원훈련Ⅱ형",
        "training_round": 1,
        "service_year": 1,
        "sessions": [{"day_number": 1, "session_date": session_date.isoformat(), "credited_hours": 8}],
    })
    assert created.status_code == 201, created.text
    schedule = created.json()
    assert schedule["version"] == 1

    moved = client.post(f"/reservists/training-schedules/{schedule['id']}/move", headers=headers, json={
        "expected_version": 1,
        "sessions": [{"day_number": 1, "session_date": (session_date + timedelta(days=1)).isoformat(), "credited_hours": 8}],
    })
    stale_move = client.post(f"/reservists/training-schedules/{schedule['id']}/move", headers=headers, json={
        "expected_version": 1,
        "sessions": [{"day_number": 1, "session_date": (session_date + timedelta(days=2)).isoformat(), "credited_hours": 8}],
    })
    stale_cancel = client.post(f"/reservists/training-schedules/{schedule['id']}/cancel", headers=headers, json={
        "expected_version": 1,
    })

    assert moved.status_code == 200, moved.text
    assert moved.json()["version"] == 2
    assert stale_move.status_code == 409
    assert stale_cancel.status_code == 409
    persisted = db.get(TrainingSchedule, schedule["id"])
    assert persisted is not None
    assert persisted.version == 2
    assert persisted.sessions[0].session_date == session_date + timedelta(days=1)
    app.dependency_overrides.clear()
    db.close()


def test_schedule_completion_requires_past_sessions_and_confirmed_results() -> None:
    db = make_session()
    scheduler = User(
        username="scheduler-schedule-completion",
        password_hash=hash_password("long-enough-password"),
        role="scheduler",
    )
    people = [
        Person(
            military_number=f"26-COMPLETE-{index}",
            name=f"완료 확인 {index}",
            branch="육군",
            rank="병장",
            service_year=1,
            mobilization_status="동원미지정",
            status="active",
        )
        for index in (1, 2)
    ]
    db.add_all(people)
    client, headers = authenticated_client(db, scheduler)
    past_session = date.today() - timedelta(days=1)
    schedule = TrainingSchedule(
        title="완료 조건 확인",
        training_type="동원훈련Ⅱ형",
        training_round=1,
        service_year=1,
        sessions=[TrainingSession(day_number=1, session_date=past_session, credited_hours=8)],
    )
    future_schedule = TrainingSchedule(
        title="미래 일정 완료 제한",
        training_type="기본훈련",
        training_round=1,
        service_year=1,
        sessions=[TrainingSession(day_number=1, session_date=date.today() + timedelta(days=1), credited_hours=8)],
    )
    db.add_all([schedule, future_schedule])
    db.flush()
    records = [
        Education(
            person_id=person.military_number,
            education_year=1,
            training_year=past_session.year,
            scheduled_date=past_session,
            schedule_id=schedule.id,
            training_type=schedule.training_type,
            training_round=1,
            attendance_status="scheduled",
            training_hours=0,
            version=1,
        )
        for person in people
    ]
    db.add_all(records)
    db.commit()

    future_attempt = client.post(
        f"/reservists/training-schedules/{future_schedule.id}/complete",
        headers=headers,
        json={"expected_version": 1},
    )
    pending_attempt = client.post(
        f"/reservists/training-schedules/{schedule.id}/complete",
        headers=headers,
        json={"expected_version": 1},
    )
    assert future_attempt.status_code == 409
    assert pending_attempt.status_code == 409
    assert db.get(TrainingSchedule, schedule.id).version == 1

    records[0].attendance_status = "이수"
    records[0].training_hours = 8
    records[1].attendance_status = "무단불참"
    records[1].confirmed_by = scheduler.username
    db.commit()

    completed = client.post(
        f"/reservists/training-schedules/{schedule.id}/complete",
        headers=headers,
        json={"expected_version": 1},
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed"
    assert completed.json()["version"] == 2
    assert db.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.table_name == "training_schedule",
        AuditLog.record_id == schedule.id,
        AuditLog.action == "training_schedule.complete",
    )) == 1

    app.dependency_overrides.clear()
    db.close()
