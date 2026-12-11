"""Auto-fill preview substitution: full-squad pools, backend-validated swaps and one-transaction confirm."""
import json

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.tests.support.formation import ROOT, add_squads
from user.app.database import Base
from user.app.models.annual_status import AnnualStatus
from user.app.models.audit_log import AuditLog
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.training_recalculation import TrainingCarryover
from user.app.services import person_status
from user.app.services.organization import (
    FormationPreviewChanged, confirm_formation_preview, formation_overview,
    undo_formation_auto_fill, validate_formation_plan,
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


def _person(db, number, *, position="소총수", year=2, branch="육군", squad_id=None, license_class=None):
    person = Person(
        military_number=number, name=number, branch=branch, rank="병장", position=position,
        specialty="3111101", service_year=year, status="active", mobilization_status="동원지정",
        squad_id=squad_id, unit=ROOT, driver_license_class=license_class,
    )
    db.add(person)
    db.flush()
    return person


def _root(db):
    return db.scalars(select(OrganizationNode).where(OrganizationNode.kind == "root")).one()


def _members(db, squad_id):
    return set(db.scalars(select(Person.military_number).where(Person.squad_id == squad_id)))


def _plan(preview):
    return [(row["military_number"], row["squad_id"]) for row in preview["assignments"]]


def test_full_squad_still_lists_substitutes_and_swap_keeps_capacity(db, monkeypatch):
    squad = add_squads(db, {"1분대": "동원지정"}, capacity=2)["1분대"].id
    _person(db, "inf4", position="보병", year=4)
    _person(db, "inf3", position="보병", year=3)
    _person(db, "driver", position="운전병", license_class="대형")
    db.commit()
    root = _root(db).id
    monkeypatch.setattr(person_status, "prosecution_review_people",
                        lambda _db, people, **_: {p.military_number for p in people
                                                  if p.military_number == "driver"})

    preview = formation_overview(db, root)
    assert sorted(_plan(preview)) == [("inf3", squad), ("inf4", squad)]
    seats = preview["squads"][0]
    assert seats["remaining_seats"] == 0
    # 운전병 are reported, never required.
    assert (seats["driver_count"], seats["driver_candidates"]) == (0, 1)
    assert [row["squad_id"] for row in preview["squads_without_driver"]] == [squad]

    pool = validate_formation_plan(db, root, _plan(preview), focus_squad=squad)["squad_pool"]
    assert pool["remaining_seats"] == 0 and pool["driver_candidates"] == 1
    [row] = pool["assignable"]
    assert row["military_number"] == "driver" and row["priority_label"] == "2순위"
    assert row["vacancy_ok"] is False and sorted(row["substitutes_for"]) == ["inf3", "inf4"]
    assert row["reason"].startswith("2순위 · 운전병 대형")
    assert row["review_warning"] == "고발 검토 대상"

    swapped = [("inf4", squad), ("driver", squad)]
    assert validate_formation_plan(db, root, swapped)["valid"] is True
    result = confirm_formation_preview(db, root, preview["snapshot_id"], None, "tester", placements=swapped)

    assert _members(db, squad) == {"inf4", "driver"}
    assert db.get(Person, "inf3").squad_id is None
    assert result["review_warnings"] == ["driver"]
    log = db.scalars(select(AuditLog).where(AuditLog.action == "assign", AuditLog.entity_key == "driver")).one()
    assert json.loads(log.after_data)["review_warning"] == "고발 검토 대상"
    summary = db.scalars(select(AuditLog).where(AuditLog.action == "organization.formation_confirm")).one()
    assert json.loads(summary.after_data)["edited"] is True


def test_invalid_swap_and_double_placement_are_rejected_with_the_backend_reason(db):
    squads = add_squads(db, {"1분대": "동원지정", "2분대": "동원지정"}, capacity=2)
    first, second = squads["1분대"].id, squads["2분대"].id
    for number, year in (("a1", 4), ("a2", 3), ("a3", 2), ("a4", 1)):
        _person(db, number, position="보병", year=year)
    _person(db, "navy", branch="해군")
    db.commit()
    root = _root(db).id
    preview = formation_overview(db, root)
    assert sorted(_plan(preview)) == [("a1", first), ("a2", first), ("a3", second), ("a4", second)]

    pool = validate_formation_plan(db, root, _plan(preview), focus_squad=first)["squad_pool"]
    assert pool["assignable"] == [] and pool["blocked_by_reason"] == {"군별 불일치": 1}

    bad = [("a2", first), ("navy", first), ("a3", second), ("a4", second)]
    result = validate_formation_plan(db, root, bad)
    assert result["valid"] is False
    assert result["errors"][0]["military_number"] == "navy"
    assert result["errors"][0]["reason"].startswith("군별 불일치")
    with pytest.raises(ValueError, match="군별 불일치"):
        confirm_formation_preview(db, root, preview["snapshot_id"], None, "tester", placements=bad)

    twice = [("a1", first), ("a2", first), ("a3", second), ("a1", second)]
    errors = validate_formation_plan(db, root, twice)["errors"]
    assert errors == [{"military_number": "a1", "name": "a1", "squad_id": second,
                       "reason": "같은 인원이 두 분대에 배치되었습니다."}]
    with pytest.raises(ValueError, match="두 분대"):
        confirm_formation_preview(db, root, preview["snapshot_id"], None, "tester", placements=twice)
    assert all(db.get(Person, number).squad_id is None for number in ("a1", "a2", "a3", "a4", "navy"))


def test_stale_preview_confirm_is_rejected(db):
    squad = add_squads(db, {"1분대": "동원지정"}, capacity=2)["1분대"].id
    _person(db, "p1")
    _person(db, "p2")
    db.commit()
    root = _root(db).id
    preview = formation_overview(db, root)

    db.get(Person, "p2").position = "운전병"
    db.commit()
    with pytest.raises(FormationPreviewChanged):
        confirm_formation_preview(db, root, preview["snapshot_id"], None, "tester", placements=[("p1", squad)])
    assert _members(db, squad) == set()


def test_swapping_out_a_saved_member_is_audited_keeps_carryover_and_undo_restores(db):
    squad = add_squads(db, {"1분대": "동원지정"}, capacity=2)["1분대"].id
    _person(db, "m1", position="보병", year=4, squad_id=squad)
    _person(db, "m2", position="보병", year=3, squad_id=squad)
    _person(db, "spare", position="운전병", license_class="중형")
    _person(db, "outside")
    db.add_all([
        AnnualStatus(person_id="m2", service_year=3, mobilization_status="동원지정"),
        AnnualStatus(person_id="spare", service_year=2, mobilization_status="동원지정"),
        TrainingCarryover(person_id="m2", origin_year=1, training_type="동원훈련", original_hours=8,
                          remaining_hours=4),
        TrainingCarryover(person_id="spare", origin_year=1, training_type="동원훈련", original_hours=8,
                          remaining_hours=4),
    ])
    db.commit()
    root = _root(db).id

    def frozen_rows():
        return (sorted((row.person_id, row.original_hours, row.remaining_hours, row.status)
                       for row in db.scalars(select(TrainingCarryover))),
                sorted((row.person_id, row.service_year, row.mobilization_status)
                       for row in db.scalars(select(AnnualStatus))))

    before = frozen_rows()
    preview = formation_overview(db, root)
    assert preview["assignments"] == [] and preview["squads"][0]["current_count"] == 2

    pool = validate_formation_plan(db, root, [], focus_squad=squad)["squad_pool"]
    rows = {row["military_number"]: row for row in pool["assignable"]}
    assert sorted(rows["spare"]["substitutes_for"]) == ["m1", "m2"]
    assert pool["seated_members"] == ["m1", "m2"]

    # The swapped-out member returns to the pool of the edited plan.
    after_swap = validate_formation_plan(db, root, [("spare", squad)], focus_squad=squad, releases=["m2"])
    assert after_swap["valid"] is True
    returned = {row["military_number"]: row for row in after_swap["squad_pool"]["assignable"]}
    assert returned["m2"]["released"] is True and returned["m2"]["substitutes_for"]
    assert "spare" not in returned
    # Only members of the previewed scope can be swapped out.
    assert validate_formation_plan(db, root, [], releases=["outside"])["errors"][0]["reason"] \
        == "편성되지 않은 인원은 교체할 수 없습니다."

    result = confirm_formation_preview(db, root, preview["snapshot_id"], None, "tester",
                                       placements=[("spare", squad)], releases=["m2"])
    assert _members(db, squad) == {"m1", "spare"}
    assert [row["military_number"] for row in result["released"]] == ["m2"]
    release = db.scalars(select(AuditLog).where(AuditLog.action == "release", AuditLog.entity_key == "m2")).one()
    assert release.trace_id == result["trace_id"]
    assert json.loads(release.before_data) == {"squad_id": squad}
    assert frozen_rows() == before

    undone = undo_formation_auto_fill(db, root, result["trace_id"], None, "tester")
    assert [row["military_number"] for row in undone["restored"]] == ["m2"], undone
    assert _members(db, squad) == {"m1", "m2"}
    assert frozen_rows() == before
