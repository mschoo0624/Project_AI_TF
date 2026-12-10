from datetime import date, timedelta

import pytest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from tests.formation_helpers import ROOT, attach_squads
from user.app.models.assignment import Assignment
from user.app.models.education import Education
from user.app.models.audit_log import AuditLog
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.models.user import User
from user.app.services.assignment import (
    confirm_assignment_selections,
    recommend_squads_for_person,
    reset_assignment_pool,
    suggest_position_for_specialty,
    classify_specialty,
    reassign_person,
    reconcile_assignment_eligibility,
    eligible_assignment_people,
    squad_capacity,
)
from user.app.services.formation_rules import formation_group, person_categories, rank_people
from user.app.services.organization import confirm_formation_preview, formation_overview
from user.app.services.training import apply_mobilization_status_change, training_plan
from user.app.services.training_recalculation import recalculate_person


def make_session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    from user.app import models  # noqa: F401

    models.Person.metadata.create_all(engine)
    return Session(engine)


def make_squads(db: Session, categories: dict[int, str | None], capacity: int | None = None) -> OrganizationNode:
    db.add_all([Squad(id=squad_id, name=f"{squad_id}분대") for squad_id in categories])
    db.flush()
    return attach_squads(db, categories, capacity=capacity)


def add_person(
    db: Session,
    military_number: str,
    position: str,
    specialty: str | None,
    service_year: int = 5,
    squad_id: int | None = None,
) -> Person:
    # 하사 5년차 동원지정 → '동원지정' 분대 구분.
    person = Person(
        military_number=military_number,
        name=military_number,
        branch="육군",
        rank="하사",
        unit=ROOT,
        specialty=specialty,
        service_year=service_year,
        position=position,
        mobilization_status="동원지정",
        status="active",
        squad_id=squad_id,
    )
    db.add(person)
    return person


def auto_fill(db: Session, root: OrganizationNode) -> tuple[dict, dict]:
    preview = formation_overview(db, root.id)
    result = confirm_formation_preview(db, root.id, preview["snapshot_id"], None, "tester")
    return preview, result


def squad_groups(db: Session) -> dict[int, set]:
    people = list(db.scalars(select(Person).where(Person.squad_id.is_not(None))))
    categories = person_categories(db, people)
    groups: dict[int, set] = {}
    for person in people:
        groups.setdefault(person.squad_id, set()).add(formation_group(person, categories[person.military_number]))
    return groups


def test_auto_fill_respects_configured_capacity_without_creating_squads():
    with make_session() as db:
        root = make_squads(db, {1: "동원지정"}, capacity=2)
        for index in range(12):
            add_person(db, f"capacity-{index:02d}", "행정병", "3111101")
        db.commit()
        preview, result = auto_fill(db, root)
        assert preview["counts"]["expected_assignments"] == 2
        assert preview["counts"]["remaining_eligible"] == 10
        assert preview["unplaced_by_reason"] == {"정원 초과": 10}
        assert result["new_assignments"] == 2 and result["vacancies"] == 0
        assert len(list(db.scalars(select(Person).where(Person.squad_id == 1)))) == 2
        assert db.scalars(select(Squad)).all() == [db.get(Squad, 1)]
        assert squad_capacity(db, 1) == 2


@pytest.mark.parametrize("mode", ["manual", "auto", "move"])
def test_prosecution_review_never_blocks_or_changes_ranking_and_is_audited(mode, monkeypatch):
    import json
    from user.app.services import person_status

    with make_session() as db:
        root = make_squads(db, {1: "동원지정", 2: "동원지정"})
        flagged = add_person(db, "a-flagged", "행정병", "3111101", service_year=1)
        other = add_person(db, "b-other", "행정병", "3111101", service_year=1)
        db.commit()
        original_order = [item.person.military_number for item in rank_people([flagged, other])]
        db.add(Education(person_id=flagged.military_number, education_year=1, training_year=date.today().year,
                         training_type="동원훈련Ⅰ형", training_round=1,
                         attendance_status="무단불참", training_hours=0, confirmed_by="unit-test"))
        db.commit()
        assert person_status.prosecution_review_people(db, [flagged, other]) == {"a-flagged"}
        def forbidden_review_read(*args, **kwargs):
            raise AssertionError("Eligibility/ranking must not read prosecution review")

        with monkeypatch.context() as context:
            context.setattr(person_status, "prosecution_review_people", forbidden_review_read)
            assert eligible_assignment_people(db, [flagged, other]) == [flagged, other]
            assert [item.person.military_number for item in rank_people([flagged, other])] == original_order
        if mode == "auto":
            _, result = auto_fill(db, root)
            assert result["new_assignments"] == 2
            assert result["review_warnings"] == ["a-flagged"]
            log = db.scalars(select(AuditLog).where(AuditLog.action == "assign",
                                                    AuditLog.entity_key == "a-flagged")).one()
            assert json.loads(log.after_data)["review_warning"] == "고발 검토 대상"
        else:
            confirm_assignment_selections(db, [(flagged.military_number, 1)])
            if mode == "move":
                reassign_person(db, flagged.military_number, 2)
            audits = [json.loads(row.after_data) for row in db.scalars(select(AuditLog))
                      if row.after_data and "review_flagged_assignments" in row.after_data]
            assert any(data["review_only"] and data["review_warning"] == "고발 검토 대상"
                       and {"military_number": "a-flagged", "squad_id": flagged.squad_id}
                       in data["review_flagged_assignments"] for data in audits)
        assert flagged.squad_id is not None
        assert flagged.mobilization_status == "동원지정"


@pytest.mark.parametrize(("field", "value", "badge", "released"), [
    ("status", "inactive", "비활성", True),
    ("position", None, "직책 미등록", True),
    ("mobilization_status", "학생예비군", "학생예비군", True),
    ("mobilization_status", "일부보류", "보류", True),
    # Year problems only flag the member (편성 확인 필요) until a reviewed rollover or move.
    ("service_year", 0, "0년차", False),
    ("service_year", None, "연차 미등록", False),
])
def test_periodic_maintenance_releases_true_blockers_and_flags_year_problems(field, value, badge, released):
    from user.app.models.training_recalculation import TrainingRolloverRun
    from user.app.services.person_status import operational_statuses
    from user.app.services.training_recalculation import reconcile_scheduled_training

    with make_session() as db:
        make_squads(db, {1: "동원지정"})
        person = add_person(db, "maintenance", "행정병", "3111101")
        db.add(TrainingRolloverRun(calendar_year=2026))
        db.commit()
        confirm_assignment_selections(db, [(person.military_number, 1)])
        setattr(person, field, value)
        db.commit()
        assert "편성 확인 필요" in operational_statuses(db, [person], today=date(2026, 12, 3))[person.military_number]
        reconcile_scheduled_training(db, date(2026, 12, 3))
        db.commit()
        labels = operational_statuses(db, [person], today=date(2026, 12, 3))[person.military_number]
        assert badge in labels
        status = db.scalar(select(Assignment.status).where(Assignment.person_id == person.military_number))
        if released:
            assert person.squad_id is None and status == "released"
        else:
            assert person.squad_id == 1 and status == "assigned"
            assert "편성 확인 필요" in labels


def test_periodic_maintenance_catches_hold_start_and_expiry_without_reassigning():
    from user.app.models.training_recalculation import TrainingRolloverRun
    from user.app.services.person_status import operational_statuses
    from user.app.services.training_recalculation import reconcile_scheduled_training

    with make_session() as db:
        make_squads(db, {1: "동원지정"})
        person = add_person(db, "dated-hold", "행정병", "3111101")
        db.add(TrainingRolloverRun(calendar_year=2026))
        db.add(Postponement(person_id=person.military_number, type="hold", status="approved",
                            reason="test", start_date=date(2026, 12, 3), end_date=date(2026, 12, 4)))
        db.commit()
        person.squad_id = 1
        db.add(Assignment(person_id=person.military_number, squad_id=1, assigned_date=date(2026, 12, 1), status="assigned"))
        db.commit()
        reconcile_scheduled_training(db, date(2026, 12, 2))
        db.commit()
        assert person.squad_id == 1
        reconcile_scheduled_training(db, date(2026, 12, 3))
        db.commit()
        assert person.squad_id is None

        assert "보류" in operational_statuses(db, [person], today=date(2026, 12, 3))[person.military_number]
        reconcile_scheduled_training(db, date(2026, 12, 5))
        db.commit()
        labels = operational_statuses(db, [person], today=date(2026, 12, 5))[person.military_number]
        assert "보류" not in labels
        assert "편성 가능" in labels
        assert person.squad_id is None


def test_mixed_positions_share_a_squad_and_mixed_branches_are_flagged_without_release():
    from user.app.models.training_recalculation import TrainingRolloverRun
    from user.app.services.person_status import operational_statuses
    from user.app.services.training_recalculation import reconcile_scheduled_training

    with make_session() as db:
        make_squads(db, {1: "동원지정", 2: "동원지정"})
        admin = add_person(db, "admin-import", "행정병", "3111101", squad_id=1)
        signal = add_person(db, "signal-import", "통신병", "171101", squad_id=1)
        army = add_person(db, "army-import", "행정병", "3111101", squad_id=2)
        air = add_person(db, "air-import", "행정병", "3111101", squad_id=2)
        air.branch = "공군"
        people = [admin, signal, army, air]
        for person in people:
            db.add(Assignment(person_id=person.military_number, squad_id=person.squad_id,
                              assigned_date=date(2026, 12, 1), status="assigned"))
        db.add(TrainingRolloverRun(calendar_year=2026))
        db.commit()
        badges = operational_statuses(db, people, today=date(2026, 12, 3))
        assert all("편성 완료" in badges[person.military_number] for person in (admin, signal))
        assert all("편성 확인 필요" in badges[person.military_number] for person in (army, air))
        assert reconcile_assignment_eligibility(db)["released_count"] == 0
        reconcile_scheduled_training(db, date(2026, 12, 3))
        db.commit()
        assert [person.squad_id for person in people] == [1, 1, 2, 2]
        assert all(row.status == "assigned" for row in db.scalars(select(Assignment)))


@pytest.mark.parametrize("designation", ["동원지정", "동원미지정"])
@pytest.mark.parametrize("blocked", ["hold", "delay", "inactive", "zero", "student", "partial"])
def test_current_ineligible_people_are_excluded_from_all_assignment_paths(blocked, designation):
    with make_session() as db:
        root = make_squads(db, {1: designation})
        person = add_person(db, "blocked", "행정병", "3111101")
        person.mobilization_status = designation
        if blocked in {"hold", "delay"}:
            db.add(Postponement(person_id=person.military_number, type=blocked, reason="test",
                                status="approved", start_date=date.today(), end_date=date.today()))
        elif blocked == "inactive":
            person.status = "inactive"
        elif blocked == "zero":
            person.service_year = 0
        elif blocked == "student":
            person.mobilization_status = "학생예비군"
        elif blocked == "partial":
            person.mobilization_status = "일부보류"
        stored = person.mobilization_status
        db.commit()
        assert recommend_squads_for_person(db, person.military_number) == []
        with pytest.raises(ValueError, match="편성 자격 제외"):
            confirm_assignment_selections(db, [(person.military_number, 1)])
        preview = formation_overview(db, root.id)
        assert preview["counts"]["expected_assignments"] == 0
        assert preview["counts"]["excluded_candidates"] == 1
        assert person.squad_id is None
        assert person.mobilization_status == stored


@pytest.mark.parametrize("mode", ["manual", "auto"])
def test_designated_and_undesignated_people_need_their_own_category_squads(mode):
    from user.app.services.person_status import operational_statuses

    with make_session() as db:
        root = make_squads(db, {1: "동원지정", 2: "동원미지정"})
        designated = add_person(db, "designated", "행정병", "3111101")
        undesignated = add_person(db, "undesignated", "행정병", "3111101")
        undesignated.mobilization_status = "동원미지정"
        db.commit()
        assert eligible_assignment_people(db, [designated, undesignated]) == [designated, undesignated]
        assert all("편성 가능" in labels for labels in operational_statuses(db, [designated, undesignated]).values())
        if mode == "manual":
            with pytest.raises(ValueError, match="분대 구분 불일치"):
                confirm_assignment_selections(db, [("designated", 1), ("undesignated", 1)])
            assert designated.squad_id is None
            result = confirm_assignment_selections(db, [("designated", 1), ("undesignated", 2)])
            assert result["total_assigned"] == 2
        else:
            preview, result = auto_fill(db, root)
            assert preview["counts"]["eligible_candidates"] == 2
            assert result["new_assignments"] == 2
        assert (designated.squad_id, undesignated.squad_id) == (1, 2)
        assert all("편성 완료" in labels and "편성 가능" not in labels
                   for labels in operational_statuses(db, [designated, undesignated]).values())
        assert (designated.mobilization_status, undesignated.mobilization_status) == ("동원지정", "동원미지정")


@pytest.mark.parametrize(("designation", "reason"), [
    (None, "동원 구분 미등록"), ("해당없음", "동원 구분 확인 필요"), ("unknown", "동원 구분 확인 필요"),
])
def test_unknown_designation_blocks_mobilization_years_only(designation, reason):
    with make_session() as db:
        make_squads(db, {1: "동원지정", 2: "5~6년차"})
        cadre = add_person(db, "cadre", "행정병", "3111101")  # 하사 5년차 = 동원 연차
        soldier = add_person(db, "soldier", "행정병", "3111101")
        soldier.rank = "병장"  # 병 5년차 = 5~6년차, 지정 여부와 무관
        cadre.mobilization_status = soldier.mobilization_status = designation
        db.commit()
        with pytest.raises(ValueError, match=reason):
            confirm_assignment_selections(db, [("cadre", 1)])
        confirm_assignment_selections(db, [("soldier", 2)])
        assert (cadre.squad_id, soldier.squad_id) == (None, 2)
        assert cadre.mobilization_status == soldier.mobilization_status == designation


def test_seventh_year_is_assignable_and_ninth_year_unit_and_tree_rules_fail_closed():
    with make_session() as db:
        make_squads(db, {1: "7~8년차", 2: None})
        db.add(Squad(id=3, name="편제 밖 분대"))
        people = {}
        for number, year, unit in (("seventh", 7, ROOT), ("eighth", 8, ROOT), ("ninth", 9, ROOT),
                                   ("outsider", 7, "다른동대")):
            people[number] = add_person(db, number, "소총수", "1111", service_year=year)
            people[number].rank, people[number].unit = "병장", unit
        cadre = add_person(db, "cadre-seventh", "소총수", "1111", service_year=7)
        db.commit()
        assert person_categories(db, [people["seventh"], cadre]) == {
            "seventh": "7~8년차", "cadre-seventh": "7~8년차"}
        confirm_assignment_selections(db, [("seventh", 1)])
        assert people["seventh"].squad_id == 1
        for number, squad_id, reason in (("ninth", 1, "9년차 이상"), ("outsider", 1, "소속 불일치"),
                                         ("cadre-seventh", 1, "인원 구분 불일치"),
                                         ("eighth", 2, "분대 구분 미지정"), ("eighth", 3, "분대 없음")):
            with pytest.raises(ValueError, match=reason):
                confirm_assignment_selections(db, [(number, squad_id)])
        assert [db.get(Person, number).squad_id for number in ("ninth", "outsider", "cadre-seventh", "eighth")] == [None] * 4


def test_assignment_move_and_release_never_change_designation():
    from user.app.models.annual_status import AnnualStatus
    from user.app.models.formation_designation import FormationDesignation
    from user.app.services.person_status import operational_statuses

    with make_session() as db:
        make_squads(db, {1: "동원미지정", 2: "동원미지정"})
        person = add_person(db, "roundtrip", "행정병", "3111101", service_year=2)
        person.mobilization_status = "동원미지정"
        db.add(AnnualStatus(person_id="roundtrip", service_year=2, mobilization_status="동원미지정"))
        db.commit()

        def designation():
            return person.mobilization_status, db.get(AnnualStatus, ("roundtrip", 2)).mobilization_status

        confirm_assignment_selections(db, [("roundtrip", 1)], actor_label="tester")
        assert person.squad_id == 1 and designation() == ("동원미지정", "동원미지정")
        assert "편성 완료" in operational_statuses(db, [person])["roundtrip"]
        reassign_person(db, "roundtrip", 2)
        assert person.squad_id == 2 and designation() == ("동원미지정", "동원미지정")
        reset_assignment_pool(db)
        assert person.squad_id is None and designation() == ("동원미지정", "동원미지정")
        assert db.get(FormationDesignation, "roundtrip") is None
        assert not db.scalar(select(AuditLog.id).where(AuditLog.action.like("assignment.designation%")))


def test_missing_historical_status_is_not_invented_when_assigning():
    from user.app.models.annual_status import AnnualStatus
    from user.app.services.training import load_training_inputs, mobilization_status_for_year

    with make_session() as db:
        make_squads(db, {1: "5~6년차"})
        person = add_person(db, "unknown-history", "행정병", "3111101", service_year=5)
        person.rank = "병장"
        person.mobilization_status = None
        db.commit()
        confirm_assignment_selections(db, [("unknown-history", 1)])
        inputs = load_training_inputs(db, [person])["unknown-history"]
        assert mobilization_status_for_year(db, person, 1) is None
        assert mobilization_status_for_year(db, person, 1, inputs=inputs) is None
        assert person.mobilization_status is None
        reset_assignment_pool(db)
        assert person.mobilization_status is None
        assert db.scalars(select(AnnualStatus)).all() == []


def test_assignment_preserves_carryover_and_annual_status():
    from user.app.models.annual_status import AnnualStatus
    from user.app.models.training_recalculation import TrainingCarryover

    with make_session() as db:
        make_squads(db, {1: "동원미지정"})
        person = add_person(db, "carryover", "행정병", "3111101", service_year=2)
        person.rank = "병장"
        person.mobilization_status = "동원미지정"
        db.commit()
        recalculate_person(db, "carryover")
        db.commit()

        def state():
            return ([(r.origin_year, r.training_type, r.remaining_hours) for r in db.scalars(select(TrainingCarryover))],
                    [(r.service_year, r.mobilization_status) for r in db.scalars(select(AnnualStatus))],
                    person.mobilization_status)

        before = state()
        assert before[0]
        confirm_assignment_selections(db, [("carryover", 1)])
        assert person.squad_id == 1 and state() == before
        reset_assignment_pool(db)
        assert state() == before


def test_assignment_keeps_existing_historical_calculations_and_allocations():
    from user.app.models.training_recalculation import (
        TrainingCarryover, TrainingCarryoverResolution, TrainingYearResult,
    )

    with make_session() as db:
        make_squads(db, {1: "동원미지정"})
        person = add_person(db, "history", "행정병", "3111101", service_year=2)
        person.rank = "병장"
        person.mobilization_status = "동원미지정"
        record = Education(person_id="history", education_year=2, training_year=date.today().year,
                           training_type="동원훈련Ⅰ형", training_round=1, training_hours=8,
                           attendance_status="completed", source_kind="estimated")
        carryover = TrainingCarryover(person_id="history", origin_year=1,
                                     training_type="동원훈련Ⅰ형", origin_round=1,
                                     original_hours=20, remaining_hours=12, status="open")
        previous = TrainingYearResult(person_id="history", service_year=1,
                                      training_type="동원훈련Ⅰ형", required_hours=20,
                                      counted_hours=0, credited_hours=0, unmet_hours=20,
                                      carryover_status="open")
        db.add_all([record, carryover, previous])
        db.flush()
        db.add(TrainingCarryoverResolution(carryover_id=carryover.id, education_id=record.id, hours=8))
        db.commit()

        def state():
            return ((carryover.id, carryover.original_hours, carryover.remaining_hours, carryover.status),
                    [(r.id, r.service_year, r.training_type, r.required_hours, r.unmet_hours, r.recalculated_at)
                     for r in db.scalars(select(TrainingYearResult).order_by(TrainingYearResult.id))],
                    [r.hours for r in db.scalars(select(TrainingCarryoverResolution))])

        before = state()
        confirm_assignment_selections(db, [("history", 1)])
        assert person.squad_id == 1 and state() == before
        reset_assignment_pool(db)
        assert state() == before


def test_later_student_change_releases_assignment():
    with make_session() as db:
        make_squads(db, {1: "동원미지정"})
        person = add_person(db, "later", "행정병", "3111101", service_year=2)
        person.mobilization_status = "동원미지정"
        db.commit()
        confirm_assignment_selections(db, [("later", 1)])
        apply_mobilization_status_change(db, person, "학생예비군")
        db.commit()
        assert person.squad_id is None
        assert person.mobilization_status == "학생예비군"


def test_assignment_failure_rolls_back_everything(monkeypatch):
    from user.app.services import assignment

    with make_session() as db:
        make_squads(db, {1: "동원미지정"})
        person = add_person(db, "rollback", "행정병", "3111101", service_year=2)
        person.mobilization_status = "동원미지정"
        db.commit()
        def fail(*args, **kwargs):
            raise RuntimeError("audit failed")
        monkeypatch.setattr(assignment, "record_change", fail)
        with pytest.raises(RuntimeError, match="audit failed"):
            confirm_assignment_selections(db, [("rollback", 1)])
        assert person.squad_id is None and person.mobilization_status == "동원미지정"
        assert db.scalar(select(Assignment.id)) is None


@pytest.mark.parametrize(("before", "after"), [("동원지정", "동원미지정"), ("동원미지정", "동원지정")])
def test_designation_change_flags_but_preserves_membership_and_training_history(before, after):
    from user.app.services.person_status import operational_statuses
    from user.app.services.training_recalculation import reconcile_scheduled_training

    with make_session() as db:
        make_squads(db, {1: before})
        person = add_person(db, "existing", "행정병", "3111101", service_year=2)
        person.mobilization_status = before
        record = Education(person_id="existing", education_year=1, training_year=2025,
                           training_type="기본훈련", training_hours=8, attendance_status="completed")
        db.add(record)
        db.commit()
        confirm_assignment_selections(db, [("existing", 1)])
        assignment = db.scalars(select(Assignment)).one()
        original_assignment = (assignment.id, assignment.squad_id, assignment.status, assignment.assigned_date)
        apply_mobilization_status_change(db, person, after)
        db.commit()
        assert person.squad_id == 1
        assert reconcile_assignment_eligibility(db)["released_count"] == 0
        reconcile_scheduled_training(db)
        db.commit()
        assert person.squad_id == 1
        assert (assignment.id, assignment.squad_id, assignment.status, assignment.assigned_date) == original_assignment
        assert record.training_hours == 8 and record.training_type == "기본훈련"
        # The squad category no longer matches: flagged for review, never auto-released.
        assert "편성 확인 필요" in operational_statuses(db, [person])["existing"]
        assert not db.scalar(select(AuditLog.id).where(AuditLog.action == "assignment.release_ineligible"))


def test_manual_assignment_and_reassignment_allow_mixed_positions_but_not_branches():
    with make_session() as db:
        make_squads(db, {1: "동원지정", 2: "동원지정"})
        add_person(db, "admin", "행정병", "3111101", squad_id=1)
        signal = add_person(db, "signal", "통신병", "171101")
        air = add_person(db, "air", "통신병", "171101")
        air.branch = "공군"
        db.commit()
        assert [item["squad_id"] for item in recommend_squads_for_person(db, "signal")] == [1, 2]
        assert [item["squad_id"] for item in recommend_squads_for_person(db, "air")] == [2]
        with pytest.raises(ValueError, match="군별 불일치"):
            confirm_assignment_selections(db, [("air", 1)])
        confirm_assignment_selections(db, [("air", 2)])
        confirm_assignment_selections(db, [("signal", 1)])
        assert signal.squad_id == 1
        with pytest.raises(ValueError, match="군별 불일치"):
            reassign_person(db, "air", 1)
        assert air.squad_id == 2


@pytest.mark.parametrize("status,offset", [("pending", 0), ("approved", -2), ("approved", 2)])
def test_pending_expired_and_future_reviews_do_not_block_designated_people(status, offset):
    with make_session() as db:
        make_squads(db, {1: "동원지정"})
        person = add_person(db, "allowed", "행정병", "3111101")
        day = date.today() + timedelta(days=offset)
        db.add(Postponement(person_id=person.military_number, type="hold", reason="test",
                            status=status, start_date=day, end_date=day))
        db.commit()
        assert confirm_assignment_selections(db, [(person.military_number, 1)])["total_assigned"] == 1


@pytest.mark.parametrize("change", ["hold", "delay", "position_cleared", "student"])
def test_status_or_position_change_releases_membership_without_changing_unrelated_history(change):
    with make_session() as db:
        make_squads(db, {1: "동원지정"})
        member = add_person(db, "member", "행정병", "3111101", squad_id=1)
        person = add_person(db, "changed", "행정병", "3111101")
        db.commit()
        confirm_assignment_selections(db, [(person.military_number, 1)])
        if change == "student":
            apply_mobilization_status_change(db, person, "학생예비군")
        else:
            if change == "position_cleared":
                person.position = None
            else:
                db.add(Postponement(person_id=person.military_number, type=change, reason="test",
                                    status="approved", start_date=date.today(), end_date=date.today()))
            recalculate_person(db, person.military_number)
        db.commit()
        assert person.squad_id is None
        assert member.squad_id == 1
        assert person.mobilization_status == ("학생예비군" if change == "student" else "동원지정")
        assert db.scalar(select(Assignment).where(Assignment.person_id == person.military_number)).status == "released"
        assert db.scalar(select(AuditLog).where(AuditLog.action == "assignment.release_ineligible"))
        assert reconcile_assignment_eligibility(db)["released_count"] == 0


def test_date_reconciliation_releases_a_newly_effective_approval():
    with make_session() as db:
        make_squads(db, {1: "동원지정"})
        person = add_person(db, "future", "행정병", "3111101", squad_id=1)
        tomorrow = date.today() + timedelta(days=1)
        db.add(Postponement(person_id=person.military_number, type="delay", reason="test",
                            status="approved", start_date=tomorrow, end_date=tomorrow))
        db.commit()
        assert reconcile_assignment_eligibility(db, today=date.today())["released_count"] == 0
        assert reconcile_assignment_eligibility(db, today=tomorrow)["released_count"] == 1
        assert person.squad_id is None


def test_suggest_position_for_specialty_accepts_readable_name_and_code() -> None:
    assert suggest_position_for_specialty("통신") == "통신병"
    assert suggest_position_for_specialty("의무") == "의무병"
    assert suggest_position_for_specialty("3111 101") == "행정병"
    assert suggest_position_for_specialty("171101") == "통신병"
    assert suggest_position_for_specialty("기타") is None


def test_army_reference_code_is_used_for_position_suggestion_and_ranking():
    assert suggest_position_for_specialty("1111 소총") == "소총수"
    assert suggest_position_for_specialty("M60기관총") == "기관총사수"
    assert classify_specialty("소총수", "1111") == "적소"
    with make_session() as db:
        other = add_person(db, "a-other", "소총수", "1112")
        exact = add_person(db, "z-exact", "소총수", "1111")
        db.commit()
        assert [item.person.military_number for item in rank_people([other, exact])] == ["z-exact", "a-other"]


def test_confirm_assignment_selections_persists_reviewed_squad_choice() -> None:
    db = make_session()
    make_squads(db, {1: "동원지정", 2: "동원지정"})
    actor = User(username="scheduler", password_hash="test-hash", role="scheduler")
    db.add(actor)
    db.flush()
    add_person(db, "reviewed", "행정병", "3111 101")
    db.commit()

    result = confirm_assignment_selections(
        db, [("reviewed", 2)], actor_user_id=actor.id, actor_label=actor.username,
    )

    assert result["total_assigned"] == 1
    assert db.get(Person, "reviewed").squad_id == 2
    assert db.get(Person, "reviewed").mobilization_status == "동원지정"
    assert training_plan(5, db.get(Person, "reviewed").mobilization_status, "육군", "하사") == [
        {"name": "동원훈련Ⅰ형", "hours": 28}
    ]
    assert db.scalars(select(Assignment)).one().squad_id == 2
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "assignment.confirm")).one()
    assert audit.user_id == actor.id
    assert audit.actor_label == actor.username
    db.close()


def test_rank_people_orders_infantry_by_year_then_drivers_by_license_then_riflemen_last() -> None:
    db = make_session()
    rows = {}
    for number, position, year, license_class, specialty in (
        ("rifle", "소총수", 4, None, "1111"),
        ("admin", "행정병", 1, None, "3111 101"),
        ("driver-small", "운전병", 4, "소형", None),
        ("inf-3", "보병", 3, None, None),
        ("driver-large", "운전병", 1, "대형", None),
        ("inf-4", "보병", 4, None, None),
    ):
        rows[number] = add_person(db, number, position, specialty, service_year=year)
        rows[number].rank, rows[number].driver_license_class = "병장", license_class
    corporal = add_person(db, "inf-corporal", "보병", None, service_year=4)
    corporal.rank = "상병"  # 보병 1순위는 병장만
    medic = add_person(db, "medic", "의무병", "411 101", service_year=5)
    medic.origin_type = "공중보건의출신"
    other_medic = add_person(db, "other-medic", "의무병", "411 101", service_year=5)
    db.commit()

    ranked = rank_people([*rows.values(), corporal])
    assert [item.person.military_number for item in ranked] == [
        "inf-4", "inf-3", "driver-large", "driver-small", "admin", "inf-corporal", "rifle",
    ]
    assert [item.priority for item in ranked] == [1, 1, 2, 2, 3, 3, 3]
    assert rank_people([other_medic, medic])[0].person.military_number == "medic"
    db.close()


def test_confirm_rejects_mixed_branch_squad() -> None:
    db = make_session()
    make_squads(db, {1: "5~6년차"})
    first = add_person(db, "first", "행정병", "3111 101")
    first.rank = "병장"
    db.commit()
    confirm_assignment_selections(db, [("first", 1)])
    second = add_person(db, "second", "행정병", "3111 101")
    second.rank, second.branch = "병장", "공군"
    db.commit()

    with pytest.raises(ValueError, match="군별 불일치"):
        confirm_assignment_selections(db, [("second", 1)])
    assert db.get(Person, "second").squad_id is None
    db.close()


def test_confirm_allows_navy_marine_mix_but_keeps_personnel_categories_separate() -> None:
    db = make_session()
    make_squads(db, {1: "7~8년차"})
    navy = add_person(db, "navy", "행정병", "3111 101", service_year=7)
    navy.rank, navy.branch = "병장", "해군"
    marine = add_person(db, "marine", "행정병", "3111 101", service_year=7)
    marine.rank, marine.branch = "병장", "해병대"
    db.commit()

    confirm_assignment_selections(db, [("navy", 1), ("marine", 1)])
    assert db.get(Person, "navy").squad_id == db.get(Person, "marine").squad_id == 1
    assert formation_group(navy, "7~8년차") == formation_group(marine, "7~8년차")

    nco = add_person(db, "nco", "행정병", "3111 101", service_year=7)
    nco.rank, nco.branch = "하사", "해군"
    db.commit()
    with pytest.raises(ValueError, match="인원 구분 불일치"):
        confirm_assignment_selections(db, [("nco", 1)])
    assert db.get(Person, "nco").squad_id is None
    db.close()


def test_recommend_squads_returns_partial_compatible_squads_first_then_empty_top_three() -> None:
    db = make_session()
    make_squads(db, {1: "5~6년차", 2: "5~6년차", 3: "5~6년차", 4: "5~6년차", 5: "5~6년차"})
    new_person = add_person(db, "new-person", "행정병", "3111 101")
    new_person.rank = "병장"
    member = add_person(db, "member", "통신병", "171 101", squad_id=1)
    member.rank = "병장"
    other = add_person(db, "other", "행정병", "3111 101", squad_id=2)
    other.rank, other.branch = "병장", "해군"
    db.commit()

    recommendations = recommend_squads_for_person(db, "new-person")

    assert [item["squad_id"] for item in recommendations] == [1, 3, 4]
    db.close()


def test_auto_fill_keeps_categories_and_groups_separate_without_changing_designation() -> None:
    db = make_session()
    root = make_squads(db, {1: "5~6년차", 2: "동원지정", 3: "동원지정"})
    first = add_person(db, "first", "행정병", "3111 101", squad_id=1)
    first.rank = "병장"
    second = add_person(db, "second", "행정병", "311 102", service_year=4)
    second.rank = "병장"
    add_person(db, "third", "통신병", "171 101")
    inactive = add_person(db, "inactive", "의무병", "411 101")
    inactive.status = "inactive"
    db.commit()

    preview, result = auto_fill(db, root)

    assert preview["excluded_by_reason"] == {"비활성": 1}
    assert {(row["military_number"], row["squad_id"]) for row in preview["assignments"]} == {
        ("second", 2), ("third", 3)}
    assert result["new_assignments"] == 2
    assert [db.get(Person, number).squad_id for number in ("first", "second", "third", "inactive")] == [1, 2, 3, None]
    assert all(len(groups) == 1 for groups in squad_groups(db).values())
    assert all(person.mobilization_status == "동원지정" for person in db.scalars(select(Person)))

    reset_assignment_pool(db)

    assert all(person.squad_id is None and person.mobilization_status == "동원지정"
               for person in db.scalars(select(Person)))
    db.close()


def test_auto_fill_separates_army_but_combines_navy_and_marine_groups() -> None:
    db = make_session()
    root = make_squads(db, {1: "동원지정", 2: "동원지정", 3: "동원지정"})
    for index in range(12):
        add_person(db, f"army-{index:02d}", "행정병", "3111 101", service_year=3)
    navy = add_person(db, "navy", "행정병", "3111 101", service_year=3)
    navy.branch = "해군"
    marine = add_person(db, "marine", "행정병", "3111 101", service_year=3)
    marine.branch = "해병대"
    db.commit()

    auto_fill(db, root)

    assert all(len(groups) == 1 for groups in squad_groups(db).values())
    assert db.get(Person, "navy").squad_id not in {db.get(Person, f"army-{index:02d}").squad_id for index in range(12)}
    assert db.get(Person, "navy").squad_id == db.get(Person, "marine").squad_id
    db.close()


def test_confirm_respects_squad_capacity() -> None:
    db = make_session()
    make_squads(db, {1: "동원지정"})
    for index in range(10):
        add_person(db, f"member-{index}", "행정병", "3111 101", squad_id=1)
    add_person(db, "eleventh", "행정병", "3111 101")
    add_person(db, "twelfth", "행정병", "3111 101")
    db.commit()

    with pytest.raises(ValueError, match="정원"):
        confirm_assignment_selections(db, [("eleventh", 1), ("twelfth", 1)])
    assert db.get(Person, "eleventh").squad_id is None  # 한 명이라도 넘으면 전체 취소

    confirm_assignment_selections(db, [("eleventh", 1)])
    assert db.get(Person, "eleventh").squad_id == 1


def test_confirm_fills_empty_squad_in_one_batch() -> None:
    db = make_session()
    make_squads(db, {1: "동원지정"})
    for index in range(11):
        add_person(db, f"new-{index}", "행정병", "3111 101")
    db.commit()

    result = confirm_assignment_selections(db, [(f"new-{index}", 1) for index in range(11)])
    assert result["total_assigned"] == 11


def test_recommend_skips_full_squads_and_explains_choice() -> None:
    db = make_session()
    make_squads(db, {1: "동원지정", 2: "동원지정"})
    for index in range(11):
        add_person(db, f"full-{index}", "행정병", "3111 101", squad_id=1)
    add_person(db, "admin", "소총수", "1111", squad_id=2)
    add_person(db, "signal", "소총수", "1111", squad_id=2)
    add_person(db, "new", "소총수", None)
    db.commit()

    recommendations = recommend_squads_for_person(db, "new")
    assert [item["squad_id"] for item in recommendations] == [2]
    assert recommendations[0]["reason"] == "동원지정 분대 · 부분 편성 · 현재 2/11명 · 빈자리 9석"


def test_zero_year_reservists_are_never_assigned() -> None:
    db = make_session()
    root = make_squads(db, {1: "동원지정"})
    add_person(db, "year-0", "행정병", "3111 101", service_year=0)
    add_person(db, "year-1", "행정병", "3111 101", service_year=1)
    db.commit()

    preview = formation_overview(db, root.id)
    assert preview["excluded_by_reason"] == {"0년차": 1}
    assert [row["military_number"] for row in preview["assignments"]] == ["year-1"]

    with pytest.raises(ValueError, match="0년차"):
        confirm_assignment_selections(db, [("year-0", 1)])
    assert db.get(Person, "year-0").squad_id is None
    db.close()
