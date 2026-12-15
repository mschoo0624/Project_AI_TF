"""Formation recommendation eligibility and stable tree ordering."""
import pytest
from backend.tests.support.formation import ROOT
from user.app.models.organization import OrganizationNode
from user.app.models.squad import Squad
from user.app.services.assignment import recommend_squads_for_person, squad_candidate_people, squad_recommendation_failure_reason
from user.app.services.organization import plan_vacancies
from backend.tests.support.database import make_session
from backend.tests.support.formation import _formation_tree, _person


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
		assert [item["priority"] for item in group["priorities"]] == [1, 2, 3, 4]
		assert [item["label"] for item in group["priorities"]] == ["1순위", "2순위", "3순위", "기타"]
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
