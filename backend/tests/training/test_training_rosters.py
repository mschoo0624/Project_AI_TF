"""Training eligibility, roster assignment, and remaining-hour handling."""

from datetime import date, datetime, timedelta
import json
from unittest.mock import patch
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from user.app.database import get_db
from user.app.models import Education, Person, TrainingSchedule, TrainingSession
from user.app.models.user import User
from user.app.models.audit_log import AuditLog
from user.app.models.postpoment import Postponement
from user.app.models.training_recalculation import TrainingRoundState
from user.app.models.training_schedule import TrainingNotification
from user.app.schemas.training_results import TrainingRosterAssignment
from user.app.services.training import training_progress
import user.app.services.training_results as training_results_service
from user.app.services.training_recalculation import recalculate_person
from user.app.main import app
from backend.tests.support.database import make_session
from backend.tests.support.training_api import authenticated_client, make_result_record


def test_assignment_display_contract_is_read_only_and_matches_existing_decisions(caplog) -> None:
    from user.app.database import Base

    db = make_session()
    current_year = date.today().year
    people = [
        Person(military_number=key, name=f"합성 {key}", branch="육군", rank="병장",
               service_year=1, discharge_date=date(current_year - 1, 1, 1),
               mobilization_status="동원미지정", status="active", is_test_data=True)
        for key in ("FREE", "ASSIGNED", "ROUND2")
    ]
    schedule = TrainingSchedule(
        title="합성 부과 명단", training_type="동원훈련Ⅱ형", training_round=1, service_year=1,
        sessions=[TrainingSession(day_number=1, session_date=date.today() + timedelta(days=10), credited_hours=8)],
    )
    db.add_all([*people, schedule])
    db.flush()
    db.add_all([
        Education(person_id="ASSIGNED", education_year=1, training_year=current_year, training_hours=0,
                  training_type="동원훈련Ⅱ형", training_round=1, attendance_status="scheduled",
                  schedule_id=schedule.id, scheduled_date=schedule.sessions[0].session_date),
        Education(person_id="ROUND2", education_year=1, training_year=current_year, training_hours=0,
                  training_type="동원훈련Ⅱ형", training_round=1, attendance_status="무단불참",
                  confirmed_by="synthetic", scheduled_date=date.today() - timedelta(days=10)),
    ])
    client, headers = authenticated_client(db, User(username="selection-test", password_hash="unused", role="scheduler"))

    def snapshot():
        db.expire_all()
        return {table.name: db.execute(select(table)).all() for table in Base.metadata.sorted_tables}

    try:
        before = snapshot()
        request_id = "abcdef0123456789abcdef0123456789"
        with caplog.at_level("INFO", logger="user.app.main"):
            response = client.get(
                f"/reservists/training-schedules/{schedule.id}/assignment-candidates",
                headers={**headers, "X-Request-ID": request_id},
            )
        assert response.status_code == 200
        assert response.headers["X-Request-ID"] == request_id
        assert request_id in caplog.text
        data = response.json()
        assert data["counts"] == {"all": 3, "assignable": 1, "assigned": 1, "unavailable": 1}
        assert data["military_numbers"] == ["FREE"]
        rows = {row["military_number"]: row for row in data["people"]}
        assert rows["FREE"]["hours_label"] == "잔여 32시간"
        assert rows["FREE"]["personnel_category"] == "병사"
        assert rows["ASSIGNED"]["assignment_state"] == "assigned"
        assert rows["ROUND2"]["training_round"] == 2
        assert rows["ROUND2"]["assignment_state"] == "unavailable"
        assert list(data["unavailable_by_reason"].values()) == [1]
        assert data["schedule"]["version"] == schedule.version
        assert snapshot() == before

        rejected = client.post(
            f"/reservists/training-schedules/{schedule.id}/roster",
            headers=headers, json={"person_ids": ["FREE", "ROUND2"]},
        )
        assert rejected.status_code == 422
        assert rejected.headers["X-Request-ID"]
        assert snapshot() == before
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_assignment_failures_keep_request_id_and_cors_without_leaking_server_errors(monkeypatch, caplog) -> None:
    from user.app.api import training_results as api

    db = make_session()
    actor = User(username="selection-errors", password_hash="unused", role="viewer")
    client, headers = authenticated_client(db, actor)
    request_id = "abcdef0123456789abcdef0123456789"
    headers = {**headers, "X-Request-ID": request_id, "Origin": "http://localhost:5173"}
    try:
        denied = client.post("/reservists/training-schedules/1/roster", headers=headers, json={"person_ids": ["TEST"]})
        assert denied.status_code == 403
        assert denied.headers["X-Request-ID"] == request_id
        assert db.scalars(select(Education)).all() == []
        actor.role = "scheduler"
        db.commit()
        monkeypatch.setattr(api, "schedule_assignment_targets", lambda *args: [])

        def fail(*args):
            raise RuntimeError("synthetic internal details")

        monkeypatch.setattr(api, "assignment_selection_data", fail)
        failed = client.get("/reservists/training-schedules/1/assignment-candidates", headers=headers)
        assert failed.status_code == 500
        assert failed.json() == {"detail": "요청을 처리하지 못했습니다. 다시 시도해 주세요."}
        assert failed.headers["X-Request-ID"] == request_id
        assert failed.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert failed.headers["access-control-expose-headers"] == "X-Request-ID"
        assert request_id in caplog.text
        assert "synthetic internal details" in caplog.text
    finally:
        app.dependency_overrides.clear()
        db.close()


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

    # 차수 확인에서 전체 이수 현황을 다시 산출하거나 이미 부과된 인원을 재검사하지 않는다.
    with patch.object(training_results_service, "all_training_progress",
                      wraps=training_results_service.all_training_progress) as progress:
        targets = training_results_service.schedule_assignment_targets(db, schedule.id)
        progress.assert_called_once_with(db, available_person)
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
