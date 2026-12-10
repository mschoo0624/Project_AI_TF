from datetime import date

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app import models  # noqa: F401
from user.app.database import Base
from user.app.models.annual_status import AnnualStatus
from user.app.models.assignment import Assignment
from user.app.models.formation_designation import FormationDesignation
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.models.training_recalculation import TrainingCarryover, TrainingYearResult
from user.app.services.assignment import (
    confirm_assignment_selections, formation_group, recommend_squads_for_person,
    reconcile_assignment_eligibility,
)
from user.app.services.formation_year import formation_year_band
from user.app.services.formation_rollover import confirm_rollover, preview_rollover
from user.app.services.formation_designation import restore_on_release
from user.app.services.person_status import (
    assignment_blockers,
    assignment_exclusion_reason,
    operational_statuses,
)
from user.app.services.organization import assign_vacancies, formation_overview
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
    (7, "대위", None),
    (None, "병장", None),
])
def test_formation_year_band(year, rank, expected):
    assert formation_year_band(year, rank) == expected


@pytest.mark.parametrize("rank", ["병장", "중사", "대위"])
def test_band_eligibility_badges_and_manual_recommendations(db, rank):
    db.add_all([Squad(id=1, name="1"), Squad(id=2, name="2")])
    a = person(db, "a", 1, rank, 1)
    b = person(db, "b", 4, rank)
    c = person(db, "c", 5, rank)
    d = person(db, "d", 6, rank)
    e = person(db, "e", 7, rank)
    f = person(db, "f", 9, rank)
    db.commit()
    assert formation_group(a) == formation_group(b)
    assert formation_group(c) == formation_group(d) != formation_group(a)
    blocked = assignment_blockers(db, [a, b, c, d, e, f])
    assert assignment_exclusion_reason(blocked["e"]) == "7년차 이상"
    assert assignment_exclusion_reason(blocked["f"]) == "7년차 이상"
    assert "7년차 이상" in operational_statuses(db, [e])["e"]
    assert 1 not in [item["squad_id"] for item in recommend_squads_for_person(db, "c")]
    assert recommend_squads_for_person(db, "e") == []
    with pytest.raises(ValueError, match="year bands"):
        confirm_assignment_selections(db, [("c", 1)])
    assert db.get(Person, "c").squad_id is None


@pytest.mark.parametrize("rank", ["중사", "대위"])
@pytest.mark.parametrize("year", [5, 6])
def test_cadre_designation_training_type_and_hours(rank, year):
    assert training_plan(year, "동원지정", "육군", rank, "소총수") == [
        {"name": "동원훈련Ⅰ형", "hours": 28}
    ]


@pytest.mark.parametrize("rank", ["중사", "대위"])
@pytest.mark.parametrize("year", [5, 6])
def test_cadre_assignment_recalculates_training_without_rewriting_carryover(db, rank, year):
    db.add(Squad(id=1, name="1"))
    person(db, "cadre", year, rank)
    carryover = TrainingCarryover(person_id="cadre", origin_year=1, training_type="동원훈련Ⅱ형",
                                 origin_round=1, original_hours=12, remaining_hours=8, status="open")
    db.add(carryover)
    db.commit()
    before = (carryover.id, carryover.original_hours, carryover.remaining_hours, carryover.status)
    confirm_assignment_selections(db, [("cadre", 1)])
    current = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == "cadre", TrainingYearResult.service_year == year,
        TrainingYearResult.training_type == "동원훈련Ⅰ형",
    )).one()
    assert current.required_hours == 28
    assert (carryover.id, carryover.original_hours, carryover.remaining_hours, carryover.status) == before


def test_scoped_fill_claims_empty_squads_by_band_and_counts_seven_plus(db):
    root = OrganizationNode(kind="root", name="test")
    db.add_all([root, Squad(id=1, name="1"), Squad(id=2, name="2")])
    db.flush()
    db.add_all([OrganizationNode(parent_id=root.id, kind="squad", name=str(squad_id),
                                 squad_id=squad_id, planned_strength=11) for squad_id in (1, 2)])
    for year in (4, 5):
        for index in range(11):
            person(db, f"{year}-{index:02}", year)
    person(db, "seven", 7)
    db.commit()
    overview = formation_overview(db, root.id)
    assert overview["excluded_by_reason"]["7년차 이상"] == 1
    result = assign_vacancies(db, root.id)
    assert result["total_assigned"] == 22
    assert result["excluded_by_reason"]["7년차 이상"] == 1
    for squad_id in (1, 2):
        members = list(db.scalars(select(Person).where(Person.squad_id == squad_id)))
        assert len(members) == 11
        assert len({formation_group(row) for row in members}) == 1


def test_rollover_preview_and_approval_release_only_changed_members(db):
    db.add(Squad(id=1, name="1"))
    changed = person(db, "changes-band", 4, squad_id=1, discharge_date=date(2021, 1, 1))
    changed.mobilization_status = "동원지정"
    db.add_all([
        FormationDesignation(person_id="changes-band", service_year=4, previous_status="동원미지정",
                             previous_annual_status="동원미지정", previous_annual_exists=True, changed=True),
        AnnualStatus(person_id="changes-band", service_year=5, mobilization_status="동원지정"),
    ])
    person(db, "stays", 3, squad_id=1, discharge_date=date(2022, 1, 1))
    person(db, "becomes-seven", 6, discharge_date=date(2019, 1, 1))
    db.add_all([Assignment(person_id=number, squad_id=1, assigned_date=date(2025, 1, 1), status="assigned")
                for number in ("changes-band", "stays")])
    db.commit()
    today = date(2026, 1, 1)

    preview = preview_rollover(db, today)
    assert {row["military_number"] for row in preview["changes"]} == {"changes-band", "stays", "becomes-seven"}
    assert [row["military_number"] for row in preview["releases"]] == ["changes-band"]
    assert db.get(Person, "changes-band").service_year == 4
    assert db.get(Person, "changes-band").squad_id == 1

    result = confirm_rollover(db, preview["preview_id"], None, "tester", today)
    assert result == {"changed": 3, "released": 1}
    assert db.get(Person, "changes-band").squad_id is None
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


def test_release_after_rollover_does_not_restore_old_year_snapshot_over_new_year(db):
    row = person(db, "manual", 5)
    row.mobilization_status = "동원지정"
    db.add_all([
        AnnualStatus(person_id="manual", service_year=5, mobilization_status="동원지정"),
        FormationDesignation(person_id="manual", service_year=4, previous_status="동원미지정",
                             previous_annual_status="동원미지정", previous_annual_exists=True, changed=True),
    ])
    db.commit()
    restore_on_release(db, row, 1)
    assert row.mobilization_status == "동원미지정"
    assert db.get(AnnualStatus, ("manual", 5)).mobilization_status == "동원지정"


def test_reconciliation_defers_year_based_releases_for_review(db):
    db.add(Squad(id=1, name="1"))
    person(db, "early", 4, squad_id=1)
    person(db, "late", 5, squad_id=1)
    person(db, "seven", 7, squad_id=1)
    db.commit()
    result = reconcile_assignment_eligibility(db)
    assert result["released"] == []
    preview = preview_rollover(db)
    assert [row["military_number"] for row in preview["releases"]] == ["seven"]
    assert len(preview["mixed_squads"]) == 1
