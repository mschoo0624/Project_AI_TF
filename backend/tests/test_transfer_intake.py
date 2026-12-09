from datetime import date

from fastapi import HTTPException
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.api.transfers import confirm_transfer_intake, pending_assignment_review_warning, submit_transfer_intake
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
	("동원훈련Ⅱ형", [3], False),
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


def _formation_tree(db: Session, squad_ids: list[int], unit: str = "삼각동대") -> None:
	root = OrganizationNode(id=1, kind="root", name=unit)
	db.add(root)
	for index, squad_id in enumerate(squad_ids):
		platoon = OrganizationNode(
			id=10 + index, kind="platoon", name=f"{index + 1}소대", parent_id=root.id,
		)
		db.add(platoon)
		db.add(Squad(id=squad_id, name=f"{index + 1}분대"))
		db.add(OrganizationNode(
			id=100 + index, kind="squad", name=f"{index + 1}분대",
			parent_id=platoon.id, squad_id=squad_id, planned_strength=11,
		))
	db.flush()


def _person(
	military_number: str,
	*,
	unit: str = "삼각동대",
	position: str = "소총수",
	service_year: int = 2,
	squad_id: int | None = None,
) -> Person:
	return Person(
		military_number=military_number, name=military_number, unit=unit,
		branch="육군", rank="병장", service_year=service_year, position=position,
		mobilization_status="동원지정", status="active", squad_id=squad_id,
	)


@pytest.mark.parametrize(
	("case", "expected"),
	[
		("unit", "소속명 불일치"),
		("position", "직책 불일치"),
		("year", "연차 구간 불일치"),
		("year-7", "7년차 이상"),
		("full", "모두 만원"),
	],
)
def test_transfer_recommendation_failure_reports_the_blocking_rule(case: str, expected: str) -> None:
	with make_session() as db:
		_formation_tree(db, [1])
		person = _person(
			"candidate",
			unit="이전동대" if case == "unit" else "삼각동대",
			service_year=7 if case == "year-7" else 2,
		)
		db.add(person)
		if case in {"position", "year"}:
			db.add(_person(
				"member", position="보병" if case == "position" else "소총수",
				service_year=5 if case == "year" else 2, squad_id=1,
			))
		elif case == "full":
			for index in range(11):
				db.add(_person(f"member-{index}", squad_id=1))
		db.commit()
		reason = squad_recommendation_failure_reason(db, person)
		assert reason is not None and expected in reason
		assert recommend_squads_for_person(db, person.military_number) == []


def test_existing_unit_without_squads_reports_missing_squad_not_unit_mismatch() -> None:
	with make_session() as db:
		db.add(OrganizationNode(id=1, kind="root", name="삼각동대"))
		person = _person("candidate")
		db.add(person)
		db.commit()
		assert squad_recommendation_failure_reason(db, person) == "추가된 분대가 없습니다."


def test_squad_recommendations_are_deterministic_and_follow_partial_then_numeric_tree_order() -> None:
	with make_session() as db:
		root = OrganizationNode(id=1, kind="root", name="삼각동대")
		db.add(root)
		# Node IDs intentionally oppose the explicit numeric tree order.
		for platoon_id, name, squad_id, capacity, members in [
			(20, "2소대", 2, 11, 0),
			(10, "1소대", 1, 11, 0),
			(30, "3소대", 3, 11, 8),
			(40, "4소대", 4, 14, 8),
		]:
			db.add(OrganizationNode(id=platoon_id, kind="platoon", name=name, parent_id=1))
			db.add(Squad(id=squad_id, name=f"{name} 1분대"))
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
		candidate_ids = [person["military_number"] for person in response["groups"][0]["candidates"]]
		planned_ids = [person.military_number for person, _ in planned[:3]]
		assert candidate_ids == planned_ids


def test_scoped_auto_fill_uses_numeric_tree_order_not_node_ids() -> None:
	with make_session() as db:
		root = OrganizationNode(id=1, kind="root", name="삼각동대")
		db.add(root)
		# Deliberately insert 2소대 first with lower node IDs.
		db.add_all([
			OrganizationNode(id=10, kind="platoon", name="2소대", parent_id=1),
			OrganizationNode(id=20, kind="platoon", name="1소대", parent_id=1),
			Squad(id=2, name="2분대"),
			Squad(id=1, name="1분대"),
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
	db.add(Squad(id=1, name="육군 병사 1분대"))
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
	confirm_transfer_intake(transfer.id, db)

	carryover = db.scalars(select(TrainingCarryover).where(
		TrainingCarryover.person_id == payload.person.military_number,
		TrainingCarryover.origin_year == 1,
	)).one()
	round_state = db.scalars(select(TrainingRoundState).where(
		TrainingRoundState.person_id == payload.person.military_number,
		TrainingRoundState.training_type == "동원훈련Ⅱ형",
	)).one()
	current_result = db.scalars(select(TrainingYearResult).where(
		TrainingYearResult.person_id == payload.person.military_number,
		TrainingYearResult.service_year == 2,
		TrainingYearResult.training_type == "동원훈련Ⅰ형",
	)).one()
	assert carryover.current_round == 3
	assert round_state.current_round == 3
	assert current_result.unmet_hours == 0
	assert db.get(Person, payload.person.military_number).mobilization_status == "동원지정"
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
