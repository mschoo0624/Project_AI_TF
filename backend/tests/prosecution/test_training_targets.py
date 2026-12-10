"""Confirmed training-absence target list through the HTTP API."""

from datetime import date
from fastapi.testclient import TestClient
from sqlalchemy import select
from user.app.database import get_db
from user.app.models import Education, Person
from user.app.models.postpoment import Postponement
from user.app.models.training_recalculation import TrainingYearResult
from user.app.services.training import training_progress
from user.app.services.training_recalculation import recalculate_person
from user.app.main import app
from backend.tests.support.database import make_session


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
