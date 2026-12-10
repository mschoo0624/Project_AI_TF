from datetime import date

from fastapi import HTTPException
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from tests.formation_helpers import ROOT, attach_squads
from user.app.api.transfers import (
	TransferConfirmation,
	confirm_transfer_intake,
	pending_assignment_review_warning,
	submit_transfer_intake,
	transfer_assignment_options,
)
from user.app.models.assignment import Assignment
from user.app.models.education import Education
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.models.transfer_intake import TransferIntake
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
from user.app.services.assignment import (
	recommend_squads_for_person,
	squad_candidate_people,
	squad_recommendation_failure_reason,
)
from user.app.services.organization import plan_vacancies


def make_session() -> Session:
	engine = create_engine(
		"sqlite://",
		connect_args={"check_same_thread": False},
		poolclass=StaticPool,
	)
	from user.app import models  # noqa: F401

	models.Person.metadata.create_all(engine)
	return Session(engine)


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


def confirm(db: Session, transfer_id: int, **choice):
	"""Call the endpoint directly; no body means the 1순위 recommendation."""
	return confirm_transfer_intake(transfer_id, TransferConfirmation(**choice) if choice else None, db)


def add_squad(db: Session, squad_id: int, category: str | None = "동원지정", name: str | None = None) -> None:
	db.add(Squad(id=squad_id, name=name or f"{squad_id}분대"))
	db.flush()
	attach_squads(db, {squad_id: category})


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
		assert options["recommendations"] == []
		assert options["failed_rule"] == "소속 불일치"


def _formation_tree(
	db: Session, squad_ids: list[int], unit: str = ROOT, category: str | None = "동원지정",
) -> None:
	root = OrganizationNode(id=1, kind="root", name=unit)
	db.add(root)
	for index, squad_id in enumerate(squad_ids):
		platoon = OrganizationNode(
			id=10 + index, kind="platoon", name=f"{index + 1}소대", parent_id=root.id,
		)
		db.add(platoon)
		db.add(Squad(id=squad_id, name=f"{index + 1}분대", category=category))
		db.add(OrganizationNode(
			id=100 + index, kind="squad", name=f"{index + 1}분대",
			parent_id=platoon.id, squad_id=squad_id, planned_strength=11,
		))
	db.flush()


def _person(
	military_number: str,
	*,
	unit: str = ROOT,
	position: str = "소총수",
	service_year: int = 2,
	squad_id: int | None = None,
	rank: str = "병장",
	branch: str = "육군",
) -> Person:
	return Person(
		military_number=military_number, name=military_number, unit=unit,
		branch=branch, rank=rank, service_year=service_year, position=position,
		mobilization_status="동원지정", status="active", squad_id=squad_id,
	)


@pytest.mark.parametrize(
	("case", "expected"),
	[
		("unit", "소속 불일치"),
		("category", "분대 구분 불일치"),
		("uncategorized", "분대 구분 불일치"),
		("branch", "군별 불일치"),
		("personnel", "인원 구분 불일치"),
		("year-9", "9년차 이상"),
		("full", "정원 초과"),
	],
)
def test_transfer_recommendation_failure_reports_the_blocking_rule(case: str, expected: str) -> None:
	with make_session() as db:
		category = {"category": "5~6년차", "uncategorized": None}.get(case, "동원지정")
		_formation_tree(db, [1], category=category)
		person = _person(
			"candidate",
			unit="이전동대" if case == "unit" else ROOT,
			service_year=9 if case == "year-9" else 2,
		)
		db.add(person)
		if case == "branch":
			db.add(_person("member", branch="해군", squad_id=1))
		elif case == "personnel":
			db.add(_person("member", rank="하사", squad_id=1))
		elif case == "full":
			for index in range(11):
				db.add(_person(f"member-{index}", squad_id=1))
		db.commit()
		reason = squad_recommendation_failure_reason(db, person)
		assert reason is not None and expected in reason
		assert recommend_squads_for_person(db, person.military_number) == []


def test_positions_mix_and_seventh_year_is_assignable() -> None:
	with make_session() as db:
		_formation_tree(db, [1, 2])
		db.get(Squad, 2).category = "7~8년차"
		db.add(_person("member", position="보병", squad_id=1))
		rifleman = _person("rifleman")
		seventh = _person("seventh", service_year=7)
		db.add_all([rifleman, seventh])
		db.commit()
		assert [item["squad_id"] for item in recommend_squads_for_person(db, "rifleman")] == [1]
		assert [item["squad_id"] for item in recommend_squads_for_person(db, "seventh")] == [2]


def test_existing_unit_without_squads_reports_missing_squad_not_unit_mismatch() -> None:
	with make_session() as db:
		db.add(OrganizationNode(id=1, kind="root", name=ROOT))
		person = _person("candidate")
		db.add(person)
		db.commit()
		reason = squad_recommendation_failure_reason(db, person)
		assert reason.startswith("분대 없음")
		assert "추가된 분대가 없습니다" in reason
		assert "소속" not in reason


def test_squad_recommendations_are_deterministic_and_follow_partial_then_numeric_tree_order() -> None:
	with make_session() as db:
		root = OrganizationNode(id=1, kind="root", name=ROOT)
		db.add(root)
		# Node IDs intentionally oppose the explicit numeric tree order.
		for platoon_id, name, squad_id, capacity, members in [
			(20, "2소대", 2, 11, 0),
			(10, "1소대", 1, 11, 0),
			(30, "3소대", 3, 11, 8),
			(40, "4소대", 4, 14, 8),
		]:
			db.add(OrganizationNode(id=platoon_id, kind="platoon", name=name, parent_id=1))
			db.add(Squad(id=squad_id, name=f"{name} 1분대", category="동원지정"))
			db.add(OrganizationNode(
				id=platoon_id + 100, kind="squad", name="1분대", parent_id=platoon_id,
				squad_id=squad_id, planned_strength=capacity,
			))
			for index in range(members):
				db.add(_person(f"{squad_id}-member-{index}", squad_id=squad_id))
		person = _person("candidate")
		db.add(person)
		db.commit()

		first = recommend_squads_for_person(db, person.military_number)
		second = recommend_squads_for_person(db, person.military_number)
		assert [item["squad_id"] for item in first] == [3, 4, 1]
		assert [item["squad_id"] for item in second] == [3, 4, 1]
		assert [item["remaining_seats"] for item in first] == [3, 6, 11]
		assert [item["priority_label"] for item in first] == ["1순위", "2순위", "3순위"]


def test_squad_candidate_endpoint_order_matches_auto_fill_plan() -> None:
	with make_session() as db:
		_formation_tree(db, [1])
		for index, specialty in enumerate(["1111101", "1111102", "1111103", "1111104", "1111105"]):
			candidate = _person(f"candidate-{index}")
			candidate.specialty = specialty
			db.add(candidate)
		db.commit()

		response = squad_candidate_people(db, 1)
		planned = plan_vacancies(db, 1)["planned"]
		assert len(response["groups"]) == 1
		group = response["groups"][0]
		assert (group["category"], group["branch_group"], group["personnel_category"]) == ("동원지정", "육군", "병사")
		assert [item["priority"] for item in group["priorities"]] == [1, 2, 3]
		candidate_ids = [person["military_number"] for item in group["priorities"] for person in item["candidates"]]
		planned_ids = [person.military_number for person, _ in planned[:len(candidate_ids)]]
		assert len(candidate_ids) == 3
		assert candidate_ids == planned_ids


def test_scoped_auto_fill_uses_numeric_tree_order_not_node_ids() -> None:
	with make_session() as db:
		root = OrganizationNode(id=1, kind="root", name=ROOT)
		db.add(root)
		# Deliberately insert 2소대 first with lower node IDs.
		db.add_all([
			OrganizationNode(id=10, kind="platoon", name="2소대", parent_id=1),
			OrganizationNode(id=20, kind="platoon", name="1소대", parent_id=1),
			Squad(id=2, name="2분대", category="동원지정"),
			Squad(id=1, name="1분대", category="동원지정"),
			OrganizationNode(id=30, kind="squad", name="1분대", parent_id=10, squad_id=2, planned_strength=1),
			OrganizationNode(id=40, kind="squad", name="1분대", parent_id=20, squad_id=1, planned_strength=1),
			_person("first"), _person("second"),
		])
		db.commit()

		planned = plan_vacancies(db, 1)["planned"]
		assert [(person.military_number, squad_id) for person, squad_id in planned] == [
			("first", 1), ("second", 2),
		]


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
