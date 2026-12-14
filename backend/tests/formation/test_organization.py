"""Regression coverage for persistent hierarchy and non-destructive scoped filling."""
from __future__ import annotations

from sqlalchemy import func, select
import pytest
from sqlalchemy.orm import Session

from user.app.database import _ensure_squad_based_hierarchy
from user.app.models.assignment import Assignment
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.services.formation_rules import formation_group
from user.app.services.organization import (
    confirm_formation_preview, create_unit, delete_unit, expand_formation, formation_overview,
    hierarchy, move_unit, release_members, rename_unit,
)
from backend.tests.support.database import make_session


def add_person(db: Session, number: str, squad_id: int | None = None, branch: str = "육군") -> None:
    unit = db.scalar(select(OrganizationNode.name).where(OrganizationNode.kind == "root"))
    db.add(Person(military_number=number, name=number, branch=branch, rank="병장",
                  specialty="3111101", position="행정병", service_year=1,
                  status="active", mobilization_status="동원지정", squad_id=squad_id, unit=unit))


def test_hierarchy_create_move_and_guard_delete() -> None:
    db = make_session()
    root = OrganizationNode(kind="root", name="편제")
    db.add(root)
    db.commit()
    company = create_unit(db, root.id, "company", "가중대")
    platoon = create_unit(db, company.id, "platoon", "가소대")
    squad_node = create_unit(db, platoon.id, "squad", "1분대")
    assert platoon.planned_strength is None
    assert squad_node.planned_strength == 11
    assert squad_node.squad_id is not None
    assert db.get(Squad, squad_node.squad_id).name == "1분대"
    with pytest.raises(ValueError, match="하위 단위"):
        delete_unit(db, platoon.id)
    with pytest.raises(ValueError, match="자기 자신"):
        move_unit(db, company.id, platoon.id)
    move_unit(db, squad_node.id, root.id)
    delete_unit(db, platoon.id)
    db.close()


def test_rename_unit_syncs_squad_and_preserves_membership() -> None:
    with make_session() as db:
        root = OrganizationNode(kind="root", name="root")
        db.add(root)
        db.commit()
        squad = create_unit(db, root.id, "squad", "old")
        add_person(db, "member", squad.squad_id)
        db.commit()
        rename_unit(db, squad.id, "  new name  ")
        assert db.get(OrganizationNode, squad.id).name == "new name"
        assert db.get(Squad, squad.squad_id).name == "new name"
        assert db.get(Person, "member").squad_id == squad.squad_id
        rename_unit(db, root.id, "new root")
        assert db.get(OrganizationNode, root.id).name == "new root"
        for invalid in [" ", "x" * 101]:
            with pytest.raises(ValueError):
                rename_unit(db, squad.id, invalid)
        with pytest.raises(ValueError):
            rename_unit(db, -1, "missing")
        assert db.get(Squad, squad.squad_id).name == "new name"


def test_deleting_squad_removes_linked_squad_record() -> None:
    db = make_session()
    root = OrganizationNode(kind="root", name="편제")
    db.add(root)
    db.commit()
    squad_node = create_unit(db, root.id, "squad", "삭제 대상 분대")
    squad_id = squad_node.squad_id

    delete_unit(db, squad_node.id)

    assert db.get(OrganizationNode, squad_node.id) is None
    assert db.get(Squad, squad_id) is None
    db.close()


def test_expand_formation_is_separate_from_auto_fill() -> None:
    db = make_session()
    root = OrganizationNode(kind="root", name="삼각동대")
    db.add(root)
    db.flush()
    create_unit(db, root.id, "platoon", "1소대")
    db.commit()

    result = expand_formation(db, root.id)

    assert result["total_platoons"] == 10
    assert result["total_squads"] == 40
    assert len(result["created_platoons"]) == 9
    assert len(result["created_squads"]) == 40
    assert len([node for node in hierarchy(db) if node["kind"] == "platoon"]) == 10
    assert len([node for node in hierarchy(db) if node["kind"] == "squad"]) == 40
    db.close()


def make_squad(db: Session, parent_id: int, name: str, category: str | None = "동원지정") -> OrganizationNode:
    node = create_unit(db, parent_id, "squad", name)
    db.get(Squad, node.squad_id).category = category
    db.flush()
    return node


def fill(db: Session, node_id: int) -> dict[str, object]:
    """Preview then confirm the scoped auto-fill exactly as proposed."""
    preview = formation_overview(db, node_id)
    counts = preview["counts"]
    result = {
        "total_assigned": 0, "total_shortfall": preview["total_shortfall"],
        "eligible_candidates": counts["eligible_candidates"],
        "excluded_candidates": counts["excluded_candidates"],
        "remaining_eligible": counts["remaining_eligible"],
        "excluded_by_reason": preview["excluded_by_reason"],
        "unplaced_by_reason": preview["unplaced_by_reason"],
    }
    if preview["assignments"]:
        confirmed = confirm_formation_preview(db, node_id, preview["snapshot_id"], None, "test")
        result.update(total_assigned=confirmed["total_assigned"], total_shortfall=confirmed["vacancies"])
    return result


def test_scoped_formation_prefers_matching_supplied_army_specialty():
    with make_session() as db:
        root = OrganizationNode(kind="root", name="test")
        db.add(root)
        db.commit()
        squad = make_squad(db, root.id, "test squad")
        squad.planned_strength = 1
        for number, code in (("a-other", "1112"), ("z-exact", "1111")):
            db.add(Person(military_number=number, name=number, branch="육군", rank="병장",
                          specialty=code, position="소총수", service_year=1,
                          status="active", mobilization_status="동원지정", unit="test"))
        db.commit()
        result = fill(db, squad.id)
        assert result["total_assigned"] == 1
        assert db.get(Person, "z-exact").squad_id == squad.squad_id
        assert db.get(Person, "a-other").squad_id is None


@pytest.mark.parametrize("capacity", [2, 11, 14])
def test_isolated_formation_pool_respects_capacity_and_all_group_dimensions(capacity):
    from user.app.services.assignment import confirm_assignment_selections

    with make_session() as db:
        root = OrganizationNode(kind="root", name="capacity test")
        db.add(root)
        db.commit()
        node = make_squad(db, root.id, "capacity test squad")
        node.planned_strength = capacity
        add_person(db, "existing", node.squad_id)
        for index in range(capacity + 3):
            add_person(db, f"eligible-{index:02d}")
        for number in ("wrong-branch", "wrong-personnel", "wrong-category"):
            add_person(db, number)
        db.flush()
        db.get(Person, "wrong-branch").branch = "공군"
        db.get(Person, "wrong-personnel").rank = "하사"
        db.get(Person, "wrong-category").mobilization_status = "동원미지정"
        db.commit()
        result = fill(db, node.id)
        assert result["total_assigned"] == capacity - 1
        assert result["total_shortfall"] == 0
        members = list(db.scalars(select(Person).where(Person.squad_id == node.squad_id)))
        assert len(members) == capacity
        assert {(person.branch, person.rank, person.mobilization_status) for person in members} == {
            ("육군", "병장", "동원지정")}
        for number in ("wrong-branch", "wrong-personnel", "wrong-category"):
            assert db.get(Person, number).squad_id is None
        overflow = db.scalar(select(Person).where(Person.military_number.like("eligible-%"), Person.squad_id.is_(None)))
        with pytest.raises(ValueError, match="정원"):
            confirm_assignment_selections(db, [(overflow.military_number, node.squad_id)])
        assert overflow.squad_id is None


def test_scoped_fill_allows_navy_and_marine_but_not_different_personnel_category():
    with make_session() as db:
        root = OrganizationNode(kind="root", name="navy and marine")
        db.add(root)
        db.commit()
        node = make_squad(db, root.id, "shared naval squad")
        node.planned_strength = 3
        add_person(db, "navy-member", node.squad_id, "해군")
        add_person(db, "marine-candidate", branch="해병대")
        add_person(db, "nco-candidate", branch="해군")
        db.get(Person, "nco-candidate").rank = "하사"
        db.commit()

        result = fill(db, node.id)

        assert result["total_assigned"] == 1
        assert db.get(Person, "marine-candidate").squad_id == node.squad_id
        assert db.get(Person, "nco-candidate").squad_id is None
        members = list(db.scalars(select(Person).where(Person.squad_id == node.squad_id)))
        assert {formation_group(person, "동원지정") for person in members} == {("해군·해병대", "병사", "동원지정")}


def test_restart_preserves_configured_squad_capacity():
    with make_session() as db:
        root = OrganizationNode(kind="root", name="configured")
        db.add(root)
        db.commit()
        node = create_unit(db, root.id, "squad", "configured squad")
        node.planned_strength = 14
        db.commit()
        _ensure_squad_based_hierarchy(db.connection())
        db.commit()
        assert db.get(OrganizationNode, node.id).planned_strength == 14


def test_scoped_fill_mixes_positions_but_not_categories_and_excludes_current_blockers():
    with make_session() as db:
        root = OrganizationNode(kind="root", name="test")
        db.add(root)
        db.commit()
        node = make_squad(db, root.id, "test")
        node.planned_strength = 3
        add_person(db, "existing", node.squad_id)
        for number in ("a-held", "b-undesignated", "c-signal", "z-admin"):
            add_person(db, number)
        db.flush()
        db.get(Person, "b-undesignated").mobilization_status = "동원미지정"
        db.get(Person, "c-signal").position = "통신병"
        db.add(Postponement(person_id="a-held", type="hold", status="approved", reason="test"))
        db.commit()
        result = fill(db, node.id)
        assert result["total_assigned"] == 2
        assert result["total_shortfall"] == 0
        assert result["eligible_candidates"] == 3
        assert result["remaining_eligible"] == 1
        assert result["excluded_candidates"] == 1
        assert result["unplaced_by_reason"] == {"분대 구분 불일치": 1}
        assert db.get(Person, "z-admin").squad_id == node.squad_id
        assert db.get(Person, "c-signal").squad_id == node.squad_id
        for number in ("a-held", "b-undesignated"):
            assert db.get(Person, number).squad_id is None


def test_scoped_auto_fills_only_shortfall_and_keeps_other_assignments() -> None:
    db = make_session()
    root = OrganizationNode(kind="root", name="편제")
    db.add(root)
    db.flush()
    platoon_a = create_unit(db, root.id, "platoon", "1소대")
    platoon_b = create_unit(db, root.id, "platoon", "2소대")
    squad_a = make_squad(db, platoon_a.id, "1분대")
    squad_b = make_squad(db, platoon_b.id, "2분대")
    assert squad_a.squad_id and squad_b.squad_id
    for n in range(9):
        add_person(db, f"a{n:02d}", squad_a.squad_id)
    add_person(db, "preserved", squad_b.squad_id)
    for n in range(5):
        add_person(db, f"available{n:02d}")
    db.commit()

    result = fill(db, platoon_a.id)
    assert result["total_assigned"] == 2
    assert result["total_shortfall"] == 0
    assert db.get(Person, "preserved").squad_id == squad_b.squad_id
    assert db.scalar(select(Person).where(Person.squad_id == squad_a.squad_id).with_only_columns(func.count())) == 11
    assert db.scalar(select(Person).where(Person.squad_id == squad_b.squad_id).with_only_columns(func.count())) == 1
    assert fill(db, platoon_a.id)["total_assigned"] == 0
    assert len(db.scalars(select(Assignment)).all()) == 2
    tree = hierarchy(db)
    assert next(node for node in tree if node["id"] == platoon_a.id)["person_count"] == 11
    assert next(node for node in tree if node["id"] == root.id)["planned_strength"] == 22
    db.close()


def test_unplanned_squad_uses_squad_quota_and_preserves_assignments() -> None:
    db = make_session()
    root = OrganizationNode(kind="root", name="편제")
    squad = Squad(name="기존 분대", category="동원지정")
    db.add_all([root, squad])
    db.flush()
    node = OrganizationNode(kind="squad", name="기존 분대", parent_id=root.id, squad_id=squad.id)
    db.add(node)
    add_person(db, "assigned", squad.id)
    add_person(db, "available")
    db.commit()
    result = fill(db, node.id)
    assert result["total_assigned"] == 1
    assert result["total_shortfall"] == 9
    assert db.get(Person, "assigned").squad_id == squad.id
    assert db.get(Person, "available").squad_id == squad.id
    db.close()


def test_shared_platoon_cap_for_two_squads_and_group_integrity() -> None:
    db = make_session()
    root = OrganizationNode(kind="root", name="편제")
    db.add(root)
    db.commit()
    platoon = create_unit(db, root.id, "platoon", "1소대")
    squad_a = make_squad(db, platoon.id, "1분대")
    squad_b = make_squad(db, platoon.id, "2분대")
    for n in range(10):
        add_person(db, f"existing{n:02d}", squad_b.squad_id)
    add_person(db, "eligible", branch="육군")
    add_person(db, "other_branch", branch="해군")
    db.commit()
    result = fill(db, squad_a.id)
    assert result["total_assigned"] == 1
    assert db.get(Person, "eligible").squad_id == squad_a.squad_id
    assert db.get(Person, "other_branch").squad_id is None
    assert len([p for p in db.scalars(select(Person)).all() if p.squad_id is not None]) == 11
    assert result["total_shortfall"] == 10
    db.close()


def test_scoped_auto_fill_four_squads_with_eleven_each() -> None:
    db = make_session()
    root = OrganizationNode(kind="root", name="삼각동대")
    db.add(root)
    db.flush()
    platoon = create_unit(db, root.id, "platoon", "1소대")
    squads = [create_unit(db, platoon.id, "squad", f"{i}분대") for i in range(1, 5)]
    add_person(db, "preserved", squads[0].squad_id)
    for i in range(50):
        add_person(db, f"available-{i:03}")
    db.commit()
    first = assign_vacancies(db, squads[0].id)
    assert first["total_assigned"] == 10
    assert first["total_shortfall"] == 0
    all_result = assign_vacancies(db, platoon.id)
    assert all_result["total_assigned"] == 33
    assert all_result["total_shortfall"] == 0
    assert [n["person_count"] for n in hierarchy(db) if n["kind"] == "squad"] == [11] * 4
    assert next(n for n in hierarchy(db) if n["kind"] == "platoon")["planned_strength"] == 44
    assert assign_vacancies(db, root.id)["total_assigned"] == 0
    db.close()


@pytest.mark.parametrize("scope", ["single", "squad", "platoon"])
def test_release_members_respects_scope_and_updates_records(scope: str) -> None:
    from datetime import date

    with make_session() as db:
        root = OrganizationNode(kind="root", name="root")
        db.add(root)
        db.commit()
        platoon = create_unit(db, root.id, "platoon", "platoon")
        first = create_unit(db, platoon.id, "squad", "first")
        second = create_unit(db, platoon.id, "squad", "second")
        outside = create_unit(db, root.id, "squad", "outside")
        memberships = {"one": first.squad_id, "two": first.squad_id,
                       "three": second.squad_id, "outside": outside.squad_id}
        for number, squad_id in memberships.items():
            add_person(db, number, squad_id)
            db.add(Assignment(person_id=number, squad_id=squad_id,
                              assigned_date=date.today(), status="assigned"))
        db.commit()
        target = platoon.id if scope == "platoon" else first.id
        person_id = "one" if scope == "single" else None
        released = {"one"} if scope == "single" else {"one", "two"}
        if scope == "platoon":
            released.add("three")
        assert release_members(db, target, person_id) == {"released_count": len(released)}
        for number, squad_id in memberships.items():
            assert db.get(Person, number).squad_id == (None if number in released else squad_id)
        assert {item.person_id for item in db.scalars(select(Assignment))} == set(memberships) - released
        tree = hierarchy(db)
        assert next(node for node in tree if node["id"] == root.id)["person_count"] == 4 - len(released)
        with pytest.raises(ValueError):
            release_members(db, first.id, "outside")
        with pytest.raises(ValueError):
            release_members(db, -1)
        assert db.get(Person, "outside").squad_id == outside.squad_id
        if person_id is None:
            assert release_members(db, target) == {"released_count": 0}


def test_batch_release_is_atomic_and_only_releases_selected_members() -> None:
    with make_session() as db:
        root = OrganizationNode(kind="root", name="root")
        db.add(root)
        db.commit()
        first = create_unit(db, root.id, "squad", "first")
        other = create_unit(db, root.id, "squad", "other")
        for number in ("one", "two", "keep"):
            add_person(db, number, first.squad_id)
        add_person(db, "outside", other.squad_id)
        db.commit()
        for ids in ([], ["one", "outside"], ["one", "missing"], [""]):
            with pytest.raises(ValueError):
                release_members(db, first.id, person_ids=ids)
            assert db.get(Person, "one").squad_id == first.squad_id
        assert release_members(db, first.id, person_ids=["one", "two", "one"]) == {"released_count": 2}
        assert db.get(Person, "one").squad_id is None
        assert db.get(Person, "two").squad_id is None
        assert db.get(Person, "keep").squad_id == first.squad_id
        assert db.get(Person, "outside").squad_id == other.squad_id


def test_restart_preserves_configured_squad_capacity():
    with make_session() as db:
        root = OrganizationNode(kind="root", name="configured")
        db.add(root)
        db.commit()
        node = create_unit(db, root.id, "squad", "configured squad")
        node.planned_strength = 14
        db.commit()
        _ensure_squad_based_hierarchy(db.connection())
        db.commit()
        assert db.get(OrganizationNode, node.id).planned_strength == 14


def test_legacy_group_removed_and_squad_totals_recalculated() -> None:
    db = make_session()
    root = OrganizationNode(kind="root", name="삼각동대")
    db.add(root)
    db.flush()
    parked = OrganizationNode(kind="company", name="기존 분대 (미배치)", parent_id=root.id)
    db.add(parked)
    db.flush()
    for number in range(1, 21):
        legacy = Squad(name=f"{number}분대", description=f"제{number}분대")
        db.add(legacy)
        db.flush()
        db.add(OrganizationNode(kind="squad", name=legacy.name, parent_id=parked.id,
                                squad_id=legacy.id))
    db.flush()
    add_person(db, "old-member", 1)
    db.add(Assignment(person_id="old-member", squad_id=1, assigned_date=__import__("datetime").date.today(), status="assigned"))
    for pnum in range(1, 4):
        platoon = OrganizationNode(kind="platoon", parent_id=root.id, name=f"{pnum}소대", planned_strength=11)
        db.add(platoon)
        db.flush()
        for snum in range(1, 5):
            squad = Squad(name=f"{pnum}소대 {snum}분대", description="시연용 편제: 기존 인원 미이동")
            db.add(squad)
            db.flush()
            db.add(OrganizationNode(kind="squad", parent_id=platoon.id,
                                    name=f"{snum}분대", squad_id=squad.id))
    db.commit()
    engine = db.get_bind()
    db.close()
    with engine.begin() as connection:
        _ensure_squad_based_hierarchy(connection)
    with Session(engine) as check:
        tree = hierarchy(check)
        assert len(tree) == 16  # root + three platoons + twelve squads
        assert {n["planned_strength"] for n in tree if n["kind"] == "squad"} == {11}
        assert {n["planned_strength"] for n in tree if n["kind"] == "platoon"} == {44}
        assert next(n for n in tree if n["kind"] == "root")["planned_strength"] == 132
        assert check.scalar(select(func.count()).select_from(Squad)) == 12
        assert check.get(Person, "old-member") is not None
        assert check.get(Person, "old-member").squad_id is None
        assert check.scalar(select(func.count()).select_from(Assignment)) == 0
    with engine.begin() as connection:
        _ensure_squad_based_hierarchy(connection)
    with Session(engine) as check:
        assert len(hierarchy(check)) == 16  # restart does not recreate deleted units
        platoon = check.scalar(select(OrganizationNode).where(OrganizationNode.kind == "platoon"))
        new_squad = create_unit(check, platoon.id, "squad", "5분대")
        assert next(n for n in hierarchy(check) if n["id"] == platoon.id)["planned_strength"] == 55
        assert next(n for n in hierarchy(check) if n["kind"] == "root")["planned_strength"] == 143
        delete_unit(check, new_squad.id)
        assert next(n for n in hierarchy(check) if n["kind"] == "root")["planned_strength"] == 132


def test_scoped_auto_fill_four_squads_with_eleven_each() -> None:
    db = make_session()
    root = OrganizationNode(kind="root", name="삼각동대")
    db.add(root)
    db.flush()
    platoon = create_unit(db, root.id, "platoon", "1소대")
    squads = [make_squad(db, platoon.id, f"{i}분대") for i in range(1, 5)]
    add_person(db, "preserved", squads[0].squad_id)
    for i in range(50):
        add_person(db, f"available-{i:03}")
    db.commit()
    first = fill(db, squads[0].id)
    assert first["total_assigned"] == 10
    assert first["total_shortfall"] == 0
    all_result = fill(db, platoon.id)
    assert all_result["total_assigned"] == 33
    assert all_result["total_shortfall"] == 0
    squad_nodes = [n for n in hierarchy(db) if n["kind"] == "squad"]
    assert [n["person_count"] for n in squad_nodes] == [11] * 4
    assert {(n["category"], n["fill_state"]) for n in squad_nodes} == {("동원지정", "full")}
    assert next(n for n in hierarchy(db) if n["kind"] == "platoon")["planned_strength"] == 44
    assert fill(db, root.id)["total_assigned"] == 0
    db.close()


def test_expand_formation_is_separate_from_auto_fill() -> None:
    db = make_session()
    root = OrganizationNode(kind="root", name="삼각동대")
    db.add(root)
    db.flush()
    create_unit(db, root.id, "platoon", "1소대")
    db.commit()

    result = expand_formation(db, root.id)

    assert result["total_platoons"] == 10
    assert result["total_squads"] == 40
    assert len(result["created_platoons"]) == 9
    assert len(result["created_squads"]) == 40
    assert len([node for node in hierarchy(db) if node["kind"] == "platoon"]) == 10
    assert len([node for node in hierarchy(db) if node["kind"] == "squad"]) == 40
    db.close()
