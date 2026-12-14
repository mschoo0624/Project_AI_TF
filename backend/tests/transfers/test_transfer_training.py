"""Training history validation and carryover imported with a transfer."""

from datetime import date

from fastapi import HTTPException
from pydantic import ValidationError
import pytest
from sqlalchemy import select

from backend.tests.support.formation import ROOT
from user.app.api.transfers import submit_transfer_intake
from user.app.models.person import Person
from user.app.models.training_recalculation import (
	TrainingCarryover,
	TrainingRoundState,
	TrainingYearResult,
)
from user.app.schemas.transfer_intake import (
	TransferIntakeCreate,
	TransferPersonDetails,
	TransferTrainingRecord,
)
from backend.tests.support.database import make_session
from backend.tests.support.transfers import add_squad, confirm


def test_officer_type_two_round_accepts_28_hours() -> None:
	payload = TransferIntakeCreate(
		person=TransferPersonDetails(
			military_number="26-70000031",
			name="간부 전입예비군",
			branch="육군",
			rank="하사",
			service_year=2,
			position="분대장",
			mobilization_status="동원미지정",
		),
		training_records=[
			TransferTrainingRecord(
				service_year=2,
				training_year=2026,
				training_type="동원훈련Ⅱ형",
				training_round=2,
				training_hours=28,
			),
		],
	)
	db = make_session()

	transfer = submit_transfer_intake(payload, db)
	assert transfer.status == "pending"
	db.close()


def test_officer_type_two_repeated_failed_attempts_allow_32_hour_makeup() -> None:
	payload = TransferIntakeCreate(
		person=TransferPersonDetails(
			military_number="26-70000033",
			name="간부 보충훈련 전입",
			branch="육군",
			rank="하사",
			service_year=1,
			position="분대장",
			mobilization_status="동원미지정",
		),
		training_records=[
			TransferTrainingRecord(
				service_year=1,
				training_year=2026,
				training_type="동원훈련Ⅱ형",
				training_round=1,
				training_hours=0,
				attendance_status="무단불참",
				confirmed_by="확인자",
			),
			TransferTrainingRecord(
				service_year=1,
				training_year=2026,
				training_type="동원훈련Ⅱ형",
				training_round=2,
				training_hours=0,
				attendance_status="연기",
			),
			TransferTrainingRecord(
				service_year=1,
				training_year=2026,
				training_type="동원훈련Ⅱ형",
				training_round=3,
				training_hours=32,
			),
		],
	)
	db = make_session()

	transfer = submit_transfer_intake(payload, db)

	assert transfer.status == "pending"
	db.close()


def test_single_officer_type_two_failure_does_not_enable_32_hour_makeup() -> None:
	payload = TransferIntakeCreate(
		person=TransferPersonDetails(
			military_number="26-70000034",
			name="간부 단일 불참 전입",
			branch="육군",
			rank="하사",
			service_year=1,
			position="분대장",
			mobilization_status="동원미지정",
		),
		training_records=[
			TransferTrainingRecord(
				service_year=1,
				training_year=2026,
				training_type="동원훈련Ⅱ형",
				training_round=1,
				training_hours=0,
				attendance_status="무단불참",
				confirmed_by="확인자",
			),
			TransferTrainingRecord(
				service_year=1,
				training_year=2026,
				training_type="동원훈련Ⅱ형",
				training_round=2,
				training_hours=32,
			),
		],
	)
	db = make_session()

	with pytest.raises(HTTPException, match="28-hour requirement"):
		submit_transfer_intake(payload, db)
	db.close()


def test_officer_type_two_carryover_uses_32_hour_target() -> None:
	payload = TransferIntakeCreate(
		person=TransferPersonDetails(
			military_number="26-70000032",
			name="간부 이월 전입예비군",
			branch="육군",
			rank="하사",
			service_year=2,
			position="분대장",
			mobilization_status="동원미지정",
		),
		training_records=[
			TransferTrainingRecord(
				service_year=1,
				training_year=2025,
				training_type="동원훈련Ⅱ형",
				training_hours=20,
			),
			TransferTrainingRecord(
				service_year=2,
				training_year=2026,
				training_type="동원훈련Ⅱ형",
				training_hours=32,
			),
		],
	)
	db = make_session()

	transfer = submit_transfer_intake(payload, db)
	assert transfer.status == "pending"
	db.close()


def test_transfer_preserves_confirmed_round_one_absence_and_current_year_completion() -> None:
	db = make_session()
	add_squad(db, 1, "동원미지정", name="육군 병사 1분대")
	db.commit()
	payload = TransferIntakeCreate(
		person=TransferPersonDetails(
			military_number="26-70000040",
			name="차수 전입",
			branch="육군",
			rank="병장",
			service_year=2,
			position="소총수",
			mobilization_status="동원미지정",
			unit=ROOT,
		),
		training_records=[
			TransferTrainingRecord(
				service_year=1,
				training_year=date.today().year - 1,
				training_type="동원훈련Ⅱ형",
				training_round=1,
				training_hours=0,
				attendance_status="무단불참",
				confirmed_by="전 소속 확인자",
			),
			TransferTrainingRecord(
				service_year=1,
				training_year=date.today().year - 1,
				training_type="동원훈련Ⅱ형",
				training_round=2,
				training_hours=0,
				attendance_status="무단불참",
				confirmed_by="전 소속 확인자",
			),
			TransferTrainingRecord(
				service_year=2,
				training_year=date.today().year,
				training_type="기본훈련",
				training_round=1,
				training_hours=8,
			),
		],
	)
	transfer = submit_transfer_intake(payload, db)
	confirmed = confirm(db, transfer.id)
	assert confirmed.assigned_squad_id == 1

	carryover = db.scalars(select(TrainingCarryover).where(
		TrainingCarryover.person_id == payload.person.military_number,
		TrainingCarryover.origin_year == 1,
	)).one()
	round_state = db.scalars(select(TrainingRoundState).where(
		TrainingRoundState.person_id == payload.person.military_number,
		TrainingRoundState.training_type == "동원훈련Ⅱ형",
	)).one()
	# Formation never changes designation, so the current year stays on the 동원미지정 (Ⅱ형) plan.
	current_result = db.scalars(select(TrainingYearResult).where(
		TrainingYearResult.person_id == payload.person.military_number,
		TrainingYearResult.service_year == 2,
		TrainingYearResult.training_type == "동원훈련Ⅱ형",
	)).one()
	assert carryover.current_round == 3
	assert round_state.current_round == 3
	assert current_result.unmet_hours == 0
	assert db.scalars(select(TrainingYearResult).where(
		TrainingYearResult.person_id == payload.person.military_number,
		TrainingYearResult.training_type == "동원훈련Ⅰ형",
	)).all() == []
	assert db.get(Person, payload.person.military_number).mobilization_status == "동원미지정"
	db.close()


def test_transfer_no_show_requires_confirming_person() -> None:
	with pytest.raises(ValidationError, match="confirmed_by"):
		TransferTrainingRecord(
			service_year=1,
			training_year=2025,
			training_type="동원훈련Ⅰ형",
			training_hours=0,
			attendance_status="무단불참",
		)
