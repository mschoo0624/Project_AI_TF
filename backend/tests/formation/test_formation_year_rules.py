from datetime import date

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.tests.support.formation import attach_squads
from user.app import models  # noqa: F401
from user.app.database import Base
from user.app.models.annual_status import AnnualStatus
from user.app.models.assignment import Assignment
from user.app.models.formation_designation import FormationDesignation
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.models.training_recalculation import TrainingCarryover, TrainingYearResult
from user.app.services.assignment import (
    confirm_assignment_selections, recommend_squads_for_person, reconcile_assignment_eligibility,
)
from user.app.services.formation_year import formation_year_band
from user.app.services.formation_rollover import confirm_rollover, preview_rollover
from user.app.services.formation_rules import person_categories
from user.app.services.person_status import assignment_blockers, assignment_exclusion_reason, operational_statuses
from user.app.services.organization import confirm_formation_preview, formation_overview
from user.app.services.training import training_plan
from user.app.services.training_recalculation import recalculate_person


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def person(db, number, year, rank="병장", squad_id=None, discharge_date=None):
    row = Person(military_number=number, name=number, branch="육군", rank=rank,
                 unit="test", service_year=year, position="소총수",
                 mobilization_status="동원미지정", status="active", squad_id=squad_id,
                 discharge_date=discharge_date)
    db.add(row)
    return row


@pytest.mark.parametrize(("year", "rank", "expected"), [
    (4, "병장", "1~4년차"),
    (5, "중사", "5~6년차"),
    (7, "대위", "7~8년차"),
    (None, "병장", None),
])
def test_formation_year_band(year, rank, expected):
    assert formation_year_band(year, rank) == expected


@pytest.mark.parametrize("rank", ["병장", "중사", "대위"])
def test_category_eligibility_badges_and_manual_recommendations(db, rank):
    db.add_all([Squad(id=1, name="1"), Squad(id=2, name="2"), Squad(id=3, name="3")])
    db.flush()
    attach_squads(db, {1: "동원미지정", 2: "5~6년차", 3: "7~8년차"}, root_name="test")
    a = person(db, "a", 1, rank, 1)
    b = person(db, "b", 4, rank)
    c = person(db, "c", 5, rank)
    d = person(db, "d", 6, rank)
    e = person(db, "e", 7, rank)
    f = person(db, "f", 9, rank)
    db.commit()
    cadre = rank != "병장"
    categories = person_categories(db, [a, b, c, d, e, f])
    assert categories["a"] == categories["b"] == "동원미지정"
    assert categories["c"] == categories["d"] == ("동원미지정" if cadre else "5~6년차")
    assert categories["e"] == "7~8년차"
    assert categories["f"] is None
    blocked = assignment_blockers(db, [a, b, c, d, e, f])
    assert "e" not in blocked
    assert assignment_exclusion_reason(blocked["f"]) == "9년차 이상"
    assert "9년차 이상" in operational_statuses(db, [f])["f"]
    assert [item["squad_id"] for item in recommend_squads_for_person(db, "c")] == ([1] if cadre else [2])
    assert [item["squad_id"] for item in recommend_squads_for_person(db, "e")] == [3]
    assert recommend_squads_for_person(db, "f") == []
    with pytest.raises(ValueError, match="분대 구분 불일치"):
        confirm_assignment_selections(db, [("c", 2 if cadre else 1)])
    assert db.get(Person, "c").squad_id is None


@pytest.mark.parametrize("rank", ["중사", "대위"])
@pytest.mark.parametrize("year", [5, 6])
def test_cadre_designation_training_type_and_hours(rank, year):
    assert training_plan(year, "동원지정", "육군", rank, "소총수") == [
        {"name": "동원훈련Ⅰ형", "hours": 28}
    ]


@pytest.mark.parametrize("rank", ["중사", "대위"])
@pytest.mark.parametrize("year", [5, 6])
def test_cadre_assignment_keeps_designation_training_and_carryover(db, rank, year):
    db.add(Squad(id=1, name="1"))
    db.flush()
    attach_squads(db, {1: "동원미지정"}, root_name="test")
    person(db, "cadre", year, rank)
    carryover = TrainingCarryover(person_id="cadre", origin_year=1, training_type="동원훈련Ⅱ형",
                                 origin_round=1, original_hours=12, remaining_hours=8, status="open")
    db.add(carryover)
    db.commit()

    def year_results():
        return sorted((row.service_year, row.training_type, row.required_hours)
                      for row in db.scalars(select(TrainingYearResult)))

    before = (carryover.id, carryover.original_hours, carryover.remaining_hours, carryover.status)
    results_before = year_results()
    confirm_assignment_selections(db, [("cadre", 1)])
    assert db.get(Person, "cadre").squad_id == 1
    assert db.get(Person, "cadre").mobilization_status == "동원미지정"
    assert year_results() == results_before
    assert (carryover.id, carryover.original_hours, carryover.remaining_hours, carryover.status) == before


def test_scoped_fill_claims_squads_by_category_and_excludes_nine_plus(db):
    db.add_all([Squad(id=1, name="1"), Squad(id=2, name="2"), Squad(id=3, name="3")])
    db.flush()
    root = attach_squads(db, {1: "동원미지정", 2: "5~6년차", 3: "7~8년차"},
                         root_name="test", capacity=11, platoon=None)
    for year in (4, 5):
        for index in range(11):
            person(db, f"{year}-{index:02}", year)
    person(db, "seven", 7)
    person(db, "nine", 9)
    db.commit()
    overview = formation_overview(db, root.id)
    assert overview["excluded_by_reason"] == {"9년차 이상": 1}
    result = confirm_formation_preview(db, root.id, overview["snapshot_id"], None, "tester")
    assert result["total_assigned"] == 23
    assert db.get(Person, "seven").squad_id == 3
    assert db.get(Person, "nine").squad_id is None
    for squad_id, year in ((1, 4), (2, 5)):
        members = list(db.scalars(select(Person).where(Person.squad_id == squad_id)))
        assert len(members) == 11
        assert {row.service_year for row in members} == {year}


def test_rollover_preview_and_approval_release_only_changed_members(db):
    db.add_all([Squad(id=1, name="1", category="동원지정"), Squad(id=2, name="2", category="7~8년차")])
    changed = person(db, "changes-band", 4, squad_id=1, discharge_date=date(2021, 1, 1))
    changed.mobilization_status = "동원지정"
    db.add_all([
        FormationDesignation(person_id="changes-band", service_year=4, previous_status="동원미지정",
                             previous_annual_status="동원미지정", previous_annual_exists=True, changed=True),
        AnnualStatus(person_id="changes-band", service_year=5, mobilization_status="동원지정"),
    ])
    stays = person(db, "stays", 3, squad_id=1, discharge_date=date(2022, 1, 1))
    stays.mobilization_status = "동원지정"
    person(db, "becomes-seven", 6, discharge_date=date(2019, 1, 1))
    person(db, "becomes-nine", 8, squad_id=2, discharge_date=date(2017, 1, 1))
    db.add_all([Assignment(person_id=number, squad_id=squad_id, assigned_date=date(2025, 1, 1), status="assigned")
                for number, squad_id in (("changes-band", 1), ("stays", 1), ("becomes-nine", 2))])
    db.commit()
    today = date(2026, 1, 1)

    preview = preview_rollover(db, today)
    assert {row["military_number"] for row in preview["changes"]} == {
        "changes-band", "stays", "becomes-seven", "becomes-nine"}
    rows = {row["military_number"]: row for row in preview["changes"]}
    assert {key: rows["changes-band"][key] for key in (
        "old_year", "new_year", "old_category", "new_category", "new_squad_family")} == {
        "old_year": 4, "new_year": 5, "old_category": "동원지정", "new_category": "5~6년차",
        "new_squad_family": "5~6년차"}
    assert rows["becomes-seven"]["new_category"] == "7~8년차"
    assert {row["military_number"]: row["reason"] for row in preview["releases"]} == {
        "becomes-nine": "9년차 이상",
        "changes-band": "분대 구분 변경 (동원지정 → 5~6년차)",
    }
    assert db.get(Person, "changes-band").service_year == 4
    assert db.get(Person, "changes-band").squad_id == 1

    result = confirm_rollover(db, preview["preview_id"], None, "tester", today)
    assert result == {"changed": 4, "released": 2}
    assert db.get(Person, "changes-band").squad_id is None
    assert db.get(Person, "becomes-nine").squad_id is None
    assert db.get(Person, "changes-band").mobilization_status == "동원지정"
    assert db.get(AnnualStatus, ("changes-band", 5)).mobilization_status == "동원지정"
    assert db.get(Person, "stays").squad_id == 1
    assert db.get(Person, "becomes-seven").service_year == 7


def test_pending_rollover_never_updates_during_training_recalculation(db):
    row = person(db, "pending", 4, discharge_date=date(2021, 1, 1))
    db.commit()
    with pytest.raises(ValueError, match="연차 변경 검토"):
        recalculate_person(db, "pending", today=date(2026, 1, 1))
    assert row.service_year == 4


def test_rollover_rejects_stale_preview(db):
    row = person(db, "pending", 4, discharge_date=date(2021, 1, 1))
    db.commit()
    preview = preview_rollover(db, date(2026, 1, 1))
    row.position = "통신병"
    db.commit()
    with pytest.raises(ValueError, match="다시 미리보기"):
        confirm_rollover(db, preview["preview_id"], None, "tester", date(2026, 1, 1))
    assert db.get(Person, "pending").service_year == 4


def test_reconciliation_defers_year_and_category_releases_for_review(db):
    db.add(Squad(id=1, name="1", category="동원미지정"))
    person(db, "early", 4, squad_id=1)
    person(db, "late", 5, squad_id=1)
    person(db, "nine", 9, squad_id=1)
    db.commit()
    today = date(2026, 6, 1)
    result = reconcile_assignment_eligibility(db, today=today)
    assert result["released"] == []
    preview = preview_rollover(db, today)
    assert preview["changes"] == []
    assert {row["military_number"]: row["reason"] for row in preview["releases"]} == {
        "late": "분대 구분 변경 (동원미지정 → 5~6년차)",
        "nine": "9년차 이상",
    }
