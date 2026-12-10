"""Formation recommendation eligibility and stable tree ordering."""

import pytest
from sqlalchemy.orm import Session
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.services.assignment import (
	recommend_squads_for_person,
	squad_candidate_people,
	squad_recommendation_failure_reason,
)
from user.app.services.organization import plan_vacancies
from backend.tests.support.database import make_session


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
