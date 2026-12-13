from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app import models  # noqa: F401
from user.app.models.annual_status import AnnualStatus
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.training_recalculation import (
    TrainingCarryover,
    TrainingCarryoverResolution,
    TrainingRoundState,
    TrainingStatusPolicy,
    TrainingYearResult,
    TrainingRolloverRun,
)
from user.app.api.reservists import list_persons_with_training_summary, update_annual_status
from user.app.database import Base
from user.app.services.training_recalculation import (
    _hold_is_eligible,
    recalculate_ended_holds,
    recalculate_person,
    run_jan1_rollover,
    reconcile_scheduled_training,
    postponement_limit_warnings,
)
import user.app.services.training_recalculation as training_recalculation_service
from user.app.services.training import all_training_progress, training_progress


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def make_person(
    db: Session, service_year: int, status: str = "동원미지정", military_number: str | None = None
) -> Person:
    person = Person(
        military_number=military_number or f"recalc-{service_year}-{status}",
        name="재계산 테스트",
        branch="육군",
        rank="병장",
        service_year=service_year,
        position="소총수",
        mobilization_status=status,
        status="active",
    )
    db.add(person)
    db.flush()
    return person


def add_attendance(
    db: Session,
    person: Person,
    year: int,
    hours: int,
    training_type: str = "동원훈련Ⅱ형",
    source_kind: str = "attendance",
) -> Education:
    record = Education(
        person_id=person.military_number,
        education_year=year,
        training_year=2027 - (person.service_year - year),
        training_type=training_type,
        training_round=1,
        attendance_status="completed",
        training_hours=hours,
        source_kind=source_kind,
    )
    db.add(record)
    db.flush()
    return record


def test_closed_year_shortfall_is_one_origin_type_round_row(db: Session) -> None:
    person = make_person(db, 2)
    add_attendance(db, person, 1, 20)

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    carryovers = db.scalars(select(TrainingCarryover)).all()
    assert [(row.origin_year, row.training_type, row.origin_round, row.remaining_hours)
            for row in carryovers] == [(1, "동원훈련Ⅱ형", 1, 12)]


def test_shortfalls_from_years_and_types_are_not_merged(db: Session) -> None:
    person = make_person(db, 3)
    db.add(AnnualStatus(person_id=person.military_number, service_year=1, mobilization_status="동원지정"))
    add_attendance(db, person, 1, 20, "동원훈련Ⅰ형")
    add_attendance(db, person, 2, 20, "동원훈련Ⅱ형")

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    rows = db.scalars(select(TrainingCarryover).order_by(TrainingCarryover.origin_year)).all()
    assert [(row.origin_year, row.training_type, row.remaining_hours) for row in rows] == [
        (1, "동원훈련Ⅰ형", 8),
        (2, "동원훈련Ⅱ형", 12),
    ]


def test_roster_hours_summary_uses_backend_progress_and_keeps_carryover_separate(db: Session) -> None:
    person = make_person(db, 2, military_number="synthetic-roster-hours")
    record = add_attendance(db, person, 2, 28)
    record.training_round = 2
    record.attendance_status = "조기퇴소"
    db.add(TrainingYearResult(
        person_id=person.military_number,
        service_year=2,
        training_type="동원훈련Ⅱ형",
        required_hours=32,
        counted_hours=28,
        credited_hours=0,
        unmet_hours=4,
        carryover_status="open",
    ))
    db.add(TrainingCarryover(
        person_id=person.military_number,
        origin_year=1,
        training_type="동원훈련Ⅱ형",
        origin_round=1,
        current_round=2,
        original_hours=8,
        remaining_hours=8,
        status="open",
    ))
    db.flush()

    people = list_persons_with_training_summary(
        query_text=None,
        branch=None,
        rank=None,
        status=None,
        mobilization_status=None,
        platoon=None,
        category=None,
        assigned=None,
        db=db,
    )

    summary = people[0].training_hours_summary
    assert summary is not None
    assert summary.required_hours == 32
    assert summary.counted_hours == 28
    assert summary.recognized_hours == 28
    assert summary.carryover_hours == 8
    assert summary.unmet_required_hours == 4
    assert summary.remaining_hours == 12
    assert summary.training_status == "조기퇴소 · 2차"
    assert summary.is_incomplete


def test_later_attendance_resolves_oldest_carryover_and_links_record(db: Session) -> None:
    person = make_person(db, 3)
    later_record = add_attendance(db, person, 3, 56)
    add_attendance(db, person, 1, 20)
    add_attendance(db, person, 2, 20)

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    rows = db.scalars(select(TrainingCarryover).order_by(TrainingCarryover.origin_year)).all()
    assert [(row.origin_year, row.remaining_hours, row.status) for row in rows] == [
        (1, 0, "resolved"),
        (2, 0, "resolved"),
    ]
    links = db.scalars(select(TrainingCarryoverResolution).order_by(TrainingCarryoverResolution.carryover_id)).all()
    assert [(link.carryover_id, link.education_id, link.hours) for link in links] == [
        (rows[0].id, later_record.id, 12),
        (rows[1].id, later_record.id, 12),
    ]
    current_progress = all_training_progress(db, person)[3]
    current_results = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.service_year == 3,
    )).all()
    assert current_progress["required_hours"] == 32
    assert current_progress["completed_hours"] == 32
    assert current_progress["carryover_hours"] == 0
    assert current_progress["remaining_hours"] == 0
    assert current_progress["remaining_hours"] == sum(result.unmet_hours for result in current_results)


def test_current_year_shortfall_never_creates_carryover(db: Session) -> None:
    person = make_person(db, 2)

    recalculate_person(db, person.military_number, today=date(2027, 6, 1))

    rows = db.scalars(select(TrainingCarryover)).all()
    assert [(row.origin_year, row.remaining_hours) for row in rows] == [(1, 32)]
    current = db.scalars(select(TrainingYearResult).where(TrainingYearResult.service_year == 2)).all()
    assert current[0].unmet_hours == 32
    assert current[0].carryover_status == "none"


def test_completed_years_do_not_accumulate_resolved_legacy_carryover(db: Session) -> None:
    person = make_person(db, 4, "동원지정")
    for year in range(1, 4):
        add_attendance(db, person, year, 28, "동원훈련Ⅰ형")
    db.add(TrainingCarryover(
        person_id=person.military_number,
        origin_year=1,
        training_type="동원훈련Ⅰ형",
        origin_round=1,
        current_round=1,
        original_hours=28,
        remaining_hours=0,
        status="resolved",
        reason_code="no_longer_required",
    ))

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))
    progress = all_training_progress(db, person)

    assert [progress[year]["required_hours"] for year in range(1, 5)] == [28, 28, 28, 28]
    assert [progress[year]["completed_hours"] for year in range(1, 5)] == [28, 28, 28, 0]
    assert [progress[year]["remaining_hours"] for year in range(1, 5)] == [0, 0, 0, 28]


@pytest.mark.parametrize(
    ("status", "reason"),
    [(None, "missing_designated_status"), ("unrecognized", "unknown_mobilization_status")],
)
def test_unknown_designation_or_rule_creates_review_not_guessed_target(
    db: Session, status: str | None, reason: str
) -> None:
    person = make_person(db, 1, status or "해당없음")
    person.mobilization_status = status

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    review = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.training_type == "NEEDS_REVIEW",
    )).one()
    assert review.needs_review_reason == reason
    assert db.scalars(select(TrainingCarryover)).all() == []


def test_unknown_training_type_creates_machine_readable_review_row(db: Session) -> None:
    person = make_person(db, 1)
    db.add(Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        training_type="미등록 훈련 종류",
        training_round=1,
        attendance_status="completed",
        training_hours=8,
    ))

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    review = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.training_type == "NEEDS_REVIEW",
    )).one()
    assert review.needs_review_reason == "unknown_training_type"
    assert db.scalars(select(TrainingCarryover)).all() == []


def test_status_policy_table_can_credit_a_configured_complete_status(db: Session) -> None:
    person = make_person(db, 2)
    db.add(TrainingStatusPolicy(
        status_key="approved_credit",
        counts_hours=False,
        credits_hours=True,
        advances_round=False,
        confirmed_absence=False,
        enabled=True,
    ))
    db.add(Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="approved_credit",
        training_hours=8,
    ))

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    result = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.service_year == 1,
        TrainingYearResult.training_type == "동원훈련Ⅱ형",
    )).one()
    assert result.credited_hours == 8
    assert result.unmet_hours == 24


def test_recalculation_is_idempotent_and_ignores_estimated_hours(db: Session) -> None:
    person = make_person(db, 3)
    add_attendance(db, person, 1, 20)
    estimate = add_attendance(db, person, 3, 20, source_kind="estimated")

    first = recalculate_person(db, person.military_number, today=date(2027, 1, 2))
    first_snapshot = first["carryovers"]
    second = recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    assert second["carryovers"] == first_snapshot
    links = db.scalars(select(TrainingCarryoverResolution).where(
        TrainingCarryoverResolution.education_id == estimate.id,
    ).order_by(TrainingCarryoverResolution.hours)).all()
    assert links == []
    rows = db.scalars(select(TrainingCarryover).order_by(TrainingCarryover.origin_year)).all()
    assert [(row.origin_year, row.remaining_hours, row.status) for row in rows] == [
        (1, 12, "open"), (2, 32, "open"),
    ]
    current_result = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.service_year == 3,
        TrainingYearResult.training_type == "동원훈련Ⅱ형",
    )).one()
    assert current_result.counted_hours == 0
    assert current_result.unmet_hours == 32


def test_recalculation_is_stable_when_year_requests_arrive_in_different_orders(db: Session) -> None:
    first_person = make_person(db, 3, military_number="recalc-order-first")
    second_person = make_person(db, 3, military_number="recalc-order-second")
    for person in (first_person, second_person):
        add_attendance(db, person, 1, 20)
        add_attendance(db, person, 2, 20)

    recalculate_person(db, first_person.military_number, 2, today=date(2027, 1, 2))
    recalculate_person(db, first_person.military_number, 1, today=date(2027, 1, 2))
    recalculate_person(db, second_person.military_number, 1, today=date(2027, 1, 2))
    recalculate_person(db, second_person.military_number, 2, today=date(2027, 1, 2))

    def snapshot(person: Person) -> tuple[list[tuple], list[tuple]]:
        results = db.scalars(select(TrainingYearResult).where(
            TrainingYearResult.person_id == person.military_number,
        ).order_by(TrainingYearResult.service_year, TrainingYearResult.training_type)).all()
        carryovers = db.scalars(select(TrainingCarryover).where(
            TrainingCarryover.person_id == person.military_number,
        ).order_by(TrainingCarryover.origin_year, TrainingCarryover.training_type,
                   TrainingCarryover.origin_round)).all()
        return (
            [(row.service_year, row.training_type, row.required_hours, row.counted_hours,
              row.credited_hours, row.unmet_hours) for row in results],
            [(row.origin_year, row.training_type, row.origin_round, row.remaining_hours,
              row.current_round, row.status) for row in carryovers],
        )

    assert snapshot(first_person) == snapshot(second_person)


def test_jan1_rollover_uses_korea_calendar_boundary(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    import user.app.services.training_recalculation as recalculation

    person = make_person(db, 1, military_number="recalc-kst-boundary")
    utc_instant = datetime(2026, 12, 31, 15, 0, tzinfo=timezone.utc)
    korea_day = utc_instant.astimezone(ZoneInfo("Asia/Seoul")).date()
    assert korea_day == date(2027, 1, 1)

    monkeypatch.setattr(recalculation, "_today_korea", lambda: date(2026, 12, 31))
    db.commit()
    assert run_jan1_rollover(db) == 0
    assert person.service_year == 1

    monkeypatch.setattr(recalculation, "_today_korea", lambda: korea_day)
    assert run_jan1_rollover(db) == 1
    db.commit()
    assert person.service_year == 2


@pytest.mark.parametrize(("credited_hours", "expected_unmet"), [(8, 20), (28, 0)])
def test_approved_hold_credits_only_its_explicit_hours(
    db: Session, credited_hours: int, expected_unmet: int
) -> None:
    person = make_person(db, 2, "동원지정")
    record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        scheduled_date=date(2026, 6, 1),
        training_type="동원훈련Ⅰ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
    )
    db.add(record)
    db.flush()
    db.add(Postponement(
        person_id=person.military_number,
        type="hold",
        reason="법규보류 적용",
        status="approved",
        training_year=2026,
        education_record_id=record.id,
        start_date=date(2026, 5, 1),
        end_date=date(2026, 6, 30),
        credited_hours=credited_hours,
    ))

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    result = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.service_year == 1,
        TrainingYearResult.training_type == "동원훈련Ⅰ형",
    )).one()
    assert result.credited_hours == credited_hours
    assert result.unmet_hours == expected_unmet
    carryovers = db.scalars(select(TrainingCarryover).where(
        TrainingCarryover.person_id == person.military_number,
    )).all()
    assert sum(row.remaining_hours for row in carryovers) == expected_unmet


def test_illness_hold_requires_evidence_and_minimum_duration() -> None:
    hold = Postponement(
        person_id="illness-hold-test",
        type="hold",
        reason="질병 진단",
        status="approved",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 29),
    )

    assert _hold_is_eligible(hold) is False
    hold.source_file = "diagnosis.pdf"
    assert _hold_is_eligible(hold) is True
    hold.end_date = date(2026, 6, 28)
    assert _hold_is_eligible(hold) is False


@pytest.mark.parametrize("category", ["policy.long_illness", "statutory.overseas"])
@pytest.mark.parametrize(("linked", "status", "credited", "carry_type"), [
    (True, "approved", 8, "동원훈련Ⅰ형"),
    (False, "approved", 0, "동원훈련Ⅱ형"),
    (True, "pending", 0, "동원훈련Ⅰ형"),
])
def test_reviewed_hold_keeps_decided_type_with_short_application_period(
    db: Session, category: str, linked: bool, status: str, credited: int, carry_type: str,
) -> None:
    person = make_person(db, 2, "동원지정")
    record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        scheduled_date=date(2026, 6, 1),
        training_type="동원훈련Ⅰ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
    )
    db.add(record)
    db.flush()
    hold = Postponement(
        person_id=person.military_number,
        type="hold",
        reason="담당자가 확인한 보류 사유",
        category=category,
        status=status,
        training_year=2026,
        education_record_id=record.id,
        start_date=date(2026, 5, 20),
        end_date=date(2026, 6, 30),
        credited_hours=8,
        source_file="supporting-document.pdf",
        classifier_submission_id="qwen_" + "a" * 32 if linked else None,
    )
    db.add(hold)

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    result = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.service_year == 1,
        TrainingYearResult.training_type == "동원훈련Ⅰ형",
    )).one()
    assert result.credited_hours == credited
    assert result.unmet_hours == 28 - credited
    carryover = db.scalars(select(TrainingCarryover).where(
        TrainingCarryover.person_id == person.military_number,
        TrainingCarryover.origin_year == 1,
    )).one()
    assert carryover.training_type == carry_type
    assert carryover.remaining_hours == 28 - credited
    assert hold.type == "hold"
    assert hold.status == status


@pytest.mark.parametrize(("convert", "expected_type"), [
    (True, "동원훈련Ⅱ형"),
    (False, "동원훈련Ⅰ형"),
])
def test_type_i_deferral_conversion_is_switchable_and_traceable(
    db: Session, monkeypatch: pytest.MonkeyPatch, convert: bool, expected_type: str
) -> None:
    import user.app.services.training_recalculation as recalculation

    monkeypatch.setattr(recalculation, "TYPE1_DEFERRAL_CONVERTS_TO_TYPE2", convert)
    person = make_person(db, 2, "동원지정")
    record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        scheduled_date=date(2026, 6, 1),
        training_type="동원훈련Ⅰ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
    )
    db.add(record)
    db.flush()
    deferral = Postponement(
        person_id=person.military_number,
        type="delay",
        reason="승인된 연기",
        status="approved",
        training_year=2026,
        education_record_id=record.id,
    )
    db.add(deferral)

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    row = db.scalars(select(TrainingCarryover).where(
        TrainingCarryover.person_id == person.military_number,
        TrainingCarryover.origin_year == 1,
    )).one()
    assert row.training_type == expected_type
    assert row.converted_from_type == ("동원훈련Ⅰ형" if convert else None)
    if convert:
        states = db.scalars(select(recalculation.TrainingRoundState).where(
            recalculation.TrainingRoundState.person_id == person.military_number,
            recalculation.TrainingRoundState.training_type == expected_type,
        )).all()
        assert states == []


def test_revoked_deferral_restores_original_type_obligation(db: Session) -> None:
    person = make_person(db, 2, "동원지정")
    record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        scheduled_date=date(2026, 6, 1),
        training_type="동원훈련Ⅰ형",
        training_round=1,
        attendance_status="scheduled",
        training_hours=0,
    )
    db.add(record)
    db.flush()
    deferral = Postponement(
        person_id=person.military_number,
        type="delay",
        reason="승인된 연기",
        status="approved",
        training_year=2026,
        education_record_id=record.id,
    )
    db.add(deferral)
    recalculate_person(db, person.military_number, today=date(2027, 1, 2))
    deferral.status = "revoked"

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    rows = db.scalars(select(TrainingCarryover).where(
        TrainingCarryover.person_id == person.military_number,
        TrainingCarryover.remaining_hours > 0,
    )).all()
    assert [(row.training_type, row.remaining_hours) for row in rows] == [("동원훈련Ⅰ형", 28)]


def test_jan_first_rollover_is_once_only_and_updates_cached_year(db: Session) -> None:
    person = make_person(db, 1)
    db.commit()

    assert run_jan1_rollover(db, date(2027, 1, 1)) == 1
    db.commit()
    assert person.service_year == 2
    assert run_jan1_rollover(db, date(2027, 1, 1)) == 0
    db.commit()
    assert db.get(TrainingRolloverRun, 2027) is not None


@pytest.mark.parametrize("dated", [False, True])
def test_reviewed_rollover_catches_missed_jan1_and_releases_new_student(db: Session, dated):
    from user.app.models.assignment import Assignment
    from user.app.models.squad import Squad
    from user.app.services.formation_rollover import confirm_rollover, preview_rollover

    person = make_person(db, 1, "동원지정", "missed-rollover")
    if dated:
        person.discharge_date = date(2025, 6, 1)
    else:
        db.add(TrainingRolloverRun(calendar_year=2026))
    db.add(Squad(id=1, name="rollover"))
    person.squad_id = 1
    db.add(Assignment(person_id=person.military_number, squad_id=1, assigned_date=date(2026, 1, 1), status="assigned"))
    db.add(AnnualStatus(person_id=person.military_number, service_year=2, mobilization_status="학생예비군"))
    db.commit()
    reconcile_scheduled_training(db, date(2027, 1, 2))
    db.commit()
    assert person.service_year == 1
    assert person.squad_id == 1
    preview = preview_rollover(db, date(2027, 1, 2))
    assert [item["military_number"] for item in preview["releases"]] == [person.military_number]
    confirm_rollover(db, preview["preview_id"], None, "tester", date(2027, 1, 2))
    assert person.service_year == 2
    assert person.squad_id is None
    assert person.mobilization_status == "동원지정"
    assert db.scalar(select(Assignment.status).where(Assignment.person_id == person.military_number)) == "released"
    reconcile_scheduled_training(db, date(2027, 1, 3))
    db.commit()
    assert person.service_year == 2


def test_carryover_continues_through_year_nine_without_new_targets(db: Session) -> None:
    person = make_person(db, 9, "동원미지정")
    person.rank = "하사"
    imported = TrainingCarryover(
        person_id=person.military_number,
        origin_year=6,
        training_type="작계훈련",
        origin_round=1,
        current_round=1,
        original_hours=8,
        imported_hours=8,
        remaining_hours=8,
        status="open",
        reason_code="transfer_import",
    )
    db.add(imported)

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    assert imported.remaining_hours == 8
    assert db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.service_year.in_([7, 8, 9]),
        TrainingYearResult.required_hours > 0,
    )).all() == []


def test_completed_prior_year_ladder_does_not_carry_round_into_next_year(db: Session) -> None:
    person = make_person(db, 2)
    prior_rounds = [
        Education(
            person_id=person.military_number, education_year=1, training_year=2025,
            training_type="동원훈련Ⅱ형", training_round=round_number,
            attendance_status="연기" if round_number < 3 else "참석",
            training_hours=0 if round_number < 3 else 32,
            confirmed_by="approver" if round_number == 1 else None,
        )
        for round_number in (1, 2, 3)
    ]
    db.add_all(prior_rounds)
    db.flush()
    for record in prior_rounds[:2]:
        db.add(Postponement(
            person_id=person.military_number,
            type="delay",
            reason="승인 연기",
            status="approved",
            education_record_id=record.id,
            training_year=2025,
        ))
    db.add(Education(
        person_id=person.military_number, education_year=2, training_year=2026,
        training_type="동원훈련Ⅱ형", training_round=1,
        attendance_status="무단불참", training_hours=0, confirmed_by="approver",
    ))

    recalculate_person(db, person.military_number, today=date(2026, 10, 6))

    state = db.scalars(select(TrainingRoundState).where(
        TrainingRoundState.person_id == person.military_number,
        TrainingRoundState.training_type == "동원훈련Ⅱ형",
    )).one()
    assert state.current_round == 2


def test_unclassified_early_dismissal_keeps_current_round(db: Session) -> None:
    person = make_person(db, 1)
    db.add(Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="조기퇴소",
        training_hours=16,
    ))

    recalculate_person(db, person.military_number, today=date(2026, 10, 6))

    state = db.scalars(select(TrainingRoundState).where(
        TrainingRoundState.person_id == person.military_number,
        TrainingRoundState.training_type == "동원훈련Ⅱ형",
    )).one()
    result = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.service_year == 1,
        TrainingYearResult.training_type == "동원훈련Ⅱ형",
    )).one()
    assert state.current_round == 1
    assert result.unmet_hours == 16


def test_officer_early_dismissal_without_evidence_does_not_advance_round(db: Session) -> None:
    person = make_person(db, 1)
    person.rank = "하사"
    record = Education(
        person_id=person.military_number,
        education_year=1,
        training_year=2026,
        training_type="동원훈련Ⅱ형",
        training_round=1,
        attendance_status="조기퇴소",
        training_hours=28,
    )
    db.add(record)
    db.flush()

    rounds = training_recalculation_service._rounds_for_person(
        db,
        person,
        [record],
        [],
        training_recalculation_service._status_policy_map(db),
        [{"service_year": 0}, {"service_year": 1, "officer_type_ii_makeup": True}],
    )

    assert rounds[(1, "동원훈련Ⅱ형")] == 1


def test_deferral_warnings_count_only_approved_delays_at_configured_limits(db: Session) -> None:
    person = make_person(db, 3)
    for index in range(5):
        db.add(Postponement(
            person_id=person.military_number,
            type="delay",
            reason="시험" if index == 0 else "개인 사유",
            category="시험" if index == 0 else "기타",
            status="approved",
        ))
    db.add(Postponement(
        person_id=person.military_number,
        type="delay",
        reason="시험",
        category="시험",
        status="pending",
    ))

    assert postponement_limit_warnings(db, person.military_number, date(2027, 6, 1)) == []

    db.add(Postponement(
        person_id=person.military_number,
        type="delay",
        reason="시험",
        category="시험",
        status="approved",
    ))
    warnings = postponement_limit_warnings(db, person.military_number, date(2027, 6, 1))

    assert warnings == ["general_deferral_limit_reached", "mobilization_deferral_limit_reached"]


def test_eight_transfer_hours_complete_current_year_regardless_of_name(db: Session) -> None:
    person = make_person(db, 1)
    record = add_attendance(db, person, 1, 8, "작계훈련", source_kind="transfer")
    record.training_year = 2027

    recalculate_person(db, person.military_number, today=date(2027, 6, 1))

    result = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.service_year == 1,
        TrainingYearResult.training_type == "동원훈련Ⅱ형",
    )).one()
    assert result.unmet_hours == 0


def test_student_semester_eligibility_is_explicit_and_missing_data_is_review(db: Session) -> None:
    person = make_person(db, 1, "학생예비군")

    update_annual_status(
        person.military_number,
        1,
        {"mobilization_status": "학생예비군", "semester_completed": True},
        db,
    )
    eligible = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
    )).one()
    assert (eligible.training_type, eligible.required_hours) == ("기본훈련", 8)

    update_annual_status(
        person.military_number,
        1,
        {"semester_completed": None},
        db,
    )
    review = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.training_type == "NEEDS_REVIEW",
    )).one()
    assert review.needs_review_reason == "student_semester_data_missing"


def test_student_without_completed_semester_and_designation_needs_review(db: Session) -> None:
    person = make_person(db, 1, "학생예비군")
    db.add(AnnualStatus(
        person_id=person.military_number,
        service_year=1,
        mobilization_status="학생예비군",
        semester_completed=False,
    ))

    recalculate_person(db, person.military_number, today=date(2027, 1, 2))

    result = db.scalars(select(TrainingYearResult).where(
        TrainingYearResult.person_id == person.military_number,
        TrainingYearResult.service_year == 1,
    )).one()
    assert (result.training_type, result.required_hours) == ("NEEDS_REVIEW", 0)
    assert result.needs_review_reason == "missing_designated_status"
    progress = training_progress(db, person, 1)
    assert progress["target_hours"] == 0
    assert progress["training_status"] == "NEEDS_REVIEW"


def test_ended_hold_is_recalculated_once_by_the_scheduled_job(db: Session) -> None:
    person = make_person(db, 2)
    hold = Postponement(
        person_id=person.military_number,
        type="hold",
        reason="법규보류",
        status="approved",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 10, 4),
    )
    db.add(hold)
    db.flush()

    assert recalculate_ended_holds(db, date(2026, 10, 6)) == 1
    db.flush()
    assert hold.hold_ended_recalculated_at is not None
    assert recalculate_ended_holds(db, date(2026, 10, 6)) == 0
