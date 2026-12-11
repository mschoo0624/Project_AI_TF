"""Squad categories, the shared placement rules and what formation must never change."""
from datetime import date
import unicodedata

import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.tests.support.formation import ROOT, add_squads
from user.app.database import Base
from user.app.models.annual_status import AnnualStatus
from user.app.models.audit_log import AuditLog
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.models.training_recalculation import TrainingCarryover
from user.app.services.assignment import confirm_assignment_selections, recommend_squads_for
from user.app.services.formation_rollover import preview_rollover
from user.app.services.formation_rules import (
    PlacementContext, rank_candidate, rank_people, resolve_cadre_priority, squad_category_for,
    validate_cadre_priority,
)
from user.app.services.organization import (
    FormationPreviewChanged, confirm_formation_preview, formation_overview, plan_vacancies,
    release_members, validate_formation_plan,
)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def _person(db, number, *, rank="병장", year=2, designation="동원지정", position="행정병",
            branch="육군", unit=ROOT, squad_id=None, status="active", license_class=None):
    person = Person(
        military_number=number, name=number, branch=branch, rank=rank, position=position,
        specialty="3111101", service_year=year, status=status, mobilization_status=designation,
        squad_id=squad_id, unit=unit, driver_license_class=license_class,
    )
    db.add(person)
    db.flush()
    return person


def _root(db):
    return db.scalars(select(OrganizationNode).where(OrganizationNode.kind == "root")).one()


@pytest.mark.parametrize(("rank", "year", "stored", "current", "category", "problem"), [
    ("병장", 3, "동원지정", None, "동원지정", None),
    ("병장", 3, "동원미지정", "동원미지정", "동원미지정", None),
    ("병장", 5, "동원지정", None, "5~6년차", None),
    ("병장", 7, None, None, "7~8년차", None),
    ("병장", 8, "동원미지정", None, "7~8년차", None),
    ("병장", 9, "동원지정", None, None, "9년차 이상"),
    ("중사", 5, "동원지정", None, "동원지정", None),
    ("중사", 7, "동원지정", None, "7~8년차", None),
    ("대위", 9, None, None, None, "9년차 이상"),
    ("병장", 2, None, None, None, "동원 구분 미등록"),
    ("병장", 2, "동원지정", "동원미지정", None, None),
])
def test_category_comes_from_year_and_designation(rank, year, stored, current, category, problem):
    result = squad_category_for(rank, year, stored, current)
    assert (result.category, result.problem) == (category, problem)


def test_seven_and_eight_years_assignable_nine_excluded(db):
    squads = add_squads(db, {"병 7~8": "7~8년차", "간부 7~8": "7~8년차"})
    for number, rank, year in [("s7", "병장", 7), ("s8", "병장", 8), ("s9", "병장", 9),
                               ("c8", "중사", 8), ("c9", "대위", 9)]:
        _person(db, number, rank=rank, year=year)
    db.commit()

    confirm_assignment_selections(db, [("s7", squads["병 7~8"].id), ("s8", squads["병 7~8"].id),
                                       ("c8", squads["간부 7~8"].id)])
    for number in ("s9", "c9"):
        with pytest.raises(ValueError, match="9년차 이상"):
            confirm_assignment_selections(db, [(number, squads["병 7~8"].id)])

    overview = formation_overview(db, _root(db).id)
    assert overview["excluded_by_reason"] == {"9년차 이상": 2}
    assert {db.get(Person, n).squad_id for n in ("s7", "s8")} == {squads["병 7~8"].id}


def test_category_mismatch_is_rejected_on_every_path(db):
    squads = add_squads(db, {"지정": "동원지정", "미지정": "동원미지정"})
    person = _person(db, "u1", designation="동원미지정")
    db.commit()
    designated, undesignated = squads["지정"].id, squads["미지정"].id

    with pytest.raises(ValueError, match="분대 구분 불일치"):
        confirm_assignment_selections(db, [("u1", designated)])
    assert [row["squad_id"] for row in recommend_squads_for(db, person)] == [undesignated]

    result = validate_formation_plan(db, _root(db).id, [("u1", designated)], "u1")
    assert result["valid"] is False
    assert result["errors"][0]["reason"].startswith("분대 구분 불일치")
    assert result["targets"]["valid_squad_ids"] == [undesignated]
    assert result["targets"]["invalid"][str(designated)].startswith("분대 구분 불일치")
    planned = plan_vacancies(db, _root(db).id)["planned"]
    assert [(person.military_number, squad_id) for person, squad_id in planned] == [("u1", undesignated)]


def test_positions_mix_but_branch_group_and_personnel_category_must_match(db):
    squads = add_squads(db, {"육군": "동원지정", "해군": "동원지정"})
    _person(db, "army-clerk", squad_id=squads["육군"].id)
    _person(db, "navy", branch="해군", squad_id=squads["해군"].id)
    _person(db, "army-driver", position="운전병")
    _person(db, "marine", branch="해병대")
    _person(db, "navy-for-army", branch="해군")
    _person(db, "nco", rank="하사")
    db.commit()

    confirm_assignment_selections(db, [("army-driver", squads["육군"].id), ("marine", squads["해군"].id)])
    with pytest.raises(ValueError, match="군별 불일치"):
        confirm_assignment_selections(db, [("navy-for-army", squads["육군"].id)])
    with pytest.raises(ValueError, match="인원 구분 불일치"):
        confirm_assignment_selections(db, [("nco", squads["육군"].id)])


def test_unit_must_equal_root_after_trim_and_normalization(db):
    squads = add_squads(db, {"1분대": "동원지정"})
    _person(db, "spaced", unit="삼각 동대")
    _person(db, "padded", unit=f"  {ROOT} ")
    _person(db, "decomposed", unit=unicodedata.normalize("NFD", ROOT))
    _person(db, "missing", unit=None)
    db.commit()

    for number in ("spaced", "missing"):
        with pytest.raises(ValueError, match="소속 불일치"):
            confirm_assignment_selections(db, [(number, squads["1분대"].id)])
    overview = formation_overview(db, _root(db).id)
    assert overview["excluded_by_reason"] == {"소속 불일치": 2}
    assert {row["military_number"] for row in overview["assignments"]} == {"padded", "decomposed"}


def test_vacancies_count_places_and_reasons_are_counted(db):
    squads = add_squads(db, {"1분대": "동원지정", "2분대": "동원지정"}, capacity=3)
    _person(db, "member", squad_id=squads["1분대"].id)
    _person(db, "a")
    _person(db, "hold", status="hold")
    _person(db, "zero", year=0)
    db.commit()

    counts = formation_overview(db, _root(db).id)
    assert counts["counts"]["vacancies_before"] == 5
    assert counts["counts"]["expected_assignments"] == 1
    assert counts["counts"]["vacancies"] == 4
    assert counts["excluded_by_reason"] == {"보류": 1, "0년차": 1}


def _formation_state(db):
    tables = ["annual_status", "training_carryover", "training_carryover_resolution",
              "training_year_result", "training_round_state", "formation_history_status", "education"]
    state = {table: sorted(map(tuple, db.execute(text(f"SELECT * FROM {table}")).all()), key=repr)
             for table in tables}
    state["person"] = sorted(db.execute(select(
        Person.military_number, Person.mobilization_status, Person.service_year,
    )).all())
    return state


def test_formation_never_changes_designation_training_or_history(db):
    squads = add_squads(db, {"지정": "동원지정", "미지정": "동원미지정"})
    _person(db, "d1")
    _person(db, "u1", designation="동원미지정")
    _person(db, "u2", designation="동원미지정")
    db.add_all([
        AnnualStatus(person_id="d1", service_year=2, mobilization_status="동원지정"),
        AnnualStatus(person_id="u1", service_year=2, mobilization_status="동원미지정"),
        TrainingCarryover(person_id="u1", origin_year=2025, training_type="동원훈련Ⅱ형",
                          original_hours=8, remaining_hours=8),
    ])
    db.commit()
    before = _formation_state(db)
    root = _root(db).id

    preview = formation_overview(db, root)
    assert _formation_state(db) == before
    confirm_formation_preview(db, root, preview["snapshot_id"], None, "tester")
    assert db.get(Person, "u1").squad_id == squads["미지정"].id
    release_members(db, root, person_ids=["d1", "u1", "u2"])
    confirm_assignment_selections(db, [("u1", squads["미지정"].id)])
    release_members(db, root, person_id="u1")
    assert _formation_state(db) == before


def test_stale_preview_is_rejected_and_confirm_rolls_back(db):
    squads = add_squads(db, {"지정": "동원지정", "미지정": "동원미지정"})
    _person(db, "d1")
    _person(db, "d2")
    _person(db, "u1", designation="동원미지정")
    db.commit()
    root = _root(db).id
    audits = db.query(AuditLog).count()

    preview = formation_overview(db, root)
    db.get(Person, "d2").status = "inactive"
    db.commit()
    with pytest.raises(FormationPreviewChanged):
        confirm_formation_preview(db, root, preview["snapshot_id"], None, "tester")

    preview = formation_overview(db, root)
    with pytest.raises(ValueError, match="분대 구분 불일치"):
        confirm_formation_preview(db, root, preview["snapshot_id"], None, "tester",
                                  placements=[("d1", squads["지정"].id), ("u1", squads["지정"].id)])
    assert db.scalars(select(Person.military_number).where(Person.squad_id.is_not(None))).all() == []
    assert db.query(AuditLog).count() == audits


def test_drag_swap_is_validated_and_edited_plan_is_applied(db):
    squads = add_squads(db, {"1분대": "동원지정", "2분대": "동원지정", "3분대": "동원미지정"}, capacity=1)
    _person(db, "d1", position="보병", year=4)
    _person(db, "d2", position="보병", year=3)
    _person(db, "u1", designation="동원미지정")
    db.commit()
    root = _root(db).id
    first, second, third = squads["1분대"].id, squads["2분대"].id, squads["3분대"].id

    preview = formation_overview(db, root)
    planned = {row["military_number"]: row["squad_id"] for row in preview["assignments"]}
    assert planned == {"d1": first, "d2": second, "u1": third}

    bad = validate_formation_plan(db, root, [("d1", third), ("u1", first), ("d2", second)])
    assert bad["valid"] is False
    assert {error["military_number"] for error in bad["errors"]} == {"d1", "u1"}

    swapped = [("d1", second), ("d2", first), ("u1", third)]
    assert validate_formation_plan(db, root, swapped)["valid"] is True
    result = confirm_formation_preview(db, root, preview["snapshot_id"], None, "tester", placements=swapped)
    assert result["new_assignments"] == 3
    assert (db.get(Person, "d1").squad_id, db.get(Person, "d2").squad_id) == (second, first)


def test_focus_squad_lists_only_people_assignable_under_the_edited_plan(db):
    squads = add_squads(db, {"지정": "동원지정", "미지정": "동원미지정"}, capacity=2)
    designated, undesignated = squads["지정"].id, squads["미지정"].id
    _person(db, "seated", position="보병", year=4)
    _person(db, "fits", position="소총수", year=3)
    _person(db, "navy", branch="해군", position="소총수", year=2)
    _person(db, "wrong-category", designation="동원미지정")
    _person(db, "blocked", status="inactive")
    db.commit()
    root = _root(db).id

    result = validate_formation_plan(db, root, [("seated", designated)], focus_squad=designated)
    pool = result["squad_pool"]
    assert pool["squad_id"] == designated and pool["remaining_seats"] == 1
    # seated is already placed; 해군 clashes with the 육군 member so it may only replace them;
    # 미지정/비활성 never qualify.
    rows = {row["military_number"]: row for row in pool["assignable"]}
    assert list(rows) == ["fits", "navy"]
    assert (rows["fits"]["vacancy_ok"], rows["fits"]["substitutes_for"]) == (True, ["seated"])
    assert (rows["navy"]["vacancy_ok"], rows["navy"]["substitutes_for"]) == (False, ["seated"])
    assert pool["blocked_by_reason"] == {"분대 구분 불일치": 1}

    empty = validate_formation_plan(db, root, [], focus_squad=designated)["squad_pool"]
    assert {row["military_number"] for row in empty["assignable"]} == {"seated", "fits", "navy"}

    other = validate_formation_plan(db, root, [("seated", designated)], focus_squad=undesignated)
    assert [row["military_number"] for row in other["squad_pool"]["assignable"]] == ["wrong-category"]

    with pytest.raises(ValueError, match="분대"):
        validate_formation_plan(db, root, [], focus_squad=999)


def test_target_order_is_shared_and_numeric_not_by_id(db):
    # Created in reverse so node and squad IDs disagree with the numeric order.
    squads = add_squads(db, {"10분대": "동원지정", "2분대": "동원지정", "1분대": "동원지정"}, capacity=3)
    _person(db, "member", squad_id=squads["2분대"].id)
    person = _person(db, "new")
    db.commit()

    context = PlacementContext.load(db, [person])
    expected = [squads[name].id for name in ("2분대", "1분대", "10분대")]
    assert [target.squad.squad_id for target in context.ordered_targets(person)] == expected
    assert [row["squad_id"] for row in recommend_squads_for(db, person)] == expected
    planned = plan_vacancies(db, _root(db).id)["planned"]
    assert [(person.military_number, squad_id) for person, squad_id in planned] == [("new", expected[0])]


def test_soldier_ranking_is_fixed_and_rifleman_last():
    people = [
        Person(military_number="rifle", rank="병장", position="소총수", service_year=4),
        Person(military_number="clerk", rank="병장", position="행정병", service_year=4),
        Person(military_number="small", rank="병장", position="운전병", service_year=4, driver_license_class="소형"),
        Person(military_number="inf1", rank="병장", position="보병", service_year=1),
        Person(military_number="large", rank="병장", position="운전병", service_year=1, driver_license_class="대형"),
        Person(military_number="inf4", rank="병장", position="보병", service_year=4),
        Person(military_number="mid", rank="병장", position="운전병", service_year=2, driver_license_class="중형"),
        Person(military_number="inf-cpl", rank="상병", position="보병", service_year=3),
        Person(military_number="inf3", rank="병장", position="보병", service_year=3),
    ]
    ranked = rank_people(people, ("기타", "운전병", "보병"))
    assert [item.person.military_number for item in ranked] == [
        "inf4", "inf3", "inf1", "large", "mid", "small", "clerk", "inf-cpl", "rifle",
    ]
    assert [item.priority for item in ranked] == [1, 1, 1, 2, 2, 2, 3, 3, 3]


def test_cadre_priority_order_is_chosen_and_validated():
    driver = Person(military_number="nco", rank="중사", position="운전병", service_year=3)
    assert rank_candidate(driver).priority == 2
    assert rank_candidate(driver, ("운전병", "보병", "기타")).priority == 1
    with pytest.raises(ValueError):
        validate_cadre_priority(["보병", "보병", "기타"])
    assert resolve_cadre_priority(None, ("기타", "보병", "운전병")) == (("기타", "보병", "운전병"), "saved")
    assert resolve_cadre_priority(None, None)[0] == ("보병", "운전병", "기타")


def test_rollover_preview_lists_category_changes_without_writing(db):
    squads = add_squads(db, {"지정": "동원지정", "7~8": "7~8년차"})
    _person(db, "y4", year=4, squad_id=squads["지정"].id)
    _person(db, "y8", year=8, squad_id=squads["7~8"].id)
    db.commit()
    before = _formation_state(db)

    preview = preview_rollover(db, today=date(2027, 1, 1))
    changes = {row["military_number"]: row for row in preview["changes"]}
    assert (changes["y4"]["old_category"], changes["y4"]["new_category"]) == ("동원지정", "5~6년차")
    assert changes["y4"]["new_squad_family"] == "5~6년차"
    assert changes["y4"]["old_training"] != changes["y4"]["new_training"]
    releases = {row["military_number"]: row["reason"] for row in preview["releases"]}
    assert releases == {"y4": "분대 구분 변경 (동원지정 → 5~6년차)", "y8": "9년차 이상"}
    assert _formation_state(db) == before
    assert db.get(Person, "y4").squad_id == squads["지정"].id
