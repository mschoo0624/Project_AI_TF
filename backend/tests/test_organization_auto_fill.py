import unicodedata

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from user.app import models
from user.app.models.annual_status import AnnualStatus
from user.app.models.education import Education
from user.app.models.formation_designation import FormationDesignation
from user.app.models.formation_history_status import FormationHistoryStatus
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.models.training_recalculation import (
    TrainingCarryover,
    TrainingCarryoverResolution,
    TrainingYearResult,
)
from user.app.services.organization import confirm_formation_preview, formation_overview, release_members
from user.app.services.training import training_plan, target_training_hours


@pytest.fixture
def db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'formation.db'}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    models.Person.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def add_formation(db, root_name="삼각동대", capacity=11, category="동원미지정"):
    root = OrganizationNode(kind="root", name=root_name)
    db.add(root)
    db.flush()
    platoon = OrganizationNode(kind="platoon", name="1소대", parent_id=root.id)
    db.add(platoon)
    db.flush()
    squad = Squad(name="1분대", category=category)
    db.add(squad)
    db.flush()
    squad_node = OrganizationNode(
        kind="squad",
        name=squad.name,
        parent_id=platoon.id,
        squad_id=squad.id,
        planned_strength=capacity,
    )
    db.add(squad_node)
    db.flush()
    return root, platoon, squad, squad_node


def add_person(db, military_number, unit, *, mobilization_status="동원미지정", service_year=1):
    person = Person(
        military_number=military_number,
        name=military_number,
        unit=unit,
        branch="육군",
        rank="병장",
        position="소총수",
        service_year=service_year,
        status="active",
        mobilization_status=mobilization_status,
    )
    db.add(person)
    db.flush()
    return person


def auto_fill(db, node_id):
    preview = formation_overview(db, node_id)
    return preview, confirm_formation_preview(db, node_id, preview["snapshot_id"], None, "test")


def test_auto_fill_uses_root_unit_exact_match_after_trim_and_nfc(db):
    root_name = "삼각동대"
    _, _, squad, squad_node = add_formation(db, root_name, capacity=3)
    other_root = OrganizationNode(kind="root", name="가상동대A")
    db.add(other_root)
    db.flush()

    root_name_nfd = unicodedata.normalize("NFD", root_name)
    people = [
        add_person(db, "exact", root_name),
        add_person(db, "internal-space", "삼각 동대"),
        add_person(db, "trailing-space", f"{root_name}  "),
        add_person(db, "unicode-equivalent", root_name_nfd),
        add_person(db, "blank", " \t"),
        add_person(db, "other-unit", other_root.name),
    ]
    near_miss_units = [
        "가삼각동대",
        "삼각동대A",
        "삼각동태",
        "삼각동대1",
        "삼각동대\u200b",
    ]
    people.extend(
        add_person(db, f"near-miss-{index}", unit)
        for index, unit in enumerate(near_miss_units, start=1)
    )
    db.commit()

    preview, result = auto_fill(db, squad_node.id)

    assigned_ids = set(db.scalars(
        select(Person.military_number).where(Person.squad_id == squad.id)
    ))
    assert assigned_ids == {"exact", "trailing-space", "unicode-equivalent"}
    assert result["total_assigned"] == 3
    assert preview["counts"]["eligible_candidates"] == 3
    assert preview["counts"]["excluded_candidates"] == 8
    assert preview["excluded_by_reason"] == {"소속 불일치": 8}
    assert result["total_shortfall"] == 0
    assert preview["unplaced_by_reason"] == {}
    assert all(person.squad_id is None for person in people if person.military_number in {
        "internal-space", "blank", "other-unit",
        *(f"near-miss-{index}" for index in range(1, 6)),
    })


def test_auto_fill_excludes_conflicting_designation_and_counts_reason(db):
    _, _, _, squad_node = add_formation(db, capacity=1)
    person = add_person(db, "conflict", "삼각동대", mobilization_status="동원지정")
    db.add(AnnualStatus(
        person_id=person.military_number,
        service_year=1,
        mobilization_status="동원미지정",
    ))
    db.commit()

    preview = formation_overview(db, squad_node.id)

    assert preview["assignments"] == []
    assert preview["excluded_by_reason"] == {"동원 상태 확인 필요": 1}
    assert preview["counts"]["excluded_candidates"] == 1
    assert preview["total_shortfall"] == 1
    with pytest.raises(ValueError):
        confirm_formation_preview(db, squad_node.id, preview["snapshot_id"], None, "test")
    assert db.get(Person, "conflict").squad_id is None


def test_assignment_and_release_never_change_designation(db):
    _, _, squad, squad_node = add_formation(db, capacity=2)
    person = add_person(db, "keep", "삼각동대")
    annual = AnnualStatus(person_id="keep", service_year=1, mobilization_status="동원미지정")
    db.add(annual)
    db.commit()

    _, result = auto_fill(db, squad_node.id)

    assert result["total_assigned"] == 1
    assert person.squad_id == squad.id
    assert (person.mobilization_status, annual.mobilization_status) == ("동원미지정", "동원미지정")
    assert db.get(FormationDesignation, "keep") is None

    assert release_members(db, squad_node.id, "keep") == {"released_count": 1}
    assert person.squad_id is None
    assert (person.mobilization_status, annual.mobilization_status) == ("동원미지정", "동원미지정")
    assert db.get(FormationDesignation, "keep") is None


def test_formation_confirm_preserves_past_results_and_carryover(db):
    _, _, squad, squad_node = add_formation(db)
    person = add_person(db, "history", "삼각동대", service_year=2)
    db.add_all([
        AnnualStatus(person_id=person.military_number, service_year=1, mobilization_status="동원미지정"),
        AnnualStatus(person_id=person.military_number, service_year=2, mobilization_status="동원미지정"),
    ])
    past_result = TrainingYearResult(
        person_id=person.military_number,
        service_year=1,
        training_type="기본훈련",
        required_hours=8,
        unmet_hours=4,
    )
    education = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2025,
        training_type="기본훈련",
        training_hours=4,
        attendance_status="completed",
        confirmed_by="test",
    )
    db.add_all([past_result, education])
    db.flush()
    carryover = TrainingCarryover(
        person_id=person.military_number,
        origin_year=1,
        training_type="기본훈련",
        original_hours=8,
        remaining_hours=4,
    )
    db.add(carryover)
    db.flush()
    resolution = TrainingCarryoverResolution(
        carryover_id=carryover.id,
        education_id=education.id,
        hours=4,
    )
    db.add(resolution)
    db.commit()

    def annual_rows():
        return sorted((row.service_year, row.mobilization_status) for row in db.scalars(
            select(AnnualStatus).where(AnnualStatus.person_id == person.military_number)))

    def year_results():
        return sorted((row.service_year, row.training_type, row.required_hours, row.unmet_hours)
                      for row in db.scalars(select(TrainingYearResult)))

    past_result_before = (past_result.required_hours, past_result.unmet_hours)
    carryover_before = (carryover.original_hours, carryover.remaining_hours, carryover.status)
    resolution_before = (resolution.education_id, resolution.hours)
    annual_before = annual_rows()
    results_before = year_results()

    _, result = auto_fill(db, squad_node.id)

    assert result["total_assigned"] == 1
    assert db.get(Person, "history").squad_id == squad.id
    assert (past_result.required_hours, past_result.unmet_hours) == past_result_before
    assert (carryover.original_hours, carryover.remaining_hours, carryover.status) == carryover_before
    assert (resolution.education_id, resolution.hours) == resolution_before
    assert annual_rows() == annual_before
    assert year_results() == results_before
    assert db.get(FormationHistoryStatus, (person.military_number, 1)) is None


@pytest.mark.parametrize("service_year", [5, 6])
def test_designating_soldier_year_five_or_six_keeps_basic_and_operational_training(service_year):
    before = training_plan(service_year, "동원미지정", "육군", "병장", "소총수")
    after = training_plan(service_year, "동원지정", "육군", "병장", "소총수")

    assert before == after == [
        {"name": "기본훈련", "hours": 8},
        {"name": "작계훈련(전·후반기)", "hours": 12},
    ]
    assert target_training_hours(service_year, "동원지정", "육군", "병장", "소총수") == 20
