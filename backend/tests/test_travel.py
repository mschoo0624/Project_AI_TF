"""출귀국·선원·승무원 판정과 훈련 계산 반영. 메모리 DB만 사용합니다."""
from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from user.app.database import Base
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.training_recalculation import TrainingYearResult
from user.app.models.training_schedule import TrainingSchedule, TrainingSession
from user.app.models.travel import TravelDecision
from user.app.models.travel_record import TravelRecord
from user.app.services import travel_tasks as travel
from user.app.services import travel_rules as rules
from user.app.services.training_recalculation import _hold_is_eligible, postponement_limit_warnings

TODAY = travel.today_korea()
PID = "T-1"


def days(offset):
    return TODAY + timedelta(days=offset)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    from user.app import models  # noqa: F401
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Person(military_number=PID, name="대상자", branch="육군", rank="병장", position="소총병",
                           service_year=2, mobilization_status="동원미지정", status="active"))
        session.commit()
        yield session


def record(db, start, end=None, kind="stay", **extra):
    row = TravelRecord(person_id=PID, kind=kind, start_date=start, end_date=end, **extra)
    db.add(row)
    db.commit()
    return row


def training(db, start, length=1, round_=1, status="scheduled", kind="동원훈련Ⅱ형", **extra):
    schedule = TrainingSchedule(title="훈련", training_type=kind, training_round=round_, service_year=2,
                                sessions=[TrainingSession(day_number=n + 1, session_date=start + timedelta(days=n))
                                          for n in range(length)])
    db.add(schedule)
    db.flush()
    row = Education(person_id=PID, education_year=2, training_year=start.year, scheduled_date=start,
                    schedule_id=schedule.id, training_type=kind, training_round=round_,
                    attendance_status=status, **extra)
    db.add(row)
    db.commit()
    return row


def tasks(db, today=TODAY):
    states = travel.load_states(db, [PID])
    return travel.person_tasks(states[PID], today)


def kinds(db, today=TODAY):
    return sorted(task["type"] for task in tasks(db, today))


def confirm(db, task_type, today=TODAY):
    task = next(item for item in tasks(db, today) if item["type"] == task_type)
    travel.confirm_task(db, task["key"], task["signature"], "", "담당자", None, today=today)
    db.commit()


def approved(db):
    return sorted((row.category, row.education_record_id) for row in
                  db.scalars(select(Postponement).where(Postponement.status == "approved")))


def chain_of(*spans, kind="stay"):
    rows = [TravelRecord(id=n + 1, person_id=PID, kind=kind, start_date=a, end_date=b) for n, (a, b) in enumerate(spans)]
    return rules.build_chains(rows)


def test_reentry_within_14_domestic_days_is_merged_but_15_is_not():
    first = (date(2026, 5, 1), date(2026, 6, 1))
    assert len(chain_of(first, (date(2026, 6, 16), None))) == 1  # 국내 14일
    assert len(chain_of(first, (date(2026, 6, 17), None))) == 2  # 국내 15일


def test_days_include_both_ends_and_skip_domestic_days_across_three_trips():
    chains = chain_of((date(2026, 1, 1), date(2026, 1, 10)), (date(2026, 1, 15), date(2026, 1, 24)),
                      (date(2026, 1, 24), date(2026, 1, 31)))
    assert len(chains) == 1
    assert rules.stay_days(chains[0], TODAY) == 10 + 10 + 7  # 맞닿은 하루는 한 번만


def test_hold_appears_on_day_365_not_364(db):
    record(db, days(-363))
    assert "hold" not in kinds(db)
    assert kinds(db, days(1)) == ["hold"]


def test_reach_date_matches_day_365():
    chain = chain_of((date(2025, 12, 1), None))[0]
    assert rules.hold_reach_date(chain, date(2026, 6, 1)) == date(2026, 11, 30)


def test_multi_day_training_overlapping_only_on_last_day_is_deferred(db):
    row = training(db, days(10), length=4, kind="동원훈련Ⅱ형")
    record(db, days(13))  # 4일차에 출국
    task = tasks(db)[0]
    assert task["type"] == "defer"
    assert task["trainings"][0]["education_id"] == row.id
    assert (task["trainings"][0]["start"], task["trainings"][0]["end"]) == (days(10), days(13))
    confirm(db, "defer")
    assert approved(db) == [("travel.defer", row.id)]
    assert tasks(db) == []


def test_training_outside_the_stay_is_not_deferred(db):
    training(db, days(20))
    record(db, days(-30), days(-1))
    assert kinds(db) == []


def test_finished_result_is_only_flagged_for_review(db):
    training(db, days(-3), status="completed", training_hours=8)
    record(db, days(-30))
    assert kinds(db) == ["review"]


def test_open_ended_hold_is_applied_by_training_link_and_counts_as_hold(db):
    first = training(db, days(5), round_=1)
    third = training(db, days(40), round_=3)
    record(db, days(-400))
    assert kinds(db) == ["hold", "review"]  # 3차는 직접 확인
    confirm(db, "hold")
    assert approved(db) == [("travel.hold", first.id)]
    hold = db.scalar(select(Postponement).where(Postponement.status == "approved"))
    assert hold.end_date is None and _hold_is_eligible(hold)
    assert third.id not in {education_id for _, education_id in approved(db)}
    result = db.scalar(select(TrainingYearResult).where(TrainingYearResult.person_id == PID,
                       TrainingYearResult.service_year == 2, TrainingYearResult.training_type == "동원훈련Ⅱ형"))
    assert result is not None and result.credited_hours > 0  # 보류는 이수로 인정


def test_deferral_is_converted_when_stay_reaches_365(db):
    row = training(db, days(1))
    record(db, days(-363))
    confirm(db, "defer")
    assert approved(db) == [("travel.defer", row.id)]
    confirm(db, "hold", today=days(1))
    assert approved(db) == [("travel.hold", row.id)]
    assert sorted((d.type, d.status) for d in db.scalars(select(TravelDecision))) == [
        ("defer", "cancelled"), ("hold", "active")]


def test_new_training_during_hold_creates_apply_task(db):
    record(db, days(-400))
    confirm(db, "hold")
    assert kinds(db) == []
    row = training(db, days(15))
    assert kinds(db) == ["hold_apply"]
    confirm(db, "hold_apply")
    assert approved(db) == [("travel.hold", row.id)]


def test_release_is_due_in_14_days_and_frees_later_training(db):
    later = training(db, days(20))
    trip = record(db, days(-400))
    confirm(db, "hold")
    assert approved(db) == [("travel.hold", later.id)]
    trip.end_date = days(-2)
    db.commit()
    task = next(item for item in tasks(db) if item["type"] == "release")
    assert task["due"] == days(12)
    confirm(db, "release")
    assert approved(db) == []  # 귀국 뒤 훈련은 다시 부과
    decision = db.scalar(select(TravelDecision).where(TravelDecision.type == "hold"))
    assert (decision.status, decision.end_date) == ("released", days(-2))
    assert kinds(db) == []


def test_departure_again_after_release_needs_manual_review(db):
    trip = record(db, days(-400))
    confirm(db, "hold")
    trip.end_date = days(-10)
    db.commit()
    confirm(db, "release")
    record(db, days(-3))
    assert kinds(db) == ["review"]


def test_dual_national_needs_regional_office_check_before_hold(db):
    trip = record(db, days(-400), dual_national=True)
    task = tasks(db)[0]
    assert task["blocked"]
    with pytest.raises(travel.TravelConflict):
        travel.confirm_task(db, task["key"], task["signature"], "", "담당자", None)
    trip.mma_checked = True
    db.commit()
    confirm(db, "hold")


def test_seaman_90_day_boundary(db):
    voyage = record(db, days(-200), kind="seaman")
    confirm(db, "hold")
    voyage.end_date = days(-90)
    db.commit()
    assert kinds(db) == ["reboard"]  # 90일째까지는 재승선 가능
    assert kinds(db, days(1)) == ["release"]  # 91일째


def test_reboarding_within_90_days_keeps_one_hold(db):
    record(db, days(-200), days(-100), kind="seaman")
    assert len(chain_of((days(-200), days(-100)), (days(-10), None), kind="seaman")) == 1
    assert len(chain_of((days(-200), days(-100)), (days(-9), None), kind="seaman")) == 2
    confirm(db, "hold")
    record(db, days(-10), kind="seaman")
    assert "release" not in kinds(db)


def test_seaman_release_uses_disembark_date_and_defers_window_trainings(db):
    inside = training(db, days(-40))
    outside = training(db, days(30))
    voyage = record(db, days(-200), kind="seaman")
    confirm(db, "hold")
    assert approved(db) == sorted([("travel.hold", inside.id), ("travel.hold", outside.id)])
    voyage.end_date = days(-100)  # 90일 기간: -99 ~ -10
    db.commit()
    confirm(db, "release")
    assert approved(db) == [("travel.defer", inside.id)]
    decision = db.scalar(select(TravelDecision).where(TravelDecision.type == "hold"))
    assert decision.end_date == days(-100)


def test_aircrew_needs_international_confirmation_and_releases_on_end(db):
    duty = record(db, days(-5), kind="aircrew", role="조종사")
    assert tasks(db)[0]["blocked"]
    duty.intl_confirmed = True
    db.commit()
    confirm(db, "hold")  # 365일 조건 없음
    duty.end_date = TODAY
    db.commit()
    task = tasks(db)[0]
    assert (task["type"], task["due"]) == ("release", days(14))


def test_job_hold_suppresses_general_trip_tasks(db):
    training(db, days(3))
    record(db, days(-30), kind="aircrew", role="승무원", intl_confirmed=True)
    record(db, days(-2))
    assert kinds(db) == ["hold"]


def test_corrected_record_asks_for_recheck_and_cancel_restores(db):
    row = training(db, days(5))
    trip = record(db, days(-3))
    confirm(db, "defer")
    trip.end_date = days(-1)  # 정정: 훈련 전에 귀국
    db.commit()
    assert kinds(db) == ["recheck"]
    confirm(db, "recheck")
    assert approved(db) == []
    assert db.get(Education, row.id).attendance_status == "scheduled"
    assert kinds(db) == []


def test_stale_screen_cannot_confirm(db):
    training(db, days(5))
    trip = record(db, days(-3))
    task = tasks(db)[0]
    trip.end_date = days(-1)
    db.commit()
    with pytest.raises(travel.TravelConflict):
        travel.confirm_task(db, task["key"], task["signature"], "", "담당자", None)


def test_travel_deferral_does_not_count_toward_deferral_limit(db):
    for number in range(7):
        db.add(Postponement(person_id=PID, type="delay", category="travel.defer", reason="출입국 직권 연기",
                            status="approved"))
    db.commit()
    assert postponement_limit_warnings(db, PID) == []


def test_seaman_release_defers_unlinked_window_training_in_one_step(db):
    inside = training(db, days(-40))
    record(db, days(-300), days(-100), kind="seaman")
    confirm(db, "hold")
    assert approved(db) == []  # 하선 뒤 훈련은 보류 대상이 아님
    task = next(item for item in tasks(db) if item["type"] == "release")
    assert [item["education_id"] for item in task["trainings"]] == [inside.id]
    confirm(db, "release")
    assert approved(db) == [("travel.defer", inside.id)]
    assert tasks(db) == []


def test_attachments_upload_download_delete_and_block_record_delete(db, tmp_path, monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace

    from fastapi import HTTPException, UploadFile

    from user.app.api import travel as api

    monkeypatch.setattr(api, "FILES_DIR", tmp_path / "files")
    actor = SimpleNamespace(username="담당자", id=None, role="approver")
    row = record(db, days(-10))

    def upload(name, content=b"data"):
        return api.upload_attachment(row.id, UploadFile(BytesIO(content), filename=name), db=db, actor=actor)

    for name, content in [("a.exe", b"x"), ("empty.pdf", b""), ("big.pdf", b"0" * (api.MAX_FILE_BYTES + 1))]:
        with pytest.raises(HTTPException):
            upload(name, content)
    saved = upload("..\\..\\재직증명서.PDF")
    assert saved["filename"] == "재직증명서.PDF"
    stored = list((tmp_path / "files").iterdir())
    assert len(stored) == 1 and stored[0].suffix == ".pdf" and stored[0].read_bytes() == b"data"
    assert api.download_attachment(saved["id"], db=db).filename == "재직증명서.PDF"
    view = api.get_person_history(PID, db=db)["records"][0]
    assert [item["filename"] for item in view["attachments"]] == ["재직증명서.PDF"]
    assert "stored_name" not in view["attachments"][0]
    with pytest.raises(HTTPException):
        api.delete_travel_record(row.id, db=db, actor=actor)
    api.delete_attachment(saved["id"], db=db, actor=actor)
    assert not stored[0].exists()
    api.delete_travel_record(row.id, db=db, actor=actor)


def test_treatment_labels_separate_defer_hold_review_and_release(db):
    from user.app.api import travel as api

    def label():
        return next(view["treatment"] for view in api.get_person_history(PID, db=db)["records"] if view["is_latest"])

    row = record(db, days(-30))
    training(db, days(5))
    assert label() == "해당 없음"
    confirm(db, "defer")
    assert label() == "연기"
    row.end_date = days(-1)
    db.commit()
    assert label() == "연기 · 재부과 필요"
    row.start_date, row.end_date = days(-400), None
    db.commit()
    assert label() == "보류 검토"
    confirm(db, "hold")
    assert label() == "보류"
    row.end_date = days(-1)
    db.commit()
    assert label() == "해소 대기"
    confirm(db, "release")
    assert label() == "보류 해소"


def test_seaman_release_with_window_deferral_shows_reassignment(db):
    from user.app.api import travel as api

    record(db, days(-300), days(-100), kind="seaman")
    training(db, days(-40))
    confirm(db, "hold")
    confirm(db, "release")
    view = api.get_person_history(PID, db=db)["records"][0]
    assert view["treatment"] == "연기 · 재부과 필요"
