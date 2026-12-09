from datetime import date, timedelta

import pytest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.models.assignment import Assignment
from user.app.models.education import Education
from user.app.models.organization import OrganizationNode
from user.app.models.audit_log import AuditLog
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.models.user import User
from user.app.services.assignment import (
    auto_assign_people,
    confirm_assignment_selections,
    fill_squad_positions,
    rank_candidates_for_position,
    recommend_squads_for_person,
    personnel_category,
    reset_assignment_pool,
    suggest_position_for_specialty,
    classify_specialty,
    reassign_person,
    reconcile_assignment_eligibility,
    eligible_assignment_people,
    formation_group,
    squad_capacity,
)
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


def add_person(
    db: Session,
    military_number: str,
    position: str,
    specialty: str | None,
    service_year: int = 5,
    squad_id: int | None = None,
) -> Person:
    person = Person(
        military_number=military_number,
        name=military_number,
        branch="육군",
        rank="하사",
        unit="test",
        specialty=specialty,
        service_year=service_year,
        position=position,
        mobilization_status="동원지정",
        status="active",
        squad_id=squad_id,
    )
    db.add(person)
    return person


def test_global_auto_fill_respects_configured_capacity():
    with make_session() as db:
        db.add(Squad(id=1, name="configured"))
        db.add(OrganizationNode(kind="squad", name="configured", squad_id=1, planned_strength=2))
        for index in range(12):
            add_person(db, f"capacity-{index:02d}", "행정병", "3111101")
        db.commit()
        assert auto_assign_people(db)["total_assigned"] == 12
        assert len(list(db.scalars(select(Person).where(Person.squad_id == 1)))) == 2
        for squad in db.scalars(select(Squad)):
            assert len(squad.persons) <= squad_capacity(db, squad.id)


def test_position_quota_filling_never_exceeds_configured_capacity():
    with make_session() as db:
        db.add(Squad(id=1, name="configured"))
        db.add(OrganizationNode(kind="squad", name="configured", squad_id=1, planned_strength=2))
        for index in range(12):
            add_person(db, f"quota-{index:02d}", "행정병", "3111101")
        db.commit()
        result = fill_squad_positions(db, 1, {"행정병": 12})
        assert result["total_assigned"] == 2
        assert result["total_shortfall"] == 10


@pytest.mark.parametrize("mode", ["manual", "auto", "quota", "move"])
def test_prosecution_review_never_blocks_or_changes_ranking_and_is_audited(mode, monkeypatch):
    import json
    from user.app.services import person_status

    with make_session() as db:
        db.add_all([Squad(id=1, name="first"), Squad(id=2, name="second")])
        flagged = add_person(db, "a-flagged", "행정병", "3111101", service_year=1)
        other = add_person(db, "b-other", "행정병", "3111101", service_year=1)
        db.commit()
        original_order = [candidate.person.military_number for candidate in rank_candidates_for_position([flagged, other], "행정병")]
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
            assert [candidate.person.military_number for candidate in rank_candidates_for_position([flagged, other], "행정병")] == original_order
        if mode == "auto":
            assert auto_assign_people(db)["total_assigned"] == 2
        elif mode == "quota":
            assert fill_squad_positions(db, 1, {"행정병": 2})["total_assigned"] == 2
        else:
            confirm_assignment_selections(db, [(flagged.military_number, 1)])
            if mode == "move":
                reassign_person(db, flagged.military_number, 2)
        assert flagged.squad_id is not None
        assert flagged.mobilization_status == "동원지정"
        audits = [json.loads(row.after_data) for row in db.scalars(select(AuditLog))
                  if row.after_data and "review_flagged_assignments" in row.after_data]
        assert any(data["review_only"] and data["review_warning"] == "고발 검토 대상"
                   and {"military_number": "a-flagged", "squad_id": flagged.squad_id}
                   in data["review_flagged_assignments"] for data in audits)


@pytest.mark.parametrize(("field", "value", "badge"), [
    ("status", "inactive", "비활성"),
    ("service_year", 0, "0년차"),
    ("service_year", None, "연차 미등록"),
    ("position", None, "직책 미등록"),
    ("mobilization_status", "학생예비군", "학생예비군"),
    ("mobilization_status", "일부보류", "보류"),
])
def test_periodic_maintenance_releases_every_basic_ineligibility_cause(field, value, badge):
    from user.app.models.training_recalculation import TrainingRolloverRun
    from user.app.services.person_status import operational_statuses
    from user.app.services.training_recalculation import reconcile_scheduled_training

    with make_session() as db:
        db.add(Squad(id=1, name="maintenance"))
        person = add_person(db, "maintenance", "행정병", "3111101")
        db.add(TrainingRolloverRun(calendar_year=2026))
        db.commit()
        confirm_assignment_selections(db, [(person.military_number, 1)])
        setattr(person, field, value)
        db.commit()
        assert "편성 확인 필요" in operational_statuses(db, [person], today=date(2026, 12, 3))[person.military_number]
        reconcile_scheduled_training(db, date(2026, 12, 3))
        db.commit()
        assert person.squad_id is None
        assert badge in operational_statuses(db, [person], today=date(2026, 12, 3))[person.military_number]
        assert db.scalar(select(Assignment.status).where(Assignment.person_id == person.military_number)) == "released"


def test_periodic_maintenance_catches_hold_start_and_expiry_without_reassigning():
    from user.app.models.training_recalculation import TrainingRolloverRun
    from user.app.services.person_status import operational_statuses
    from user.app.services.training_recalculation import reconcile_scheduled_training

    with make_session() as db:
        db.add(Squad(id=1, name="dated hold"))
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


def test_direct_import_mixed_position_membership_is_warned_and_released():
    from user.app.services.person_status import operational_statuses
    from user.app.services.training_recalculation import reconcile_scheduled_training
    from user.app.models.training_recalculation import TrainingRolloverRun

    with make_session() as db:
        db.add(Squad(id=1, name="imported mixed squad"))
        admin = add_person(db, "admin-import", "행정병", "3111101", squad_id=1)
        signal = add_person(db, "signal-import", "통신병", "171101", squad_id=1)
        db.add(TrainingRolloverRun(calendar_year=2026))
        db.commit()
        badges = operational_statuses(db, [admin, signal], today=date(2026, 12, 3))
        assert all("편성 확인 필요" in labels and "편성 완료" not in labels for labels in badges.values())
        reconcile_scheduled_training(db, date(2026, 12, 3))
        db.commit()
        assert admin.squad_id is None and signal.squad_id is None


@pytest.mark.parametrize("designation", ["동원지정", "동원미지정"])
@pytest.mark.parametrize("blocked", ["hold", "delay", "inactive", "zero", "student", "partial"])
def test_current_ineligible_people_are_excluded_from_all_assignment_paths(blocked, designation):
    with make_session() as db:
        db.add(Squad(id=1, name="test"))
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
        with pytest.raises(ValueError, match="eligible"):
            confirm_assignment_selections(db, [(person.military_number, 1)])
        assert fill_squad_positions(db, 1, {"행정병": 1})["total_assigned"] == 0
        assert auto_assign_people(db)["total_assigned"] == 0
        assert person.squad_id is None
        assert person.mobilization_status == stored


@pytest.mark.parametrize("mode", ["manual", "auto", "quota", "scoped"])
def test_designated_and_undesignated_people_can_share_a_compatible_squad(mode):
    from user.app.services.organization import assign_vacancies
    from user.app.services.person_status import operational_statuses

    with make_session() as db:
        db.add(Squad(id=1, name="mixed designation"))
        db.add(OrganizationNode(id=10, kind="root", name="test"))
        db.add(OrganizationNode(parent_id=10, kind="squad", name="test", squad_id=1, planned_strength=11))
        designated = add_person(db, "designated", "행정병", "3111101")
        undesignated = add_person(db, "undesignated", "행정병", "3111101")
        undesignated.mobilization_status = "동원미지정"
        db.commit()
        assert eligible_assignment_people(db, [designated, undesignated]) == [designated, undesignated]
        assert all("편성 가능" in labels for labels in operational_statuses(db, [designated, undesignated]).values())
        if mode == "manual":
            result = confirm_assignment_selections(db, [("designated", 1), ("undesignated", 1)])
        elif mode == "auto":
            result = auto_assign_people(db)
        elif mode == "quota":
            result = fill_squad_positions(db, 1, {"행정병": 2})
        else:
            result = assign_vacancies(db, 10)
            assert result["eligible_candidates"] == 2 and result["remaining_eligible"] == 0
            assert result["excluded_candidates"] == 0
        assert result["total_assigned"] == 2
        assert designated.squad_id == undesignated.squad_id == 1
        assert all("편성 완료" in labels and "편성 가능" not in labels
                   for labels in operational_statuses(db, [designated, undesignated]).values())
        assert undesignated.mobilization_status == "동원지정"


@pytest.mark.parametrize("designation", [None, "해당없음", "unknown"])
@pytest.mark.parametrize("mode", ["manual", "auto"])
def test_missing_or_unknown_designation_is_not_a_formation_condition(designation, mode):
    with make_session() as db:
        db.add(Squad(id=1, name="designation independent"))
        person = add_person(db, "allowed", "행정병", "3111101")
        person.mobilization_status = designation
        db.commit()
        result = confirm_assignment_selections(db, [("allowed", 1)]) if mode == "manual" else auto_assign_people(db)
        assert result["total_assigned"] == 1
        assert person.squad_id == 1
        assert person.mobilization_status == "동원지정"


def test_assignment_move_release_restores_both_designation_fields_and_audits():
    import json
    from user.app.models.annual_status import AnnualStatus
    from user.app.services.person_status import operational_statuses

    with make_session() as db:
        db.add_all([Squad(id=1, name="first"), Squad(id=2, name="second")])
        person = add_person(db, "roundtrip", "행정병", "3111101", service_year=2)
        person.mobilization_status = "동원미지정"
        db.add(AnnualStatus(person_id="roundtrip", service_year=2, mobilization_status="동원미지정"))
        db.commit()
        confirm_assignment_selections(db, [("roundtrip", 1)], actor_label="tester")
        assert person.mobilization_status == "동원지정"
        assert "동원 상태 확인 필요" not in operational_statuses(db, [person])["roundtrip"]
        log = db.scalars(select(AuditLog).where(AuditLog.action == "assignment.designation")).one()
        assert log.actor_label == "tester" and log.entity_key == "roundtrip"
        assert json.loads(log.before_data)["mobilization_status"] == "동원미지정"
        assert json.loads(log.after_data)["squad_id"] == 1
        reassign_person(db, "roundtrip", 2)
        reset_assignment_pool(db)
        assert person.mobilization_status == "동원미지정"
        assert db.get(AnnualStatus, ("roundtrip", 2)).mobilization_status == "동원미지정"
        assert "동원 상태 확인 필요" not in operational_statuses(db, [person])["roundtrip"]
        assert db.scalar(select(AuditLog.id).where(AuditLog.action == "assignment.designation_restore"))


def test_move_redesignates_a_later_manual_change_without_losing_original_status():
    with make_session() as db:
        db.add_all([Squad(id=1, name="first"), Squad(id=2, name="second")])
        person = add_person(db, "move", "행정병", "3111101", service_year=2)
        person.mobilization_status = "동원미지정"
        db.commit()
        confirm_assignment_selections(db, [("move", 1)])
        apply_mobilization_status_change(db, person, "동원미지정")
        db.commit()
        reassign_person(db, "move", 2)
        assert person.mobilization_status == "동원지정"
        reset_assignment_pool(db)
        assert person.mobilization_status == "동원미지정"


def test_missing_historical_status_is_not_invented_when_assigning():
    from user.app.services.training import load_training_inputs, mobilization_status_for_year

    with make_session() as db:
        db.add(Squad(id=1, name="unknown history"))
        person = add_person(db, "unknown-history", "행정병", "3111101", service_year=2)
        person.mobilization_status = None
        db.commit()
        confirm_assignment_selections(db, [("unknown-history", 1)])
        inputs = load_training_inputs(db, [person])["unknown-history"]
        assert mobilization_status_for_year(db, person, 1) is None
        assert mobilization_status_for_year(db, person, 1, inputs=inputs) is None
        reset_assignment_pool(db)
        assert person.mobilization_status is None


def test_existing_members_are_synchronized_once_and_restored_on_release():
    from sync_formation_designations import synchronize

    with make_session() as db:
        db.add(Squad(id=1, name="existing"))
        person = add_person(db, "existing-sync", "행정병", "3111101", service_year=2, squad_id=1)
        person.mobilization_status = "동원미지정"
        db.add(Assignment(person_id=person.military_number, squad_id=1,
                          assigned_date=date.today(), status="assigned"))
        db.commit()
        assert synchronize(db) == {"members": 1, "stored_changed": 1, "annual_changed": 1}
        db.commit()
        assert synchronize(db) == {"members": 1, "stored_changed": 0, "annual_changed": 0}
        assert person.squad_id == 1 and person.mobilization_status == "동원지정"
        reset_assignment_pool(db)
        assert person.mobilization_status == "동원미지정"


def test_restart_does_not_replace_restored_missing_designation(monkeypatch):
    from user.app import database
    from user.app.models.annual_status import AnnualStatus

    db = make_session()
    engine = db.get_bind()
    db.add(Squad(id=1, name="restart"))
    person = add_person(db, "restart", "행정병", "3111101", service_year=2)
    person.mobilization_status = None
    db.commit()
    confirm_assignment_selections(db, [("restart", 1)])
    reset_assignment_pool(db)
    db.close()
    monkeypatch.setattr(database, "engine", engine)
    database.init_db()
    with Session(engine) as check:
        assert check.get(Person, "restart").mobilization_status is None
        assert check.get(AnnualStatus, ("restart", 2)) is None


def test_assignment_preserves_prior_year_carryover_and_restores_missing_current_record():
    from user.app.models.annual_status import AnnualStatus
    from user.app.models.training_recalculation import TrainingCarryover

    with make_session() as db:
        db.add(Squad(id=1, name="carryover"))
        person = add_person(db, "carryover", "행정병", "3111101", service_year=2)
        person.rank = "병장"
        person.mobilization_status = "동원미지정"
        db.commit()
        recalculate_person(db, "carryover")
        db.commit()
        before = [(r.origin_year, r.training_type, r.remaining_hours)
                  for r in db.scalars(select(TrainingCarryover))]
        assert before
        confirm_assignment_selections(db, [("carryover", 1)])
        after = [(r.origin_year, r.training_type, r.remaining_hours)
                 for r in db.scalars(select(TrainingCarryover))]
        assert before == after
        from user.app.services.training import mobilization_status_for_year
        assert mobilization_status_for_year(db, person, 1) == "동원미지정"
        assert db.get(AnnualStatus, ("carryover", 2)).mobilization_status == "동원지정"
        reset_assignment_pool(db)
        assert person.mobilization_status == "동원미지정"
        assert db.get(AnnualStatus, ("carryover", 2)) is None


def test_assignment_keeps_existing_historical_calculations_and_allocations():
    from user.app.models.training_recalculation import (
        TrainingCarryover, TrainingCarryoverResolution, TrainingYearResult,
    )

    with make_session() as db:
        db.add(Squad(id=1, name="history"))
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
        before = (carryover.id, carryover.original_hours, carryover.remaining_hours, carryover.status,
                  previous.id, previous.required_hours, previous.unmet_hours, previous.recalculated_at)
        confirm_assignment_selections(db, [("history", 1)])
        after = (carryover.id, carryover.original_hours, carryover.remaining_hours, carryover.status,
                 previous.id, previous.required_hours, previous.unmet_hours, previous.recalculated_at)
        assert after == before
        assert db.scalars(select(TrainingCarryoverResolution)).one().hours == 8
        current = db.scalars(select(TrainingYearResult).where(
            TrainingYearResult.person_id == "history", TrainingYearResult.service_year == 2,
            TrainingYearResult.training_type == "동원훈련Ⅰ형",
        )).one()
        assert current.required_hours == 28 and current.unmet_hours == 28
        reset_assignment_pool(db)
        assert (carryover.id, carryover.original_hours, carryover.remaining_hours, carryover.status,
                previous.id, previous.required_hours, previous.unmet_hours, previous.recalculated_at) == before
        assert db.scalars(select(TrainingCarryoverResolution)).one().hours == 8


def test_rollover_restores_current_year_without_rewriting_assignment_year():
    from user.app.models.annual_status import AnnualStatus

    with make_session() as db:
        db.add(Squad(id=1, name="rollover"))
        person = add_person(db, "rollover", "행정병", "3111101", service_year=2)
        person.mobilization_status = "동원미지정"
        db.add(AnnualStatus(person_id="rollover", service_year=2, mobilization_status="동원미지정"))
        db.commit()
        confirm_assignment_selections(db, [("rollover", 1)])
        person.service_year = 3
        db.commit()
        reset_assignment_pool(db)
        assert db.get(AnnualStatus, ("rollover", 2)).mobilization_status == "동원지정"
        assert db.get(AnnualStatus, ("rollover", 3)) is None


def test_later_student_change_releases_and_restores_assignment_changed_designation():
    with make_session() as db:
        db.add(Squad(id=1, name="later change"))
        person = add_person(db, "later", "행정병", "3111101", service_year=2)
        person.mobilization_status = "동원미지정"
        db.commit()
        confirm_assignment_selections(db, [("later", 1)])
        apply_mobilization_status_change(db, person, "학생예비군")
        db.commit()
        assert person.squad_id is None
        assert person.mobilization_status == "학생예비군"


def test_assignment_recalculation_failure_rolls_back_everything(monkeypatch):
    from user.app.models.annual_status import AnnualStatus
    from user.app.models.formation_designation import FormationDesignation
    from user.app.services import training_recalculation

    with make_session() as db:
        db.add(Squad(id=1, name="rollback"))
        person = add_person(db, "rollback", "행정병", "3111101", service_year=2)
        person.mobilization_status = "동원미지정"
        db.commit()
        def fail(*args, **kwargs):
            raise RuntimeError("recalculation failed")
        monkeypatch.setattr(training_recalculation, "recalculate_person", fail)
        with pytest.raises(RuntimeError, match="recalculation failed"):
            confirm_assignment_selections(db, [("rollback", 1)])
        assert person.squad_id is None and person.mobilization_status == "동원미지정"
        assert db.get(FormationDesignation, "rollback") is None
        assert db.get(AnnualStatus, ("rollback", 2)) is None
        assert db.scalar(select(Assignment.id)) is None


def test_release_does_not_delete_a_later_semester_record():
    from user.app.models.annual_status import AnnualStatus

    with make_session() as db:
        db.add(Squad(id=1, name="semester"))
        person = add_person(db, "semester", "행정병", "3111101", service_year=2)
        person.mobilization_status = "동원미지정"
        db.commit()
        confirm_assignment_selections(db, [("semester", 1)])
        db.get(AnnualStatus, ("semester", 2)).semester_completed = True
        db.commit()
        with pytest.raises(ValueError, match="학기 이수"):
            reset_assignment_pool(db)
        assert person.squad_id == 1
        assert db.get(AnnualStatus, ("semester", 2)).semester_completed is True


@pytest.mark.parametrize(("before", "after"), [("동원지정", "동원미지정"), ("동원미지정", "동원지정")])
def test_designation_change_preserves_membership_and_training_history(before, after):
    from user.app.services.person_status import operational_statuses
    from user.app.services.training_recalculation import reconcile_scheduled_training

    with make_session() as db:
        db.add(Squad(id=1, name="existing"))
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
        assert "편성 완료" in operational_statuses(db, [person])["existing"]
        assert not db.scalar(select(AuditLog.id).where(AuditLog.action == "assignment.release_ineligible"))


def test_manual_assignment_and_reassignment_cannot_mix_positions():
    with make_session() as db:
        db.add_all([Squad(id=1, name="admin"), Squad(id=2, name="signal")])
        admin = add_person(db, "admin", "행정병", "3111101", squad_id=1)
        signal = add_person(db, "signal", "통신병", "171101")
        admin.mobilization_status = signal.mobilization_status = "동원지정"
        db.commit()
        assert [item["squad_id"] for item in recommend_squads_for_person(db, "signal")] == [2]
        with pytest.raises(ValueError, match="직책"):
            confirm_assignment_selections(db, [("signal", 1)])
        confirm_assignment_selections(db, [("signal", 2)])
        with pytest.raises(ValueError, match="직책"):
            reassign_person(db, "signal", 1)
        assert signal.squad_id == 2


@pytest.mark.parametrize("status,offset", [("pending", 0), ("approved", -2), ("approved", 2)])
def test_pending_expired_and_future_reviews_do_not_block_designated_people(status, offset):
    with make_session() as db:
        db.add(Squad(id=1, name="test"))
        person = add_person(db, "allowed", "행정병", "3111101")
        person.mobilization_status = "동원지정"
        day = date.today() + timedelta(days=offset)
        db.add(Postponement(person_id=person.military_number, type="hold", reason="test",
                            status=status, start_date=day, end_date=day))
        db.commit()
        assert confirm_assignment_selections(db, [(person.military_number, 1)])["total_assigned"] == 1


@pytest.mark.parametrize("change", ["hold", "delay", "position", "student"])
def test_status_or_position_change_releases_membership_without_changing_unrelated_history(change):
    with make_session() as db:
        db.add(Squad(id=1, name="test"))
        member = add_person(db, "member", "행정병", "3111101", squad_id=1)
        person = add_person(db, "changed", "행정병", "3111101")
        member.mobilization_status = person.mobilization_status = "동원지정"
        db.commit()
        confirm_assignment_selections(db, [(person.military_number, 1)])
        if change == "student":
            apply_mobilization_status_change(db, person, "학생예비군")
        else:
            if change == "position":
                person.position, person.specialty = "통신병", "171101"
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


def test_reconciliation_releases_mixed_positions_and_preserves_designation_and_assignment_history():
    with make_session() as db:
        db.add(Squad(id=1, name="legacy mixed squad"))
        for number, position, code in (("admin", "행정병", "3111101"), ("signal", "통신병", "171101")):
            add_person(db, number, position, code, squad_id=1)
            db.add(Assignment(person_id=number, squad_id=1, assigned_date=date.today(), status="assigned"))
        db.commit()
        assert reconcile_assignment_eligibility(db)["released_count"] == 2
        db.commit()
        assert all(person.squad_id is None and person.mobilization_status == "동원지정"
                   for person in db.scalars(select(Person)))
        assert len(db.scalars(select(Assignment)).all()) == 2
        assert all(row.status == "released" for row in db.scalars(select(Assignment)))
        assert reconcile_assignment_eligibility(db)["released_count"] == 0


def test_date_reconciliation_releases_a_newly_effective_approval():
    with make_session() as db:
        db.add(Squad(id=1, name="test"))
        person = add_person(db, "future", "행정병", "3111101", squad_id=1)
        tomorrow = date.today() + timedelta(days=1)
        db.add(Postponement(person_id=person.military_number, type="delay", reason="test",
                            status="approved", start_date=tomorrow, end_date=tomorrow))
        db.commit()
        assert reconcile_assignment_eligibility(db, today=date.today())["released_count"] == 0
        assert reconcile_assignment_eligibility(db, today=tomorrow)["released_count"] == 1
        assert person.squad_id is None


def test_fill_squad_positions_consumes_pool_and_reports_shortfall() -> None:
    db = make_session()
    db.add_all([
        Squad(id=1, name="편성 대상", description="test"),
        Squad(id=2, name="기존 분대", description="test"),
    ])
    add_person(db, "exact-admin", "행정병", "3111 101", service_year=5)
    add_person(db, "fallback-admin", "행정병", "999 999", service_year=6)
    add_person(db, "other-admin", "행정병", None, service_year=5)
    add_person(db, "assigned-admin", "행정병", "3111 101", service_year=6, squad_id=2)
    add_person(db, "signal", "통신병", "171 101", service_year=5)
    db.commit()

    result = fill_squad_positions(
        db,
        1,
        {"행정병": 4},
    )

    assert result["positions"]["행정병"]["assigned"] == [
        {"military_number": "exact-admin", "name": "exact-admin"},
        {"military_number": "fallback-admin", "name": "fallback-admin"},
        {"military_number": "other-admin", "name": "other-admin"},
    ]
    assert result["positions"]["행정병"]["shortfall"] == 1
    assert result["total_assigned"] == 3
    assert result["total_shortfall"] == 1

    assigned = db.scalars(select(Assignment).order_by(Assignment.id)).all()
    assert [item.person_id for item in assigned] == [
        "exact-admin",
        "fallback-admin",
        "other-admin",
    ]
    assert len({item.person_id for item in assigned}) == len(assigned)
    assert db.get(Person, "assigned-admin").squad_id == 2
    assert db.get(Person, "exact-admin").squad_id == 1
    assert db.get(Person, "signal").squad_id is None
    assert all(item.assigned_date == date.today() for item in assigned)
    db.close()


def test_fill_squad_positions_rejects_mixed_position_quotas_atomically() -> None:
    db = make_session()
    db.add(Squad(id=1, name="편성 대상", description="test"))
    add_person(db, "admin", "행정병", "3111 101")
    add_person(db, "signal", "통신병", "171 101")
    db.commit()

    with pytest.raises(ValueError, match="직책"):
        fill_squad_positions(db, 1, {"통신병": 1, "행정병": 1})
    assert db.scalars(select(Assignment)).all() == []
    db.close()


def test_suggest_position_for_specialty_accepts_readable_name_and_code() -> None:
    assert suggest_position_for_specialty("통신") == "통신병"
    assert suggest_position_for_specialty("의무") == "의무병"
    assert suggest_position_for_specialty("3111 101") == "행정병"
    assert suggest_position_for_specialty("171101") == "통신병"
    assert suggest_position_for_specialty("기타") is None


def test_army_reference_code_is_used_for_position_suggestion_and_assignment_priority():
    assert suggest_position_for_specialty("1111 소총") == "소총수"
    assert suggest_position_for_specialty("M60기관총") == "기관총사수"
    assert classify_specialty("소총수", "1111") == "적소"
    with make_session() as db:
        db.add(Squad(id=1, name="test"))
        add_person(db, "a-other", "소총수", "1112")
        add_person(db, "z-exact", "소총수", "1111")
        db.commit()
        result = fill_squad_positions(db, 1, {"소총수": 1})
        assert result["positions"]["소총수"]["assigned"] == [{"military_number": "z-exact", "name": "z-exact"}]
        assert db.get(Person, "a-other").squad_id is None
        assert db.get(Person, "z-exact").squad_id == 1


def test_confirm_assignment_selections_persists_reviewed_squad_choice() -> None:
    db = make_session()
    db.add_all([Squad(id=1, name="1분대"), Squad(id=2, name="2분대")])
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


def test_rank_candidates_prioritizes_soldier_year_and_public_health_medic() -> None:
    db = make_session()
    older_soldier = add_person(db, "older-soldier", "행정병", "3111 101", service_year=4)
    priority_soldier = add_person(db, "priority-soldier", "행정병", "999 999", service_year=5)
    older_soldier.rank = "병장"
    priority_soldier.rank = "병장"
    medic = add_person(db, "medic", "의무병", "411 101", service_year=5)
    medic.origin_type = "공중보건의출신"
    other_medic = add_person(db, "other-medic", "의무병", "411 101", service_year=5)
    db.commit()

    admin_ranked = rank_candidates_for_position([older_soldier, priority_soldier], "행정병")
    medic_ranked = rank_candidates_for_position([other_medic, medic], "의무병")

    assert admin_ranked[0].person.military_number == "priority-soldier"
    assert medic_ranked[0].person.military_number == "medic"
    db.close()


def test_confirm_rejects_mixed_branch_or_personnel_category_squad() -> None:
    db = make_session()
    db.add(Squad(id=1, name="육군 병사 분대"))
    first = add_person(db, "first", "행정병", "3111 101")
    first.rank = "병장"
    db.commit()
    confirm_assignment_selections(db, [("first", 1)])
    second = add_person(db, "second", "행정병", "3111 101")
    second.branch = "공군"
    db.commit()

    try:
        confirm_assignment_selections(db, [("second", 1)])
        raise AssertionError("mixed squad assignment should fail")
    except ValueError as error:
        assert "cannot mix" in str(error)
    db.close()


def test_confirm_allows_navy_marine_mix_but_keeps_personnel_categories_separate() -> None:
    db = make_session()
    db.add(Squad(id=1, name="해군·해병대 병사 분대"))
    navy = add_person(db, "navy", "행정병", "3111 101")
    navy.rank, navy.branch = "병장", "해군"
    marine = add_person(db, "marine", "행정병", "3111 101")
    marine.rank, marine.branch = "병장", "해병대"
    db.commit()

    confirm_assignment_selections(db, [("navy", 1), ("marine", 1)])
    assert db.get(Person, "navy").squad_id == db.get(Person, "marine").squad_id == 1
    assert formation_group(db.get(Person, "navy")) == formation_group(db.get(Person, "marine"))

    nco = add_person(db, "nco", "행정병", "3111 101")
    nco.rank, nco.branch = "하사", "해군"
    db.commit()
    with pytest.raises(ValueError, match="cannot mix"):
        confirm_assignment_selections(db, [("nco", 1)])
    assert db.get(Person, "nco").squad_id is None
    db.close()


def test_recommend_squads_returns_only_compatible_top_three() -> None:
    db = make_session()
    db.add_all([Squad(id=1, name="육군 병사 1"), Squad(id=2, name="해군 병사 1"), Squad(id=3, name="육군 병사 2"), Squad(id=4, name="육군 병사 3")])
    new_person = add_person(db, "new-person", "행정병", "3111 101")
    new_person.rank = "병장"
    member = add_person(db, "member", "통신병", "171 101", squad_id=1)
    member.rank = "병장"
    member.branch = "육군"
    other = add_person(db, "other", "행정병", "3111 101", squad_id=2)
    other.rank = "병장"
    other.branch = "해군"
    db.commit()

    recommendations = recommend_squads_for_person(db, "new-person")

    assert [item["squad_id"] for item in recommendations] == [3, 4]
    db.close()


def test_auto_assign_resets_everyone_and_keeps_branch_category_groups_separate() -> None:
    db = make_session()
    db.add_all([Squad(id=1, name="1분대"), Squad(id=2, name="2분대")])
    first = add_person(db, "first", "행정병", "3111 101", squad_id=1)
    first.rank = "병장"
    second = add_person(db, "second", "행정병", "311 102", service_year=4)
    second.rank = "병장"
    third = add_person(db, "third", "통신병", "171 101")
    third.rank = "하사"
    inactive = add_person(db, "inactive", "의무병", "411 101", squad_id=1)
    inactive.status = "on_leave"
    db.commit()

    result = auto_assign_people(db)

    assert result["total_assigned"] == 3
    assert db.get(Person, "inactive").squad_id is None
    assigned_groups = {
        squad_id: {
            formation_group(person)
            for person in db.scalars(select(Person).where(Person.squad_id == squad_id)).all()
        }
        for squad_id in db.scalars(select(Squad.id))
    }
    assert all(len(groups) <= 1 for groups in assigned_groups.values())
    # First/second have different year bands; third also differs by category and role.
    assert len({db.get(Person, number).squad_id for number in ("first", "second", "third")}) == 3
    assert db.get(Person, "first").mobilization_status == "동원지정"
    assert db.get(Person, "second").mobilization_status == "동원지정"
    assert db.get(Person, "third").mobilization_status == "동원지정"
    assert db.get(Person, "inactive").mobilization_status == "동원지정"

    reset_assignment_pool(db)

    assert all(person.squad_id is None for person in db.scalars(select(Person)).all())
    assert all(person.mobilization_status == "동원지정"
               for person in db.scalars(select(Person)).all())
    db.close()


def test_auto_assign_creates_overflow_squads_for_unassigned_people() -> None:
    db = make_session()
    db.add(Squad(id=1, name="1분대"))
    for index in range(13):
        add_person(db, f"overflow-{index:02d}", "행정병", "3111 101", service_year=3)
    db.commit()

    result = auto_assign_people(db)

    assert result["total_assigned"] == 13
    assert db.scalar(select(Squad).where(Squad.name == "자동편성 2분대")) is not None
    assert [
        len(db.scalars(select(Person).where(Person.squad_id == squad.id)).all())
        for squad in db.scalars(select(Squad).order_by(Squad.id)).all()
    ] == [11, 2]
    db.close()


def test_auto_assign_separates_army_but_combines_navy_and_marine_groups() -> None:
    db = make_session()
    db.add(Squad(id=1, name="1분대"))
    for index in range(12):
        add_person(db, f"army-{index:02d}", "행정병", "3111 101", service_year=3)
    navy = add_person(db, "navy", "행정병", "3111 101", service_year=3)
    navy.branch = "해군"
    marine = add_person(db, "marine", "행정병", "3111 101", service_year=3)
    marine.branch = "해병대"
    db.commit()

    auto_assign_people(db)

    squad_groups = {
        squad.id: {formation_group(person)
                   for person in db.scalars(select(Person).where(Person.squad_id == squad.id)).all()}
        for squad in db.scalars(select(Squad).order_by(Squad.id)).all()
    }
    assert all(len(groups) <= 1 for groups in squad_groups.values())
    assert db.get(Person, "navy").squad_id != db.get(Person, "army-00").squad_id
    assert db.get(Person, "navy").squad_id == db.get(Person, "marine").squad_id
    db.close()


def test_confirm_respects_squad_capacity() -> None:
    db = make_session()
    db.add(Squad(id=1, name="1분대"))
    for index in range(10):
        add_person(db, f"member-{index}", "행정병", "3111 101", squad_id=1)
    add_person(db, "eleventh", "행정병", "3111 101")
    add_person(db, "twelfth", "행정병", "3111 101")
    db.commit()

    try:
        confirm_assignment_selections(db, [("eleventh", 1), ("twelfth", 1)])
    except ValueError as error:
        assert "정원" in str(error)
    else:
        raise AssertionError("정원을 넘는 편성이 허용됨")
    assert db.get(Person, "eleventh").squad_id is None  # 한 명이라도 넘으면 전체 취소

    confirm_assignment_selections(db, [("eleventh", 1)])
    assert db.get(Person, "eleventh").squad_id == 1


def test_confirm_fills_empty_squad_in_one_batch() -> None:
    db = make_session()
    db.add(Squad(id=1, name="1분대"))
    for index in range(11):
        add_person(db, f"new-{index}", "행정병", "3111 101")
    db.commit()

    result = confirm_assignment_selections(db, [(f"new-{index}", 1) for index in range(11)])
    assert result["total_assigned"] == 11


def test_recommend_skips_full_squads_and_shows_positions() -> None:
    db = make_session()
    db.add_all([Squad(id=1, name="가득 찬 분대"), Squad(id=2, name="빈자리 분대")])
    for index in range(11):
        add_person(db, f"full-{index}", "행정병", "3111 101", squad_id=1)
    add_person(db, "admin", "소총수", "1111", squad_id=2)
    add_person(db, "signal", "소총수", "1111", squad_id=2)
    add_person(db, "new", "소총수", None)
    db.commit()

    recommendations = recommend_squads_for_person(db, "new")
    assert [item["squad_id"] for item in recommendations] == [2]
    assert recommendations[0]["reason"] == "군별·인원 구분·직책·연차 구간 호환 · 현재 2/11명 · 빈자리 9석"


def test_zero_year_reservists_are_never_assigned() -> None:
    db = make_session()
    db.add(Squad(id=1, name="1분대"))
    add_person(db, "year-0", "행정병", "3111 101", service_year=0)
    add_person(db, "year-1", "행정병", "3111 101", service_year=1)
    db.commit()

    fill_squad_positions(db, 1, {"행정병": 2})
    assert db.get(Person, "year-0").squad_id is None
    assert db.get(Person, "year-1").squad_id == 1

    reset_assignment_pool(db)
    auto_assign_people(db)
    assert db.get(Person, "year-0").squad_id is None
    assert db.get(Person, "year-1").squad_id is not None

    reset_assignment_pool(db)
    try:
        confirm_assignment_selections(db, [("year-0", 1)])
    except ValueError as error:
        assert "0년차" in str(error)
    else:
        raise AssertionError("0년차 편성이 허용됨")
    db.close()
