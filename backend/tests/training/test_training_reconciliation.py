"""Overdue schedules, confirmed outcomes, and approved deferral reconciliation."""

from sqlalchemy import select
import pytest
from datetime import date, timedelta
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.api.reservists import list_prosecution_targets
from user.app.models.audit_log import AuditLog
from user.app.services.training import (
    all_training_progress,
    reconcile_due_training_absences,
    reconcile_all_due_training_absences,
    training_progress,
)
from user.app.models.education import Education
from user.app.models.training_schedule import TrainingSchedule, TrainingSession
from user.app.services.training_recalculation import DEFAULT_STATUS_POLICIES, _rounds_for_person
from backend.tests.support.database import make_session


def test_overdue_scheduled_type_i_remains_unconfirmed_and_not_prosecutable() -> None:
    db = make_session()
    person = Person(
        military_number="26-70200002", name="예정 훈련", branch="육군", rank="병장",
        service_year=1, position="소총수", mobilization_status="동원지정", status="active",
    )
    record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        scheduled_date=date(2026, 9, 1),
        training_type="동원훈련Ⅰ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
    )
    db.add_all([person, record])
    db.commit()

    progress = all_training_progress(db, person)[1]

    assert record.attendance_status == "scheduled"
    assert progress["prosecution_reason"] is None
    assert any("훈련 결과 미입력" in hint for hint in progress["review_hints"])
    assert db.scalars(select(AuditLog).where(AuditLog.record_id == record.id)).all() == []
    db.close()


def test_scheduled_training_is_not_absent_before_its_date() -> None:
    db = make_session()
    person = Person(
        military_number="26-70200003", name="예정 훈련", branch="육군", rank="병장",
        service_year=1, position="소총수", mobilization_status="동원지정", status="active",
    )
    record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        scheduled_date=date.today() + timedelta(days=1),
        training_type="동원훈련Ⅰ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
    )
    db.add_all([person, record])
    db.commit()

    progress = all_training_progress(db, person)[1]

    assert record.attendance_status == "scheduled"
    assert progress["prosecution_status"] is None
    assert progress["training_status"] == "훈련 예정"
    assert progress["round_escalated"] is False
    db.close()


def test_batch_reconciliation_reports_overdue_without_changing_attendance() -> None:
    db = make_session()
    overdue_person = Person(
        military_number="26-70200005", name="기한 경과", branch="육군", rank="병장",
        service_year=1, position="소총수", mobilization_status="동원지정", status="active",
    )
    future_person = Person(
        military_number="26-70200006", name="훈련 예정", branch="육군", rank="병장",
        service_year=1, position="소총수", mobilization_status="동원지정", status="active",
    )
    overdue_record = Education(
        person_id=overdue_person.military_number, education_year=1, training_year=2026,
        scheduled_date=date(2026, 10, 1), training_type="동원훈련Ⅰ형",
        attendance_status="scheduled", training_hours=0,
    )
    future_record = Education(
        person_id=future_person.military_number, education_year=1, training_year=2026,
        scheduled_date=date(2026, 10, 20), training_type="동원훈련Ⅰ형",
        attendance_status="scheduled", training_hours=0,
    )
    db.add_all([overdue_person, future_person, overdue_record, future_record])
    db.commit()

    changed = reconcile_all_due_training_absences(db, date(2026, 10, 10))

    assert changed == 1
    assert overdue_record.attendance_status == "scheduled"
    assert future_record.attendance_status == "scheduled"
    db.close()


def test_overdue_grace_starts_after_the_final_schedule_session() -> None:
    db = make_session()
    person = Person(
        military_number="26-OVERDUE-MULTIDAY", name="다일 훈련", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원지정", status="active",
    )
    schedule = TrainingSchedule(
        title="다일 훈련", training_type="동원훈련Ⅰ형", training_round=1,
        service_year=1, status="scheduled",
    )
    db.add_all([person, schedule])
    db.flush()
    db.add_all([
        TrainingSession(schedule_id=schedule.id, day_number=1, session_date=date(2026, 6, 1)),
        TrainingSession(schedule_id=schedule.id, day_number=2, session_date=date(2026, 6, 10)),
    ])
    record = Education(
        person_id=person.military_number, education_year=1, training_year=2026,
        scheduled_date=date(2026, 6, 1), schedule_id=schedule.id,
        training_type="동원훈련Ⅰ형", training_round=1,
        attendance_status="scheduled", training_hours=0,
    )
    db.add(record)
    db.flush()

    assert reconcile_due_training_absences(db, person, date(2026, 6, 17)) == 0
    assert reconcile_due_training_absences(db, person, date(2026, 6, 18)) == 1
    assert record.attendance_status == "scheduled"
    db.close()


def test_multiday_schedule_crossing_kst_new_year_uses_last_session_for_grace() -> None:
    db = make_session()
    person = Person(
        military_number="26-OVERDUE-KST-NEW-YEAR", name="연말 다일 훈련", branch="육군",
        rank="병장", service_year=1, mobilization_status="동원지정", status="active",
    )
    schedule = TrainingSchedule(
        title="연말 다일 훈련", training_type="동원훈련Ⅰ형", training_round=1,
        service_year=1, status="scheduled",
    )
    db.add_all([person, schedule])
    db.flush()
    db.add_all([
        TrainingSession(schedule_id=schedule.id, day_number=1, session_date=date(2026, 12, 31)),
        TrainingSession(schedule_id=schedule.id, day_number=2, session_date=date(2027, 1, 1)),
    ])
    record = Education(
        person_id=person.military_number, education_year=1, training_year=2026,
        scheduled_date=date(2026, 12, 31), schedule_id=schedule.id,
        training_type="동원훈련Ⅰ형", training_round=1,
        attendance_status="scheduled", training_hours=0,
    )
    db.add(record)
    db.flush()

    assert reconcile_due_training_absences(db, person, date(2027, 1, 8)) == 0
    assert reconcile_due_training_absences(db, person, date(2027, 1, 9)) == 1
    db.close()


def test_postponed_rounds_and_next_year_no_show_only_advance_that_year() -> None:
    db = make_session()
    person = Person(
        military_number="26-POSTPONED-ROUNDS-NEXT-YEAR", name="연기 후 무단불참",
        branch="육군", rank="병장", service_year=2,
        mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    prior_rounds = [
        Education(
            person_id=person.military_number, education_year=1, training_year=2025,
            training_type="기본훈련", training_round=round_number,
            attendance_status="연기", training_hours=0,
        )
        for round_number in (1, 2)
    ]
    attended_round = Education(
        person_id=person.military_number, education_year=1, training_year=2025,
        training_type="기본훈련", training_round=3,
        attendance_status="참석", training_hours=8,
    )
    next_year_absence = Education(
        person_id=person.military_number, education_year=2, training_year=2026,
        training_type="기본훈련", training_round=1,
        attendance_status="무단불참", training_hours=0, confirmed_by="확인자",
    )
    db.add_all([*prior_rounds, attended_round, next_year_absence])
    db.flush()
    db.add_all([
        Postponement(
            person_id=person.military_number, type="delay", reason="approved postponement",
            status="approved", training_year=2025, education_record_id=record.id,
        )
        for record in prior_rounds
    ])
    db.flush()

    recalculated_rounds = _rounds_for_person(
        db,
        person,
        [*prior_rounds, attended_round, next_year_absence],
        db.scalars(select(Postponement).where(
            Postponement.person_id == person.military_number,
        )).all(),
        DEFAULT_STATUS_POLICIES,
        all_training_progress(db, person),
    )
    progress = training_progress(db, person, 2)

    assert recalculated_rounds[(1, "기본훈련")] == 3
    assert recalculated_rounds[(2, "기본훈련")] == 2
    assert progress["round_escalated"] is True
    assert progress["prosecution_status"] is None
    assert person.military_number not in {
        item["military_number"] for item in list_prosecution_targets(db)
    }
    db.close()


@pytest.mark.parametrize(
    ("postponement_type", "expected_status"),
    [("delay", "postponed"), ("hold", "보류")],
)
def test_approved_postponement_or_hold_converts_overdue_schedule_without_prosecution(
    postponement_type: str, expected_status: str,
) -> None:
    db = make_session()
    person = Person(
        military_number="26-70200004", name="연기 훈련", branch="육군", rank="병장",
        service_year=1, position="소총수", mobilization_status="동원지정", status="active",
    )
    from user.app.models.postpoment import Postponement

    record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        scheduled_date=date(2026, 10, 1),
        training_type="동원훈련Ⅰ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
    )
    postponement = Postponement(
        person_id=person.military_number,
        type=postponement_type,
        reason="승인된 연기 또는 보류",
        status="approved",
        training_year=2026,
    )
    db.add_all([person, record, postponement])
    db.commit()

    progress = all_training_progress(db, person)[1]

    assert record.attendance_status == "scheduled"
    assert progress["prosecution_status"] is None
    db.close()
