from datetime import date, datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import io
import json
from threading import Barrier, Event

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from starlette.requests import Request
from sqlalchemy.pool import StaticPool

from user.app.database import Base, get_db
from user.app.models import Education, Person, TrainingSchedule, TrainingSession
from user.app.models.user import User
from user.app.models.auth_session import AuthSession
from user.app.models.auth_login_failure import AuthLoginFailure
from user.app.models.audit_log import AuditLog
from user.app.models.postpoment import Postponement
from user.app.models.training_recalculation import TrainingRoundState, TrainingYearResult
from user.app.models.training_schedule import TrainingNotification, TrainingResultBatch
from user.app.models.training_recalculation import TrainingRolloverRun
from user.app.schemas.training_results import (
    TrainingResultBatchConfirm,
    TrainingRosterAssignment,
    TrainingScheduleUpdate,
)
from user.app.schemas.auth import BootstrapRequest
from user.app.services.auth import hash_password, issue_session, resolve_session, verify_password
from user.app.services.training import training_progress, training_round_satisfied
from user.app.services.training_results import result_state_hours_error, result_worklists
import user.app.services.training_results as training_results_service
from user.app.api.training_results import bulk_confirm_training_results
from user.app.api.auth import bootstrap_first_approver
from user.app.services.training_recalculation import recalculate_person, run_jan1_rollover
from user.app.main import app


def make_session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return Session(engine)


def authenticated_client(db: Session, *users: User) -> tuple[TestClient, dict[str, str]]:
    for user in users:
        db.add(user)
    db.flush()
    token, _ = issue_session(db, users[0])
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app), {"Authorization": f"Bearer {token}"}


def make_result_record(db: Session, person_id: str, *, training_type: str = "동원훈련Ⅱ형",
                       training_round: int = 1, credited_hours: int = 32) -> Education:
    past = date.today() - timedelta(days=2)
    schedule = TrainingSchedule(
        title="결과 입력 시험",
        training_type=training_type,
        training_round=training_round,
        service_year=1,
        sessions=[TrainingSession(day_number=1, session_date=past, credited_hours=credited_hours)],
    )
    db.add(schedule)
    db.flush()
    record = Education(
        person_id=person_id,
        education_year=1,
        training_year=past.year,
        scheduled_date=past,
        schedule_id=schedule.id,
        training_type=training_type,
        training_round=training_round,
        attendance_status="scheduled",
        training_hours=0,
        version=1,
    )
    db.add(record)
    db.flush()
    return record


def test_schedule_assignment_candidates_match_training_plan_type() -> None:
    db = make_session()
    type_i_person = Person(
        military_number="26-CANDIDATE-I",
        name="1형 대상",
        branch="육군",
        rank="병장",
        service_year=2,
        mobilization_status="동원지정",
        status="active",
    )
    type_ii_person = Person(
        military_number="26-CANDIDATE-II",
        name="2형 대상",
        branch="육군",
        rank="병장",
        service_year=2,
        mobilization_status="동원미지정",
        status="active",
    )
    schedule = TrainingSchedule(
        title="1형 대상 확인",
        training_type="동원훈련Ⅰ형",
        training_round=1,
        service_year=2,
        sessions=[TrainingSession(day_number=1, session_date=date(2026, 10, 12), credited_hours=12)],
    )
    db.add_all([type_i_person, type_ii_person, schedule])
    db.flush()

    candidates = training_results_service.schedule_assignment_candidates(db, schedule.id)

    assert candidates == [type_i_person.military_number]
    db.close()


def test_type_ii_assignment_targets_include_all_matching_people_and_mark_assigned_rows() -> None:
    db = make_session()
    available_person = Person(
        military_number="26-TARGET-TYPE-II-AVAILABLE",
        name="미부과 대상",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    assigned_person = Person(
        military_number="26-TARGET-TYPE-II-ASSIGNED",
        name="기부과 대상",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    other_plan_person = Person(
        military_number="26-TARGET-TYPE-I",
        name="1형 대상",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원지정",
        status="active",
    )
    other_year_person = Person(
        military_number="26-TARGET-OTHER-YEAR",
        name="다른 연차 대상",
        branch="육군",
        rank="병장",
        service_year=2,
        mobilization_status="동원미지정",
        status="active",
    )
    schedule = TrainingSchedule(
        title="1년차 동원훈련Ⅱ형 명단",
        training_type="동원훈련Ⅱ형",
        training_round=1,
        service_year=1,
        sessions=[TrainingSession(
            day_number=1,
            session_date=date.today() + timedelta(days=5),
            credited_hours=8,
        )],
    )
    db.add_all([available_person, assigned_person, other_plan_person, other_year_person, schedule])
    db.flush()
    db.add(Education(
        person_id=assigned_person.military_number,
        education_year=1,
        training_year=date.today().year,
        scheduled_date=schedule.sessions[0].session_date,
        schedule_id=schedule.id,
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
    ))
    db.flush()

    targets = training_results_service.schedule_assignment_targets(db, schedule.id)
    targets_by_person = {str(target["military_number"]): target for target in targets}

    assert set(targets_by_person) == {
        available_person.military_number,
        assigned_person.military_number,
    }
    assert targets_by_person[available_person.military_number]["assignment_error"] is None
    assert targets_by_person[assigned_person.military_number]["assignment_error"] == "Person is already on this roster"
    assert training_results_service.schedule_assignment_candidates(db, schedule.id) == [
        available_person.military_number,
    ]
    db.close()


def test_type_ii_assignment_reuses_pending_unassigned_record_but_blocks_completed_round() -> None:
    db = make_session()
    pending_person = Person(
        military_number="26-TARGET-PENDING-ROUND",
        name="미배정 훈련 예정",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    completed_person = Person(
        military_number="26-TARGET-COMPLETED-ROUND",
        name="완료된 차수",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    pending_record = Education(
        person_id=pending_person.military_number,
        education_year=1,
        training_year=date.today().year,
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
        source_kind="manual",
    )
    completed_record = Education(
        person_id=completed_person.military_number,
        education_year=1,
        training_year=date.today().year,
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="이수",
        training_hours=32,
        source_kind="manual",
    )
    schedule = TrainingSchedule(
        title="미배정 차수 재사용",
        training_type="동원훈련Ⅱ형",
        training_round=1,
        service_year=1,
        sessions=[TrainingSession(
            day_number=1,
            session_date=date.today() + timedelta(days=5),
            credited_hours=8,
        )],
    )
    scheduler = User(username="scheduler-pending-round", password_hash="test", role="scheduler")
    db.add_all([pending_person, completed_person, pending_record, completed_record, schedule, scheduler])
    db.flush()

    targets = training_results_service.schedule_assignment_targets(db, schedule.id)
    targets_by_person = {str(target["military_number"]): target for target in targets}
    assert targets_by_person[pending_person.military_number]["assignment_error"] is None
    assert targets_by_person[completed_person.military_number]["assignment_error"] is not None
    assert training_results_service.schedule_assignment_candidates(db, schedule.id) == [
        pending_person.military_number,
    ]

    assigned = training_results_service.assign_schedule_roster(
        db,
        schedule.id,
        TrainingRosterAssignment(person_ids=[pending_person.military_number]),
        scheduler,
    )
    persisted_records = db.scalars(select(Education).where(
        Education.person_id == pending_person.military_number,
        Education.education_year == 1,
        Education.training_type == "동원훈련Ⅱ형",
    )).all()

    assert len(assigned) == 1
    assert assigned[0].id == pending_record.id
    assert assigned[0].training_round == 1
    assert assigned[0].schedule_id == schedule.id
    assert assigned[0].version == 2
    assert len(persisted_records) == 1
    db.close()


def test_type_ii_roster_uses_schedule_round_and_preserves_partial_early_dismissal(monkeypatch) -> None:
    import user.app.services.training as training_service
    import user.app.services.training_recalculation as recalculation_service
    for module in (training_service, recalculation_service, training_results_service):
        monkeypatch.setattr(module, "EARLY_DISMISSAL_ADVANCES_ROUND", True)
    db = make_session()
    first_person = Person(
        military_number="26-AUTO-ROUND-1",
        name="자동 1차",
        branch="육군",
        rank="병장",
        service_year=2,
        mobilization_status="동원미지정",
        status="active",
    )
    second_person = Person(
        military_number="26-AUTO-ROUND-2",
        name="자동 2차",
        branch="육군",
        rank="병장",
        service_year=2,
        mobilization_status="동원미지정",
        status="active",
    )
    failed_first_round = Education(
        person_id=second_person.military_number,
        education_year=2,
        training_year=date.today().year,
        scheduled_date=date.today() - timedelta(days=2),
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="조기퇴소",
        training_hours=16,
    )
    round_one_schedule = TrainingSchedule(
        title="개인별 1차 일정",
        training_type="동원훈련Ⅱ형",
        training_round=1,
        service_year=2,
        sessions=[TrainingSession(
            day_number=1,
            session_date=date.today() + timedelta(days=5),
            credited_hours=32,
        )],
    )
    round_two_schedule = TrainingSchedule(
        title="개인별 2차 일정",
        training_type="동원훈련Ⅱ형",
        training_round=2,
        service_year=2,
        sessions=[TrainingSession(
            day_number=1,
            session_date=date.today() + timedelta(days=5),
            credited_hours=8,
        )],
    )
    scheduler = User(username="scheduler-auto-round", password_hash="test", role="scheduler")
    db.add_all([
        first_person, second_person, failed_first_round,
        round_one_schedule, round_two_schedule, scheduler,
    ])
    db.flush()
    db.add(TrainingRoundState(
        person_id=second_person.military_number,
        training_type="동원훈련Ⅱ형",
        current_round=1,
    ))
    db.flush()

    targets = training_results_service.schedule_assignment_targets(db, round_one_schedule.id)
    second_target = next(
        target for target in targets
        if target["military_number"] == second_person.military_number
    )
    assert second_target["assignment_error"] == "1차 조기퇴소 (잔여 16시간)"

    first_round_assignment = training_results_service.assign_schedule_roster(
        db,
        round_one_schedule.id,
        TrainingRosterAssignment(person_ids=[first_person.military_number]),
        scheduler,
    )
    second_round_assignment = training_results_service.assign_schedule_roster(
        db,
        round_two_schedule.id,
        TrainingRosterAssignment(person_ids=[second_person.military_number]),
        scheduler,
    )
    recalculate_person(db, second_person.military_number, 2, "test", scheduler.username)

    assert first_round_assignment[0].training_round == 1
    assert second_round_assignment[0].training_round == 2
    assert second_round_assignment[0].training_hours == 0
    assert failed_first_round.attendance_status == "조기퇴소"
    assert failed_first_round.training_hours == 16
    roster = training_results_service.schedule_roster(db, round_two_schedule.id)
    assert roster["roster"][0]["remaining_hours"] == 16
    db.close()


def test_small_early_dismissal_remainder_requires_approver_assignment_and_is_audited(monkeypatch) -> None:
    import user.app.services.training as training_service
    import user.app.services.training_recalculation as recalculation_service
    for module in (training_service, recalculation_service, training_results_service):
        monkeypatch.setattr(module, "EARLY_DISMISSAL_ADVANCES_ROUND", True)
    db = make_session()
    partial_person = Person(
        military_number="26-SMALL-REMAINDER",
        name="소액 잔여 대상",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    absent_person = Person(
        military_number="26-SMALL-REMAINDER-ABSENT",
        name="무단불참 대상",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    scheduler = User(username="scheduler-small-remainder", password_hash="test", role="scheduler")
    approver = User(username="approver-small-remainder", password_hash="test", role="approver")
    db.add_all([partial_person, absent_person, scheduler, approver])
    db.flush()
    partial_record = make_result_record(db, partial_person.military_number)
    absent_record = Education(
        person_id=absent_person.military_number,
        education_year=1,
        training_year=date.today().year,
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="무단불참",
        training_hours=0,
        confirmed_by="scheduler",
    )
    db.add(absent_record)
    db.flush()
    client, headers = authenticated_client(db, scheduler)

    confirmed = client.post("/reservists/training-results/bulk-confirm", headers=headers, json={
        "idempotency_key": "small-remainder-confirm-01",
        "entries": [{
            "education_id": partial_record.id,
            "expected_version": partial_record.version,
            "attendance_status": "조기퇴소",
            "training_hours": 28,
        }],
    })

    assert confirmed.status_code == 200, confirmed.text
    db.refresh(partial_record)
    assert partial_record.training_round == 1
    assert partial_record.attendance_status == "조기퇴소"
    assert partial_record.training_hours == 28
    assert partial_record.confirmed_by is None
    partial_progress = training_progress(db, partial_person, 1)
    assert partial_progress["remaining_hours"] == 4
    assert partial_progress["absence_recorded"] is False
    assert partial_progress["prosecution_risk"] is False
    assert db.scalar(select(TrainingRoundState.current_round).where(
        TrainingRoundState.person_id == partial_person.military_number,
        TrainingRoundState.training_type == "동원훈련Ⅱ형",
    )) == 2

    round_two_schedule = TrainingSchedule(
        title="잔여 4시간 2차 일정",
        training_type="동원훈련Ⅱ형",
        training_round=2,
        service_year=1,
        sessions=[TrainingSession(
            day_number=1,
            session_date=date.today() + timedelta(days=10),
            credited_hours=32,
        )],
    )
    db.add(round_two_schedule)
    db.flush()
    db.commit()

    direct_targets = training_results_service.schedule_assignment_targets(
        db, round_two_schedule.id, "scheduler"
    )
    assert next(
        item for item in direct_targets
        if item["military_number"] == partial_person.military_number
    )["assignment_error"] == "승인자 검토 필요: 잔여 4시간 (기준 8시간 이하)"
    candidate_response = client.get(
        f"/reservists/training-schedules/{round_two_schedule.id}/assignment-candidates",
        headers=headers,
    )
    assert candidate_response.status_code == 200, candidate_response.text
    targets = candidate_response.json()["training_targets"]
    partial_target = next(
        item for item in targets if item["military_number"] == partial_person.military_number
    )
    absence_target = next(
        item for item in targets if item["military_number"] == absent_person.military_number
    )
    assert partial_target["assignment_error"] == "승인자 검토 필요: 잔여 4시간 (기준 8시간 이하)"
    assert absence_target["assignment_error"] is None
    pending = training_results_service.result_worklists(db)["small_remainder_reviews"]
    assert len(pending) == 1
    assert pending[0]["remaining_hours"] == 4
    assert "28/32시간" in pending[0]["reason"]

    scheduler_error = client.post(
        f"/reservists/training-schedules/{round_two_schedule.id}/roster",
        headers=headers,
        json={"person_ids": [partial_person.military_number]},
    )
    assert scheduler_error.status_code == 422
    absence_assignment = client.post(
        f"/reservists/training-schedules/{round_two_schedule.id}/roster",
        headers=headers,
        json={"person_ids": [absent_person.military_number]},
    )
    assert absence_assignment.status_code == 201, absence_assignment.text

    approver_client, approver_headers = authenticated_client(db, approver)
    approver_targets_response = approver_client.get(
        f"/reservists/training-schedules/{round_two_schedule.id}/assignment-candidates",
        headers=approver_headers,
    )
    assert approver_targets_response.status_code == 200, approver_targets_response.text
    approver_targets = approver_targets_response.json()["training_targets"]
    assert next(
        item for item in approver_targets
        if item["military_number"] == partial_person.military_number
    )["assignment_error"] is None
    partial_assignment = approver_client.post(
        f"/reservists/training-schedules/{round_two_schedule.id}/roster",
        headers=approver_headers,
        json={"person_ids": [partial_person.military_number]},
    )
    assert partial_assignment.status_code == 201, partial_assignment.text
    db.refresh(partial_record)
    assert partial_record.attendance_status == "조기퇴소"
    assert partial_record.training_hours == 28
    assert partial_record.training_round == 1
    assert len(partial_assignment.json()["assigned"]) == 1
    db.flush()
    review_audit = db.scalars(select(AuditLog).where(
        AuditLog.action == "training_schedule.small_remainder_review",
        AuditLog.record_id == partial_record.id,
    )).one()
    audit_data = json.loads(review_audit.after_data or "{}")
    assert audit_data["decision"] == "approved_assignment"
    assert audit_data["threshold_hours"] == 8
    assert audit_data["remaining_hours"] == 4
    assert audit_data["policy_verified"] is False
    assert training_results_service.result_worklists(db)["small_remainder_reviews"] == []
    round_two_roster = training_results_service.schedule_roster(db, round_two_schedule.id)["roster"]
    partial_roster_row = next(
        row for row in round_two_roster
        if row["military_number"] == partial_person.military_number
    )
    assert partial_roster_row["remaining_hours"] == 4
    app.dependency_overrides.clear()
    db.close()


def test_small_remainder_review_threshold_includes_eight_hours(monkeypatch) -> None:
    import user.app.services.training as training_service
    import user.app.services.training_recalculation as recalculation_service
    for module in (training_service, recalculation_service, training_results_service):
        monkeypatch.setattr(module, "EARLY_DISMISSAL_ADVANCES_ROUND", True)
    db = make_session()
    person = Person(
        military_number="26-SMALL-REMAINDER-BOUNDARY",
        name="기준 경계 대상",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=date.today().year,
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="조기퇴소",
        training_hours=24,
    )
    db.add_all([person, record])
    db.flush()

    review_case = training_results_service._small_remainder_review_case(db, person, record)

    assert review_case is not None
    assert review_case["remaining_hours"] == 8
    assert review_case["threshold_hours"] == 8
    db.close()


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


@pytest.mark.parametrize("training_type", ["기본훈련", "작계훈련(전·후반기)"])
def test_general_roster_assignment_preserves_second_round(training_type: str) -> None:
    db = make_session()
    person = Person(
        military_number="TEST-GENERAL-ROUND", name="일반훈련 차수 확인", branch="육군",
        rank="병장", service_year=5, mobilization_status="동원미지정", status="active",
    )
    previous = Education(
        person_id=person.military_number, education_year=5, training_year=date.today().year,
        scheduled_date=date.today() - timedelta(days=10), training_type=training_type,
        training_round=1, attendance_status="무단불참", training_hours=0, confirmed_by="reviewer",
    )
    schedule = TrainingSchedule(
        title="일반훈련 2차", training_type=training_type, training_round=2, service_year=5,
        sessions=[TrainingSession(day_number=1, session_date=date.today() + timedelta(days=2), credited_hours=8)],
    )
    db.add_all([person, previous, schedule])
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    try:
        response = TestClient(app).post(
            f"/reservists/training-schedules/{schedule.id}/roster",
            json={"person_ids": [person.military_number]},
        )
        assert response.status_code == 201, response.text
        assigned = db.scalars(select(Education).where(Education.schedule_id == schedule.id)).one()
        assert assigned.training_round == 2
        assert assigned.training_type == training_type
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_schedule_assignment_candidates_exclude_existing_training_rounds() -> None:
    db = make_session()
    person = Person(
        military_number="26-CANDIDATE-EXISTING-ROUND",
        name="기존 차수 기록 대상",
        branch="육군",
        rank="병장",
        service_year=2,
        mobilization_status="동원지정",
        status="active",
    )
    schedule = TrainingSchedule(
        title="기존 차수 제외 확인",
        training_type="동원훈련Ⅰ형",
        training_round=1,
        service_year=2,
        sessions=[TrainingSession(
            day_number=1,
            session_date=date.today() + timedelta(days=1),
            credited_hours=12,
        )],
    )
    existing_record = Education(
        person_id=person.military_number,
        education_year=2,
        training_year=date.today().year,
        scheduled_date=date.today(),
        training_type="동원훈련Ⅰ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
    )
    db.add_all([person, schedule, existing_record])
    db.flush()

    candidates = training_results_service.schedule_assignment_candidates(db, schedule.id)

    assert person.military_number not in candidates
    db.close()


def test_roster_assignment_resets_orphaned_notification_when_education_id_is_reused() -> None:
    db = make_session()
    person = Person(
        military_number="26-RESULT-NOTIFICATION-REUSE",
        name="알림 재사용 대상",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    session_date = date.today() + timedelta(days=2)
    schedule = TrainingSchedule(
        title="알림 재사용 시험",
        training_type="동원훈련Ⅱ형",
        training_round=1,
        service_year=1,
        sessions=[TrainingSession(day_number=1, session_date=session_date, credited_hours=8)],
    )
    db.add_all([person, schedule])
    db.flush()
    old_record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=session_date.year,
        scheduled_date=session_date,
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
    )
    db.add(old_record)
    db.flush()
    reused_education_id = old_record.id
    db.add(TrainingNotification(
        education_id=reused_education_id,
        status="sent",
        retries=2,
        delivered_at=datetime(2026, 1, 1, 5, 30),
        recipient="과거 수령자",
        deliverer="과거 전달자",
    ))
    db.flush()
    db.delete(old_record)
    db.flush()
    client, headers = authenticated_client(
        db,
        User(username="scheduler-notification-reuse", password_hash="test", role="scheduler"),
    )

    assigned = client.post(
        f"/reservists/training-schedules/{schedule.id}/roster",
        headers=headers,
        json={"person_ids": [person.military_number]},
    )

    assert assigned.status_code == 201, assigned.text
    assert assigned.json()["assigned"][0]["education_id"] == reused_education_id
    notification = db.get(TrainingNotification, reused_education_id)
    assert notification is not None
    assert notification.status == "pending"
    assert notification.retries == 0
    assert notification.delivered_at is None
    assert notification.recipient is None
    assert notification.deliverer is None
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


def test_multi_day_event_links_one_education_result_row() -> None:
    db = make_session()
    person = Person(
        military_number="26-RESULT-001",
        name="테스터",
        branch="육군",
        rank="병장",
        service_year=2,
        mobilization_status="동원미지정",
        status="active",
    )
    schedule = TrainingSchedule(
        title="동원훈련 2형",
        training_type="동원훈련Ⅱ형",
        training_round=1,
        service_year=2,
    )
    schedule.sessions.extend([
        TrainingSession(day_number=1, session_date=date(2026, 10, 12), credited_hours=8),
        TrainingSession(day_number=2, session_date=date(2026, 10, 13), credited_hours=8),
        TrainingSession(day_number=3, session_date=date(2026, 10, 14), credited_hours=8),
        TrainingSession(day_number=4, session_date=date(2026, 10, 15), credited_hours=8),
    ])
    db.add_all([person, schedule])
    db.flush()
    result = Education(
        person_id=person.military_number,
        education_year=2,
        training_year=2026,
        scheduled_date=date(2026, 10, 12),
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
        schedule_id=schedule.id,
    )
    db.add(result)
    db.commit()

    persisted_schedule = db.get(TrainingSchedule, schedule.id)
    education_rows = db.scalars(
        select(Education).where(Education.schedule_id == schedule.id)
    ).all()

    assert persisted_schedule is not None
    assert [session.session_date for session in persisted_schedule.sessions] == [
        date(2026, 10, 12),
        date(2026, 10, 13),
        date(2026, 10, 14),
        date(2026, 10, 15),
    ]
    assert len(education_rows) == 1
    assert education_rows[0].id == result.id
    db.close()


def test_password_hash_and_expiring_session() -> None:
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


def test_round_completion_requires_counted_hours_even_for_hold_or_early_dismissal() -> None:
    assert not training_round_satisfied("보류", 0, 32)
    assert not training_round_satisfied("조기퇴소", 20, 32)
    assert training_round_satisfied("조기퇴소", 32, 32)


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
    db.commit()
    app.dependency_overrides[get_db] = lambda: db

    def fail_recalculation(*args, **kwargs):
        raise RuntimeError("forced recalculation failure")

    monkeypatch.setattr(training_results_service, "recalculate_person", fail_recalculation)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post("/reservists/training-results/bulk-confirm", json={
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
    assert record.confirmed_by == "unauthenticated"
    assert record.confirmed_at is not None
    audit = db.scalars(select(AuditLog).where(
        AuditLog.action == "training_result.bulk_confirm", AuditLog.record_id == record.id,
    )).one()
    assert audit.user_id is None
    assert audit.actor_label == "unauthenticated"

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
    assert reversal_audit.user_id is None
    assert reversal_audit.actor_label == "unauthenticated"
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


def test_schedule_and_roster_assignment_are_available_without_authentication() -> None:
    db = make_session()
    person = Person(
        military_number="26-RESULT-008", name="편성 대상", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    future_day = date.today() + timedelta(days=3)
    payload = {
        "title": "4일 동원훈련",
        "training_type": "동원훈련Ⅱ형",
        "training_round": 1,
        "service_year": 1,
        "sessions": [
            {"day_number": day, "session_date": (future_day + timedelta(days=day - 1)).isoformat(),
             "credited_hours": 8}
            for day in range(1, 5)
        ],
    }

    created = client.post("/reservists/training-schedules", json=payload)
    assert created.status_code == 201, created.text
    schedule_id = created.json()["id"]
    assigned = client.post(
        f"/reservists/training-schedules/{schedule_id}/roster",
        json={"person_ids": [person.military_number]},
    )
    roster = client.get(
        f"/reservists/training-schedules/{schedule_id}/roster?session_id={created.json()['sessions'][0]['id']}",
    )

    assert assigned.status_code == 201, assigned.text
    assert len(assigned.json()["assigned"]) == 1
    assert len(roster.json()["roster"]) == 1
    assert len(roster.json()["schedule"]["sessions"]) == 4
    assert db.scalar(select(func.count(Education.id)).where(Education.schedule_id == schedule_id)) == 1
    app.dependency_overrides.clear()
    db.close()


def test_schedule_roster_distinguishes_type_ii_soldier_cadre_and_remaining_hours() -> None:
    db = make_session()
    people = [
        Person(
            military_number=f"26-REMAIN-{suffix}",
            name=name,
            branch=branch,
            rank=rank,
            service_year=1,
            mobilization_status="동원미지정",
            status="active",
        )
        for suffix, name, branch, rank in [
            ("032", "병사 32시간", "육군", "병장"),
            ("028", "공군 병사 28시간", "공군", "병장"),
            ("020", "병사 잔여 20시간", "육군", "병장"),
            ("NCO", "간부 28시간", "육군", "하사"),
        ]
    ]
    schedule = TrainingSchedule(
        title="개인별 잔여시간",
        training_type="동원훈련Ⅱ형",
        training_round=1,
        service_year=1,
        sessions=[
            TrainingSession(
                day_number=day,
                session_date=date.today() + timedelta(days=day),
                credited_hours=8,
            )
            for day in range(1, 5)
        ],
    )
    db.add_all([*people, schedule])
    db.flush()
    for person in people:
        db.add(Education(
            person_id=person.military_number,
            education_year=1,
            training_year=date.today().year,
            scheduled_date=date.today() - timedelta(days=1),
            schedule_id=schedule.id,
            training_type="동원훈련Ⅱ형",
            training_round=1,
            attendance_status="scheduled",
            training_hours=0,
            version=1,
        ))
    db.add(Education(
        person_id=people[2].military_number,
        education_year=1,
        training_year=date.today().year,
        scheduled_date=date.today() - timedelta(days=10),
        training_type="기본훈련",
        attendance_status="참석",
        training_hours=12,
        version=1,
    ))
    db.flush()

    response = training_results_service.schedule_roster(db, schedule.id)

    assert {
        row["military_number"]: (row["required_hours"], row["remaining_hours"])
        for row in response["roster"]
    } == {
        "26-REMAIN-032": (32, 32),
        "26-REMAIN-028": (28, 28),
        "26-REMAIN-020": (32, 20),
        "26-REMAIN-NCO": (28, 28),
    }
    db.close()


def test_schedule_roster_uses_32_hour_type_ii_requirement_for_cadre_makeup() -> None:
    db = make_session()
    person = Person(
        military_number="26-REMAIN-NCO-MAKEUP",
        name="간부 보충훈련",
        branch="육군",
        rank="하사",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    schedule = TrainingSchedule(
        title="간부 3차 보충훈련",
        training_type="동원훈련Ⅱ형",
        training_round=3,
        service_year=1,
        sessions=[TrainingSession(
            day_number=1,
            session_date=date.today() + timedelta(days=1),
            credited_hours=32,
        )],
    )
    db.add_all([person, schedule])
    db.flush()
    absence = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=date.today().year,
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="무단불참",
        training_hours=0,
        confirmed_by="approver",
    )
    deferral = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=date.today().year,
        training_type="동원훈련Ⅱ형",
        training_round=2,
        attendance_status="연기",
        training_hours=0,
    )
    db.add_all([absence, deferral])
    db.flush()
    db.add(Postponement(
        person_id=person.military_number,
        type="delay",
        reason="approved deferral",
        status="approved",
        training_year=date.today().year,
        education_record_id=deferral.id,
    ))
    db.add(Education(
        person_id=person.military_number,
        education_year=1,
        training_year=date.today().year,
        scheduled_date=schedule.sessions[0].session_date,
        schedule_id=schedule.id,
        training_type="동원훈련Ⅱ형",
        training_round=3,
        attendance_status="scheduled",
        training_hours=0,
        version=1,
    ))
    db.flush()

    response = training_results_service.schedule_roster(db, schedule.id)

    assert response["roster"][0]["required_hours"] == 32
    assert response["roster"][0]["remaining_hours"] == 32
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


def test_type_i_absence_can_be_confirmed_without_authentication() -> None:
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
    client, _headers = authenticated_client(db, scheduler, approver)
    payload = {
        "idempotency_key": "result-type-i-absence",
        "entries": [{"education_id": record_id, "expected_version": 1,
                     "attendance_status": "무단불참", "training_hours": 0}],
    }

    allowed = client.post("/reservists/training-results/bulk-confirm", json=payload)

    assert allowed.status_code == 200, allowed.text
    db.refresh(record)
    assert record.attendance_status == "무단불참"
    assert record.confirmed_by == "unauthenticated"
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
    assert client.get("/auth/me").json()["username"] == "unauthenticated"
    assert client.post("/auth/logout").status_code == 204

    session = db.get(AuthSession, hashlib.sha256(token.encode("ascii")).hexdigest())
    assert session is not None
    session.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
    db.commit()
    expired = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert expired.status_code == 200
    assert expired.json()["username"] == "unauthenticated"
    app.dependency_overrides.clear()
    db.close()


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


def test_anonymous_actor_can_override_annual_hour_allowance_with_reason() -> None:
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
    client, _headers = authenticated_client(db, scheduler, approver)
    payload = {
        "entries": [{
            "education_id": record.id, "expected_version": 1,
            "attendance_status": "참석", "training_hours": 32,
            "override_allowance": True, "override_reason": "예외 승인 시험",
        }],
    }

    allowed = client.post("/reservists/training-results/bulk-confirm",
                          json={**payload, "idempotency_key": "anonymous-override-0001"})

    assert allowed.status_code == 200, allowed.text
    app.dependency_overrides.clear()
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


def test_personnel_reads_and_export_work_without_auth_and_are_audited_anonymously() -> None:
    db = make_session()
    viewer = User(username="viewer-private-reads", password_hash=hash_password("long-enough-password"), role="viewer")
    scheduler = User(username="scheduler-private-reads", password_hash=hash_password("long-enough-password"), role="scheduler")
    person = Person(
        military_number="26-RESULT-PRIVATE", name="  =2+2 한글", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    record = make_result_record(db, person.military_number)
    record.notes = "  =1+1 확인"
    client, viewer_headers = authenticated_client(db, viewer, scheduler)

    anonymous_read = client.get(f"/reservists/{person.military_number}/training-hours")
    anonymous_dashboard = client.get("/dashboard/summary")
    anonymous_hierarchy = client.get("/organization")
    viewer_read = client.get(f"/reservists/{person.military_number}/training-hours", headers=viewer_headers)
    history = client.get(f"/reservists/training-results/people/{person.military_number}", headers=viewer_headers)
    viewer_export = client.get("/reservists/training-results/export.csv", headers=viewer_headers)
    scheduler_token, _ = issue_session(db, scheduler)
    db.commit()
    scheduler_export = client.get("/reservists/training-results/export.csv", headers={
        "Authorization": f"Bearer {scheduler_token}",
    })

    assert anonymous_read.status_code == 200
    assert anonymous_dashboard.status_code == 200
    assert anonymous_hierarchy.status_code == 200
    assert viewer_read.status_code == 200
    assert history.status_code == 200
    assert viewer_export.status_code == 200
    assert scheduler_export.status_code == 200
    csv_text = scheduler_export.content.decode("utf-8")
    exported_row = next(csv.DictReader(io.StringIO(csv_text)))
    assert exported_row["name"] == "'  =2+2 한글"
    assert exported_row["notes"] == "'  =1+1 확인"
    view_audit = db.scalars(select(AuditLog).where(
        AuditLog.action == "training_result.history.view",
        AuditLog.entity_key == person.military_number,
    ).order_by(AuditLog.id.desc())).first()
    export_audit = db.scalars(select(AuditLog).where(
        AuditLog.action == "training_results.export",
    ).order_by(AuditLog.id.desc())).first()
    assert view_audit.user_id is None
    assert export_audit.user_id is None
    assert view_audit.actor_label == "unauthenticated"
    assert export_audit.actor_label == "unauthenticated"
    app.dependency_overrides.clear()
    db.close()


@pytest.mark.parametrize("path", [
    "/reservists/prosecution-targets",
    "/reservists/training-review-targets",
    "/reservists",
    "/persons",
    "/persons/assignment-candidates?position=소총수",
    "/reservists/private-read-matrix",
    "/persons/private-read-matrix",
    "/reservists/private-read-matrix/training-hours",
    "/squads/assignment-candidates",
    "/squads/assignments/recommendations/private-read-matrix",
    "/squads",
    "/squads/999",
    "/reservists/training-schedules",
    "/reservists/training-schedules/1/roster",
    "/reservists/training-schedules/1/assignment-candidates",
    "/reservists/training-results/worklists",
    "/reservists/training-results/people/private-read-matrix",
    "/reservists/training-results/export.csv",
    "/transfers",
    "/postponements",
    "/dashboard/summary",
    "/dashboard/daily",
    "/organization",
])
def test_personnel_read_routes_do_not_require_authentication(path: str) -> None:
    db = make_session()
    app.dependency_overrides[get_db] = lambda: db
    response = TestClient(app).get(path)
    assert response.status_code not in {401, 403}, f"{path} returned {response.status_code}"
    app.dependency_overrides.clear()
    db.close()


def test_prosecution_target_list_uses_confirmed_absence_rules() -> None:
    db = make_session()
    type_i_target = Person(
        military_number="TEST-PROSECUTION-TYPE-I",
        name="동원 1형 고발 기준",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    type_ii_target = Person(
        military_number="TEST-PROSECUTION-TYPE-II",
        name="3차 무단불참 고발 기준",
        branch="육군",
        rank="병장",
        service_year=3,
        mobilization_status="동원미지정",
        status="active",
    )
    basic_training_target = Person(
        military_number="TEST-PROSECUTION-BASIC",
        name="기본훈련 3차 고발 기준",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    operations_training_target = Person(
        military_number="TEST-PROSECUTION-OPERATIONS",
        name="작계훈련 3차 고발 기준",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    unconfirmed_absence = Person(
        military_number="TEST-PROSECUTION-UNCONFIRMED",
        name="확인자 누락",
        branch="육군",
        rank="병장",
        service_year=3,
        mobilization_status="동원미지정",
        status="active",
    )
    first_round_absence = Person(
        military_number="TEST-PROSECUTION-SECOND-ROUND",
        name="2차 무단불참",
        branch="육군",
        rank="병장",
        service_year=3,
        mobilization_status="동원미지정",
        status="active",
    )
    later_completion = Person(
        military_number="TEST-PROSECUTION-LATER-COMPLETION",
        name="후속 이수 기록",
        branch="육군",
        rank="병장",
        service_year=3,
        mobilization_status="동원미지정",
        status="active",
    )
    early_dismissal = Person(
        military_number="TEST-PROSECUTION-EARLY-DISMISSAL",
        name="조기퇴소",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    db.add_all([
        type_i_target, type_ii_target, basic_training_target, operations_training_target,
        unconfirmed_absence, first_round_absence, later_completion, early_dismissal,
    ])
    db.flush()
    db.add_all([
        Education(
            person_id=type_i_target.military_number,
            education_year=1,
            training_year=date.today().year,
            training_type="동원훈련Ⅰ형",
            training_round=1,
            attendance_status="무단불참",
            training_hours=0,
            confirmed_by="unit-test",
        ),
        Education(
            person_id=basic_training_target.military_number,
            education_year=1,
            training_year=date.today().year,
            training_type="기본훈련",
            training_round=3,
            attendance_status="무단불참",
            training_hours=0,
            confirmed_by="unit-test",
        ),
        Education(
            person_id=operations_training_target.military_number,
            education_year=1,
            training_year=date.today().year,
            training_type="작계훈련(전·후반기)",
            training_round=3,
            attendance_status="무단불참",
            training_hours=0,
            confirmed_by="unit-test",
        ),
        Education(
            person_id=type_ii_target.military_number,
            education_year=3,
            training_year=date.today().year,
            training_type="동원훈련Ⅱ형",
            training_round=3,
            attendance_status="무단불참",
            training_hours=0,
            confirmed_by="unit-test",
        ),
        Education(
            person_id=unconfirmed_absence.military_number,
            education_year=3,
            training_year=date.today().year,
            training_type="동원훈련Ⅱ형",
            training_round=3,
            attendance_status="무단불참",
            training_hours=0,
        ),
        Education(
            person_id=first_round_absence.military_number,
            education_year=3,
            training_year=date.today().year,
            training_type="동원훈련Ⅱ형",
            training_round=2,
            attendance_status="무단불참",
            training_hours=0,
            confirmed_by="unit-test",
        ),
        Education(
            person_id=later_completion.military_number,
            education_year=3,
            training_year=date.today().year,
            training_type="동원훈련Ⅱ형",
            training_round=3,
            attendance_status="무단불참",
            training_hours=0,
            confirmed_by="unit-test",
        ),
        Education(
            person_id=later_completion.military_number,
            education_year=3,
            training_year=date.today().year,
            training_type="동원훈련Ⅱ형",
            training_round=3,
            attendance_status="이수",
            training_hours=32,
            confirmed_by="unit-test",
        ),
        Education(
            person_id=early_dismissal.military_number,
            education_year=1,
            training_year=date.today().year,
            training_type="동원훈련Ⅱ형",
            training_round=3,
            attendance_status="조기퇴소",
            training_hours=28,
        ),
    ])
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    try:
        response = TestClient(app).get("/reservists/prosecution-targets")
        assert response.status_code == 200, response.text
        target_numbers = {row["military_number"] for row in response.json()}
        assert target_numbers == {
            type_i_target.military_number,
            type_ii_target.military_number,
            basic_training_target.military_number,
            operations_training_target.military_number,
            later_completion.military_number,
        }
        round_two_progress = training_progress(db, first_round_absence, 3)
        assert round_two_progress["round_escalated"] is True
        assert round_two_progress["prosecution_risk"] is False
        review_response = TestClient(app).get("/reservists/training-review-targets")
        assert review_response.status_code == 200, review_response.text
        review_numbers = {row["military_number"] for row in review_response.json()}
        assert unconfirmed_absence.military_number in review_numbers
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_approved_deferral_or_hold_removes_third_round_absence_from_target_list() -> None:
    db = make_session()
    delay_person = Person(
        military_number="TEST-PROSECUTION-APPROVED-DELAY",
        name="승인 연기",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    hold_person = Person(
        military_number="TEST-PROSECUTION-APPROVED-HOLD",
        name="승인 보류",
        branch="육군",
        rank="병장",
        service_year=1,
        mobilization_status="동원미지정",
        status="active",
    )
    db.add_all([delay_person, hold_person])
    db.flush()
    delay_record = Education(
        person_id=delay_person.military_number,
        education_year=1,
        training_year=date.today().year,
        training_type="동원훈련Ⅱ형",
        training_round=3,
        attendance_status="무단불참",
        training_hours=0,
        confirmed_by="unit-test",
    )
    hold_record = Education(
        person_id=hold_person.military_number,
        education_year=1,
        training_year=date.today().year,
        training_type="동원훈련Ⅱ형",
        training_round=3,
        attendance_status="무단불참",
        training_hours=0,
        confirmed_by="unit-test",
    )
    db.add_all([delay_record, hold_record])
    db.flush()
    db.add_all([
        Postponement(
            person_id=delay_person.military_number,
            type="delay",
            reason="승인된 연기",
            status="approved",
            training_year=date.today().year,
            education_record_id=delay_record.id,
        ),
        Postponement(
            person_id=hold_person.military_number,
            type="hold",
            reason="법규보류",
            status="approved",
            training_year=date.today().year,
            education_record_id=hold_record.id,
            credited_hours=32,
        ),
    ])
    db.commit()
    recalculate_person(db, hold_person.military_number, 1, "test", "unit-test")
    hold_result = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == hold_person.military_number,
        TrainingYearResult.service_year == 1,
        TrainingYearResult.training_type == "동원훈련Ⅱ형",
    )).one()
    assert hold_result.credited_hours == 32
    assert hold_result.unmet_hours == 0

    app.dependency_overrides[get_db] = lambda: db
    try:
        response = TestClient(app).get("/reservists/prosecution-targets")
        assert response.status_code == 200, response.text
        target_numbers = {row["military_number"] for row in response.json()}
        assert delay_person.military_number not in target_numbers
        assert hold_person.military_number not in target_numbers
    finally:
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
