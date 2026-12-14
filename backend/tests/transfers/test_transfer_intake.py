"""Transfer registration, placement choices and rollback."""

from datetime import date

from fastapi import HTTPException
import pytest
from sqlalchemy import select

from backend.tests.support.formation import ROOT
from user.app.api.transfers import pending_assignment_review_warning, submit_transfer_intake, transfer_assignment_options
from user.app.models.assignment import Assignment
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.organization import OrganizationNode
from user.app.models.transfer_intake import TransferIntake
from user.app.models.training_recalculation import TrainingCarryover, TrainingYearResult
from user.app.schemas.transfer_intake import (
	TransferIntakeCreate,
	TransferPersonDetails,
	TransferTrainingRecord,
)
from backend.tests.support.database import make_session
from backend.tests.support.formation import _person
from backend.tests.support.transfers import add_squad, confirm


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
			unit=ROOT,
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
		add_squad(db, 1, name="review transfer")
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
		confirmed = confirm(db, transfer.id, review_acknowledged=True)
		assert confirmed.assigned_squad_id == 1
		assert ("고발대상자" in confirmed.operational_statuses) == expected_flag
		assert any(json.loads(row.after_data).get("review_only") for row in db.scalars(select(AuditLog)) if row.after_data) == expected_flag


def test_transfer_stays_out_of_roster_until_confirmed() -> None:
	db = make_session()
	add_squad(db, 1, name="육군 병사 1분대")
	db.commit()
	transfer = submit_transfer_intake(transfer_payload(), db)

	assert transfer.status == "pending"
	assert pending_assignment_review_warning(transfer.id, db) == {"flagged": False}
	assert db.get(Person, "26-70000030") is None
	assert db.scalars(select(Education)).all() == []

	confirmed = confirm(db, transfer.id)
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
		confirmed = confirm(db, transfer.id)
		person = db.get(Person, transfer.military_number)
		assert confirmed.status == "confirmed"
		assert confirmed.assigned_squad_id is None
		assert confirmed.assignment_reason.startswith("분대 없음")
		assert person is not None and person.squad_id is None
		assert person.mobilization_status == "동원지정"


def test_transfer_with_incompatible_chosen_squad_is_rejected_and_nothing_is_registered() -> None:
	with make_session() as db:
		add_squad(db, 1, "동원지정")
		add_squad(db, 2, "5~6년차")
		db.commit()
		transfer = submit_transfer_intake(transfer_payload(), db)

		with pytest.raises(HTTPException) as error:
			confirm(db, transfer.id, squad_id=2)
		assert error.value.status_code == 409
		assert "분대 구분 불일치" in error.value.detail
		assert db.get(TransferIntake, transfer.id).status == "pending"
		assert db.get(Person, transfer.military_number) is None
		assert db.scalars(select(Education)).all() == []
		assert db.scalars(select(Assignment)).all() == []

		confirmed = confirm(db, transfer.id, squad_id=1)
		assert confirmed.assigned_squad_id == 1


def test_flagged_transfer_needs_review_acknowledgement_before_placement() -> None:
	with make_session() as db:
		add_squad(db, 1)
		db.commit()
		payload = transfer_payload()
		payload.training_records = [TransferTrainingRecord(
			service_year=1, training_year=date.today().year - 1, training_type="동원훈련Ⅰ형",
			training_round=1, training_hours=0, attendance_status="무단불참", confirmed_by="unit-test",
		)]
		transfer = submit_transfer_intake(payload, db)

		with pytest.raises(HTTPException) as error:
			confirm(db, transfer.id)
		assert error.value.status_code == 409
		assert error.value.detail["code"] == "review_warning_unacknowledged"
		assert error.value.detail["people"] == [transfer.military_number]
		assert db.get(TransferIntake, transfer.id).status == "pending"
		assert db.get(Person, transfer.military_number) is None
		assert db.scalars(select(Education)).all() == []

		confirmed = confirm(db, transfer.id, review_acknowledged=True)
		assert confirmed.assigned_squad_id == 1
		assert "고발대상자" in confirmed.operational_statuses


def test_transfer_can_be_registered_unassigned_on_request() -> None:
	with make_session() as db:
		add_squad(db, 1)
		db.commit()
		transfer = submit_transfer_intake(transfer_payload(), db)
		confirmed = confirm(db, transfer.id, leave_unassigned=True)
		assert confirmed.status == "confirmed"
		assert confirmed.assigned_squad_id is None
		assert confirmed.assignment_reason
		assert db.scalars(select(Assignment)).all() == []


def test_transfer_assignment_options_list_ranked_squads_or_the_failed_rule() -> None:
	with make_session() as db:
		add_squad(db, 1, "동원지정")
		add_squad(db, 2, "동원지정")
		add_squad(db, 3, "5~6년차")
		db.add(_person("member", squad_id=2))
		db.commit()
		transfer = submit_transfer_intake(transfer_payload(), db)

		options = transfer_assignment_options(transfer.id, db)
		assert (options["eligible"], options["category"], options["reason"], options["failed_rule"]) == (
			True, "동원지정", None, None)
		assert [(item["squad_id"], item["priority"], item["priority_label"]) for item in options["recommendations"]] == [
			(2, 1, "1순위"), (1, 2, "2순위")]
		assert db.get(Person, transfer.military_number) is None

		other = transfer_payload().model_copy(deep=True)
		other.person.military_number = "26-70000039"
		other.person.unit = "이전동대"
		other.training_records = []
		pending = submit_transfer_intake(other, db)
		options = transfer_assignment_options(pending.id, db)
		assert options["receiving_unit"] == ROOT
		assert [item["squad_id"] for item in options["recommendations"]] == [2, 1]
		assert db.get(TransferIntake, pending.id).person_details["unit"] == "이전동대"


def test_transfer_assignment_failure_rolls_back_registration_and_training(monkeypatch: pytest.MonkeyPatch) -> None:
	import user.app.api.transfers as transfer_api

	with make_session() as db:
		add_squad(db, 1, name="squad")
		db.commit()
		transfer = submit_transfer_intake(transfer_payload(), db)

		def fail_assignment(*args, **kwargs):
			assert kwargs["commit"] is False
			raise ValueError("forced assignment failure")

		monkeypatch.setattr(transfer_api, "confirm_assignment_selections", fail_assignment)
		with pytest.raises(HTTPException) as error:
			confirm(db, transfer.id)
		assert error.value.status_code == 409
		assert db.get(TransferIntake, transfer.id).status == "pending"
		assert db.get(Person, transfer.military_number) is None
		assert db.scalars(select(Education)).all() == []
		assert db.scalars(select(TrainingCarryover)).all() == []


def test_receiving_unit_preview_ranks_squads_and_confirmation_preserves_previous_unit() -> None:
	with make_session() as db:
		for squad_id in range(1, 5):
			add_squad(db, squad_id)
		db.add_all([_person("member-a", squad_id=2), _person("member-b", squad_id=2),
		            _person("member-c", squad_id=3)])
		db.commit()
		root = db.scalar(select(OrganizationNode).where(OrganizationNode.kind == "root"))
		payload = transfer_payload()
		payload.person.unit = "제5사단"
		transfer = submit_transfer_intake(payload, db)

		options = transfer_assignment_options(transfer.id, db, receiving_root_id=root.id)
		assert options["receiving_unit"] == ROOT
		assert options["eligible"] is True
		assert [(item["squad_id"], item.get("priority")) for item in options["squads"]] == [
			(2, 1), (3, 2), (1, 3), (4, None)]
		assert options["recommendations"][0]["current_fill_percent"] == 18.2
		assert options["recommendations"][0]["projected_fill_percent"] == 27.3
		assert db.get(Person, transfer.military_number) is None
		assert db.get(TransferIntake, transfer.id).person_details["unit"] == "제5사단"

		result = confirm(db, transfer.id, receiving_root_id=root.id, squad_id=3)
		assert result.assigned_squad_id == 3
		assert db.get(Person, transfer.military_number).unit == ROOT
		assert db.get(TransferIntake, transfer.id).person_details["unit"] == "제5사단"


@pytest.mark.parametrize("mobilization", ["학생예비군", "일부보류"])
def test_blocked_receiving_transfer_shows_disabled_squads_and_registers_unassigned(mobilization) -> None:
	with make_session() as db:
		add_squad(db, 1, "5~6년차")
		db.commit()
		root = db.scalar(select(OrganizationNode).where(OrganizationNode.kind == "root"))
		payload = transfer_payload()
		payload.person.unit = "제5사단"
		payload.person.service_year = 5
		payload.person.mobilization_status = mobilization
		payload.training_records = []
		transfer = submit_transfer_intake(payload, db)
		options = transfer_assignment_options(transfer.id, db, receiving_root_id=root.id)
		assert options["eligible"] is False
		assert options["recommendations"] == []
		assert len(options["squads"]) == 1
		info = options["squads"][0]
		assert info["selectable"] is False
		assert info["current_fill_percent"] == 0
		assert info["projected_fill_percent"] is None
		assert "편성 자격 제외" in info["reason"]
		with pytest.raises(HTTPException) as error:
			confirm(db, transfer.id, receiving_root_id=root.id, squad_id=1)
		assert error.value.status_code == 409
		assert db.get(Person, transfer.military_number) is None
		result = confirm(db, transfer.id, receiving_root_id=root.id, leave_unassigned=True)
		assert result.assigned_squad_id is None
		person = db.get(Person, transfer.military_number)
		assert person.unit == ROOT
		assert person.mobilization_status == mobilization


def test_receiving_root_validation_and_cross_unit_placement_roll_back() -> None:
	from backend.tests.support.formation import add_squads

	with make_session() as db:
		add_squad(db, 1)
		other = add_squads(db, {"다른 분대": "동원지정"}, root_name="다른동대")
		db.commit()
		root = db.scalar(select(OrganizationNode).where(OrganizationNode.name == ROOT))
		platoon = db.scalar(select(OrganizationNode).where(OrganizationNode.kind == "platoon"))
		transfer = submit_transfer_intake(transfer_payload(), db)
		for root_id in (9999, platoon.id):
			with pytest.raises(HTTPException) as error:
				transfer_assignment_options(transfer.id, db, receiving_root_id=root_id)
			assert error.value.status_code == 422
		options = transfer_assignment_options(transfer.id, db, receiving_root_id=root.id)
		assert [item["squad_id"] for item in options["squads"]] == [1]
		default = transfer_assignment_options(transfer.id, db)
		assert (default["receiving_root_id"], default["receiving_unit"]) == (root.id, ROOT)
		assert [item["squad_id"] for item in default["squads"]] == [1]
		with pytest.raises(HTTPException) as error:
			confirm(db, transfer.id, receiving_root_id=root.id, squad_id=other["다른 분대"].id)
		assert error.value.status_code == 409
		assert "소속 불일치" in error.value.detail
		assert db.get(Person, transfer.military_number) is None
		assert db.get(TransferIntake, transfer.id).status == "pending"


def test_transfer_squad_information_uses_configured_capacity_and_disables_full_or_incompatible_squads() -> None:
	with make_session() as db:
		add_squad(db, 1)
		add_squad(db, 2)
		add_squad(db, 3, "5~6년차")
		for node in db.scalars(select(OrganizationNode).where(OrganizationNode.kind == "squad")):
			node.planned_strength = 3 if node.squad_id == 1 else 1
		db.add_all([_person("a", squad_id=1), _person("b", squad_id=1), _person("c", squad_id=2)])
		db.commit()
		transfer = submit_transfer_intake(transfer_payload(), db)
		options = transfer_assignment_options(transfer.id, db)
		assert [item["squad_id"] for item in options["recommendations"]] == [1]
		partial, full, incompatible = options["squads"]
		assert (partial["current_fill_percent"], partial["projected_fill_percent"]) == (66.7, 100)
		assert (full["current_fill_percent"], full["remaining_seats"], full["selectable"]) == (100, 0, False)
		assert full["projected_fill_percent"] is None
		assert "정원 초과" in full["reason"]
		assert incompatible["selectable"] is False
		assert "분대 구분 불일치" in incompatible["reason"]


def test_transfer_assignment_preserves_carryover_and_annual_history(monkeypatch: pytest.MonkeyPatch) -> None:
	import user.app.api.transfers as transfer_api

	original_assign = transfer_api.confirm_assignment_selections
	with make_session() as db:
		add_squad(db, 1, name="squad")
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
		confirmed = confirm(db, transfer.id)
		assert confirmed.assigned_squad_id == 1
		assert snapshots["carryovers_before"] == snapshots["carryovers_after"]
		assert snapshots["history_before"]
		assert snapshots["history_before"] == snapshots["history_after"]


@pytest.mark.parametrize("mobilization", ["학생예비군", "일부보류"])
def test_non_assignable_transfer_is_confirmed_without_a_squad_or_designation_change(mobilization):
	with make_session() as db:
		add_squad(db, 1)
		db.commit()
		payload = transfer_payload().model_copy(deep=True)
		payload.person.mobilization_status = mobilization
		payload.training_records = []
		transfer = submit_transfer_intake(payload, db)
		result = confirm(db, transfer.id)
		person = db.get(Person, payload.person.military_number)
		assert result.status == "confirmed"
		assert result.assigned_squad_id is None
		assert result.assignment_reason
		assert person.squad_id is None
		assert person.mobilization_status == mobilization
		assert db.scalars(select(Assignment)).all() == []


def test_undesignated_transfer_is_placed_in_undesignated_squad_and_stays_undesignated():
	with make_session() as db:
		add_squad(db, 1, "동원지정", name="designated")
		add_squad(db, 2, "동원미지정", name="undesignated")
		db.add(_person("existing", squad_id=1))
		db.commit()
		payload = transfer_payload().model_copy(deep=True)
		payload.person.mobilization_status = "동원미지정"
		payload.training_records = []
		transfer = submit_transfer_intake(payload, db)
		result = confirm(db, transfer.id)
		assert result.assigned_squad_id == 2
		assert result.operational_statuses == ["동원미지정", "편성 완료"]
		assert db.get(Person, "existing").squad_id == 1
		assert db.get(Person, payload.person.military_number).mobilization_status == "동원미지정"
