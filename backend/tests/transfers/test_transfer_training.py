"""Training history validation and current-year recalculation on transfer."""

from datetime import date

from fastapi import HTTPException
from pydantic import ValidationError
import pytest
from sqlalchemy import select

from user.app.api.training import get_training_hours
from user.app.api.transfers import submit_transfer_intake
from user.app.models.annual_status import AnnualStatus
from user.app.models.education import Education
from user.app.models.formation_history_status import FormationHistoryStatus
from user.app.models.person import Person
from user.app.models.training_recalculation import (
	TrainingCarryover,
	TrainingCarryoverResolution,
	TrainingRoundState,
	TrainingYearResult,
)
from user.app.schemas.transfer_intake import (
	TransferIntakeCreate,
	TransferPersonDetails,
	TransferTrainingRecord,
)
from backend.tests.support.database import make_session
from user.app.services.training_recalculation import _today_korea
from backend.tests.support.transfers import confirm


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


@pytest.mark.parametrize(("year", "designation", "records", "expected", "stored"), [
	(2, "동원지정", [("기본훈련", 8)], (28, 8, 20), {"동원훈련Ⅰ형": (28, 0, 0), "기본훈련": (0, 8, 0)}),
	(5, "동원미지정", [("기본훈련", 8), ("작계훈련(전·후반기)", 6)], (20, 14, 6),
	 {"기본훈련": (8, 8, 0), "작계훈련": (12, 6, 0)}),
	(3, "동원미지정", [("동원훈련Ⅱ형", 4)], (32, 4, 28), {"동원훈련Ⅱ형": (32, 4, 28)}),
])
def test_transfer_counts_current_history_without_rebuilding_past_years(year, designation, records, expected, stored):
	calendar_year = _today_korea().year
	person = TransferPersonDetails(
		military_number="TEST-TR-HOURS", name="전입 테스트", branch="육군", rank="병장",
		service_year=year, discharge_date=date(calendar_year - year, 1, 1),
		position="소총수", mobilization_status=designation,
	)
	prior = TransferTrainingRecord(
		service_year=year - 1, training_year=calendar_year - 1, training_type="동원훈련Ⅱ형",
		training_round=2, training_hours=0, attendance_status="무단불참", confirmed_by="전 소속 확인자",
	)
	payload = TransferIntakeCreate(person=person, training_records=[prior, *[
		TransferTrainingRecord(
			service_year=year, training_year=calendar_year, training_type=kind, training_hours=hours,
		) for kind, hours in records
	]])
	other_id = "TEST-CONTROL"
	with make_session() as db:
		db.autoflush = False  # Match the API session, not the fixture default.
		other = submit_transfer_intake(TransferIntakeCreate(
			person=person.model_copy(update={"military_number": other_id}),
			training_records=[payload.training_records[1]],
		), db)
		confirm(db, other.id, leave_unassigned=True)

		def snapshot_other():
			return [
				db.execute(select(table).where(table.c.person_id == other_id).order_by(*table.primary_key)).all()
				for table in (Education.__table__, TrainingYearResult.__table__, TrainingRoundState.__table__)
			]

		protected = [AnnualStatus, FormationHistoryStatus, TrainingCarryover, TrainingCarryoverResolution]
		connection = db.connection()
		for model in protected:
			for action in ("INSERT", "UPDATE", "DELETE"):
				table = model.__tablename__
				connection.exec_driver_sql(
					f"CREATE TRIGGER guard_{table}_{action} BEFORE {action} ON {table} "
					"BEGIN SELECT RAISE(ABORT, 'unexpected protected history write'); END"
				)
		before = snapshot_other()
		pending = submit_transfer_intake(payload, db)
		assert confirm(db, pending.id, leave_unassigned=True).status == "confirmed"
		with pytest.raises(HTTPException) as retry:
			confirm(db, pending.id, leave_unassigned=True)
		assert retry.value.status_code == 409

		results = db.scalars(select(TrainingYearResult).where(TrainingYearResult.person_id == person.military_number)).all()
		assert {result.service_year for result in results} == {year}
		assert {r.training_type: (r.required_hours, r.counted_hours, r.unmet_hours) for r in results} == stored
		saved = db.scalars(select(Education).where(Education.person_id == person.military_number).order_by(Education.id)).all()
		assert [(r.education_year, r.training_type, r.training_hours, r.confirmed_by) for r in saved] == [
			(year - 1, prior.training_type, 0, prior.confirmed_by),
			*((year, kind, hours, None) for kind, hours in records),
		]
		progress = get_training_hours(person.military_number, db)["progress"]
		assert "transfer_hours" not in progress[year - 1]
		current = progress[year]
		assert tuple(current[key] for key in ("required_hours", "recognized_hours", "remaining_hours")) == expected
		assert current["transfer_hours"] == expected[1]
		assert snapshot_other() == before
		assert all(not db.scalars(select(model)).all() for model in protected)


def test_transfer_no_show_requires_confirming_person() -> None:
	with pytest.raises(ValidationError, match="confirmed_by"):
		TransferTrainingRecord(
			service_year=1,
			training_year=2025,
			training_type="동원훈련Ⅰ형",
			training_hours=0,
			attendance_status="무단불참",
		)
