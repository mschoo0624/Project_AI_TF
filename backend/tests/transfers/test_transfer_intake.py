"""Transfer registration, assignment and rollback."""

from datetime import date
from fastapi import HTTPException
import pytest
from sqlalchemy import select
from user.app.api.transfers import confirm_transfer_intake, pending_assignment_review_warning, submit_transfer_intake
from user.app.models.assignment import Assignment
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.models.transfer_intake import TransferIntake
from user.app.models.training_recalculation import TrainingCarryover, TrainingYearResult
from user.app.schemas.transfer_intake import (
	TransferIntakeCreate,
	TransferPersonDetails,
	TransferTrainingRecord,
)
from backend.tests.support.database import make_session


def transfer_payload() -> TransferIntakeCreate:
	return TransferIntakeCreate(
		person=TransferPersonDetails(
			military_number="26-70000030",
			name="전입예비군",
			branch="육군",
			rank="병장",
			service_year=2,
			position="소총수",
			mobilization_status="동원지정",
		),
		training_records=[
			TransferTrainingRecord(
				service_year=1,
				training_year=2025,
				training_type="동원훈련Ⅰ형",
				training_round=1,
				training_hours=28,
			),
		],
	)


@pytest.mark.parametrize(("training_type", "round_numbers", "expected_flag"), [
	("동원훈련Ⅰ형", [1], True),
	("기본훈련", [3], True),
	("동원훈련Ⅱ형", [1, 2, 3], True),
	("동원훈련Ⅱ형", [3], True),
	("동원훈련Ⅱ형", [1, 2], False),
])
def test_pending_review_warning_is_readonly_and_matches_assignment_audit(training_type, round_numbers, expected_flag):
	import json
	from user.app.models.audit_log import AuditLog

	with make_session() as db:
		db.add(Squad(id=1, name="review transfer"))
		db.commit()
		payload = transfer_payload()
		payload.training_records = [TransferTrainingRecord(
			service_year=1, training_year=date.today().year - 1, training_type=training_type,
			training_round=round_number, training_hours=0, attendance_status="무단불참", confirmed_by="unit-test",
		) for round_number in round_numbers]
		transfer = submit_transfer_intake(payload, db)
		assert pending_assignment_review_warning(transfer.id, db) == {"flagged": expected_flag}
		assert db.get(Person, transfer.military_number) is None
		assert list(db.scalars(select(Education))) == []
		confirmed = confirm_transfer_intake(transfer.id, db)
		assert confirmed.assigned_squad_id == 1
		assert ("고발대상자" in confirmed.operational_statuses) == expected_flag
		assert any(json.loads(row.after_data).get("review_only") for row in db.scalars(select(AuditLog)) if row.after_data) == expected_flag


def test_transfer_stays_out_of_roster_until_confirmed() -> None:
	db = make_session()
	db.add(Squad(id=1, name="육군 병사 1분대"))
	db.commit()
	transfer = submit_transfer_intake(transfer_payload(), db)

	assert transfer.status == "pending"
	assert pending_assignment_review_warning(transfer.id, db) == {"flagged": False}
	assert db.get(Person, "26-70000030") is None
	assert db.scalars(select(Education)).all() == []

	confirmed = confirm_transfer_intake(transfer.id, db)
	person = db.get(Person, "26-70000030")
	records = db.scalars(
		select(Education).where(Education.person_id == "26-70000030")
	).all()

	assert confirmed.status == "confirmed"
	assert "고발대상자" not in confirmed.operational_statuses
	assert confirmed.assigned_squad_id == 1
	assert person is not None
	assert person.registration_type == "예비군 전입"
	assert person.squad_id == 1
	assert db.scalars(select(Assignment).where(Assignment.person_id == person.military_number)).one().squad_id == 1
	assert len(records) == 1
	assert records[0].education_year == 1
	assert records[0].training_year == 2025
	assert records[0].training_type == "동원훈련Ⅰ형"
	assert records[0].training_hours == 28
	db.close()


def test_transfer_confirmation_without_compatible_squad_registers_unassigned_with_reason() -> None:
	with make_session() as db:
		transfer = submit_transfer_intake(transfer_payload(), db)
		confirmed = confirm_transfer_intake(transfer.id, db)
		person = db.get(Person, transfer.military_number)
		assert confirmed.status == "confirmed"
		assert confirmed.assigned_squad_id is None
		assert confirmed.assignment_reason == "분대가 없습니다."
		assert person is not None and person.squad_id is None


def test_transfer_assignment_failure_rolls_back_registration_and_training(monkeypatch: pytest.MonkeyPatch) -> None:
	import user.app.api.transfers as transfer_api

	with make_session() as db:
		db.add(Squad(id=1, name="squad"))
		db.commit()
		transfer = submit_transfer_intake(transfer_payload(), db)

		def fail_assignment(*args, **kwargs):
			assert kwargs["commit"] is False
			raise ValueError("forced assignment failure")

		monkeypatch.setattr(transfer_api, "confirm_assignment_selections", fail_assignment)
		with pytest.raises(HTTPException) as error:
			confirm_transfer_intake(transfer.id, db)
		assert error.value.status_code == 409
		assert db.get(TransferIntake, transfer.id).status == "pending"
		assert db.get(Person, transfer.military_number) is None
		assert db.scalars(select(Education)).all() == []
		assert db.scalars(select(TrainingCarryover)).all() == []


def test_transfer_assignment_preserves_carryover_and_annual_history(monkeypatch: pytest.MonkeyPatch) -> None:
	import user.app.api.transfers as transfer_api

	original_assign = transfer_api.confirm_assignment_selections
	with make_session() as db:
		db.add(Squad(id=1, name="squad"))
		db.commit()
		transfer = submit_transfer_intake(transfer_payload(), db)
		stored = db.get(TransferIntake, transfer.id)
		stored.carryovers = [{
			"origin_year": 24, "training_type": "동원훈련Ⅰ형",
			"origin_round": 1, "current_round": 2, "hours": 8,
		}]
		db.commit()
		snapshots: dict[str, tuple[tuple[object, ...], ...]] = {}

		def snapshot(model, person_id: str) -> tuple[tuple[object, ...], ...]:
			query = select(model).where(model.person_id == person_id)
			if model is TrainingYearResult:
				query = query.where(TrainingYearResult.service_year < 2)
			return tuple(tuple(getattr(row, column.name) for column in model.__table__.columns)
			             for row in db.scalars(query))

		def check_preserved(*args, **kwargs):
			person_id = args[1][0][0]
			db.flush()
			snapshots["carryovers_before"] = snapshot(TrainingCarryover, person_id)
			snapshots["history_before"] = snapshot(TrainingYearResult, person_id)
			result = original_assign(*args, **kwargs)
			db.flush()
			snapshots["carryovers_after"] = snapshot(TrainingCarryover, person_id)
			snapshots["history_after"] = snapshot(TrainingYearResult, person_id)
			return result

		monkeypatch.setattr(transfer_api, "confirm_assignment_selections", check_preserved)
		confirmed = confirm_transfer_intake(transfer.id, db)
		assert confirmed.assigned_squad_id == 1
		assert snapshots["carryovers_before"] == snapshots["carryovers_after"]
		assert snapshots["history_before"]
		assert snapshots["history_before"] == snapshots["history_after"]


@pytest.mark.parametrize("mobilization", ["학생예비군", "일부보류"])
def test_non_assignable_transfer_is_confirmed_without_a_squad_or_designation_change(mobilization):
	with make_session() as db:
		payload = transfer_payload().model_copy(deep=True)
		payload.person.mobilization_status = mobilization
		payload.training_records = []
		transfer = submit_transfer_intake(payload, db)
		result = confirm_transfer_intake(transfer.id, db)
		person = db.get(Person, payload.person.military_number)
		assert result.status == "confirmed"
		assert result.assigned_squad_id is None
		assert person.squad_id is None
		assert person.mobilization_status == mobilization
		assert db.scalars(select(Assignment)).all() == []


def test_undesignated_transfer_becomes_designated_when_assigned():
	with make_session() as db:
		db.add(Squad(id=1, name="mixed designation"))
		db.add(Person(military_number="existing", name="existing", branch="육군", rank="병장",
		              service_year=2, position="소총수", mobilization_status="동원지정", status="active", squad_id=1))
		db.commit()
		payload = transfer_payload().model_copy(deep=True)
		payload.person.mobilization_status = "동원미지정"
		payload.training_records = []
		transfer = submit_transfer_intake(payload, db)
		result = confirm_transfer_intake(transfer.id, db)
		assert result.assigned_squad_id == 1
		assert result.operational_statuses == ["편성 완료"]
		assert db.get(Person, "existing").squad_id == 1
		assert db.get(Person, payload.person.military_number).mobilization_status == "동원지정"
