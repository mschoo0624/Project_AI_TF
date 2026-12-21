"""Schedule rosters and transactional training-result confirmation."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, selectinload

from user.app.models.audit_log import AuditLog
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.training_schedule import (
    TrainingNotification,
    TrainingResultBatch,
    TrainingSchedule,
    TrainingSession,
)
from user.app.models.training_recalculation import TrainingRoundState
from user.app.models.user import User
from user.app.schemas.training_results import (
    TrainingResultBatchConfirm,
    TrainingResultEntry,
    TrainingScheduleCreate,
    TrainingScheduleUpdate,
    TrainingRosterAssignment,
)
from user.app.services.training import (
    ATTENDANCE_HOURS_REQUIRED,
    ATTENDANCE_ZERO_HOURS,
    EARLY_DISMISSAL_ADVANCES_ROUND,
    EARLY_DISMISSAL_COUNTS_HOURS,
    ROUND_SCHEDULED,
    SMALL_REMAINDER_REVIEW_HOURS,
    TYPE_II_TRAINING_NAMES,
    TYPE_I_TRAINING_NAMES,
    _approved_excusal_record_ids,
    _normalized_training_type,
    TrainingInputs,
    UNEXCUSED_ABSENCE,
    OVERDUE_GRACE_DAYS,
    all_training_progress,
    load_training_inputs,
    mobilization_status_for_year,
    training_record_required_hours,
    training_round_satisfied,
    training_round_sequence_error,
    training_plan_has_type,
)
from user.app.services.training_recalculation import recalculate_person

RESULT_GRACE_DAYS = OVERDUE_GRACE_DAYS
STATUS_ALIASES = {
    "이수": "이수",
    "completed": "이수",
    "참석": "참석",
    "attended": "참석",
    "무단불참": "무단불참",
    "무단_불참": "무단불참",
    "unexcused_absence": "무단불참",
    "연기": "연기",
    "postponed": "연기",
    "보류": "보류",
    "round_hold": "보류",
    "조기퇴소": "조기퇴소",
}
VALID_RESULT_STATES = {"이수", "참석", "무단불참", "연기", "보류", "조기퇴소"}
DELAY_TYPES = {"delay", "연기"}
HOLD_TYPES = {"hold", "보류", "법규보류", "방침보류"}
OVERRIDE_REASON_REQUIRED = "허용시간 초과 사유가 필요합니다."
REVERSAL_REASON_REQUIRED = "확정된 무단불참을 정정하려면 사유가 필요합니다."
RESULT_CSV_COLUMNS = ("군번", "결과", "인정시간", "시간 초과 허용", "메모")
RESULT_CSV_MAX_BYTES = 1024 * 1024
RESULT_CSV_MAX_ROWS = 2000
CSV_TRUE_VALUES = {"y", "yes", "예", "o", "허용", "true", "1"}
CSV_FALSE_VALUES = {"", "n", "no", "아니오", "x", "false", "0"}
CSV_FORMULA_PREFIXES = {"=", "+", "-", "@"}


class ResultBatchValidationError(Exception):
    def __init__(self, errors: list[dict[str, Any]], status_code: int = 422):
        super().__init__("Training result batch validation failed")
        self.errors = errors
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def result_state_hours_error(attendance_status: str, training_hours: int) -> str | None:
    canonical = STATUS_ALIASES.get(attendance_status)
    if canonical not in VALID_RESULT_STATES:
        return "지원하지 않는 결과 상태입니다."
    counted = canonical in {"이수", "참석"} or (
        canonical == "조기퇴소" and EARLY_DISMISSAL_COUNTS_HOURS
    )
    if counted and training_hours <= 0:
        return "이수/참석 또는 시간 인정 조기퇴소는 양수 시간이 필요합니다."
    if not counted and training_hours != 0:
        return "해당 결과 상태는 훈련시간이 0이어야 합니다."
    return None


def _record_snapshot(record: Education) -> dict[str, Any]:
    return {
        "education_year": record.education_year,
        "training_year": record.training_year,
        "scheduled_date": record.scheduled_date.isoformat() if record.scheduled_date else None,
        "schedule_id": record.schedule_id,
        "training_type": record.training_type,
        "training_round": record.training_round,
        "attendance_status": record.attendance_status,
        "training_hours": record.training_hours,
        "source_kind": record.source_kind,
        "confirmed_by": record.confirmed_by,
        "confirmed_at": record.confirmed_at.isoformat() if record.confirmed_at else None,
        "notes": record.notes,
        "version": record.version,
    }


def _schedule_snapshot(schedule: TrainingSchedule) -> dict[str, Any]:
    return {
        "title": schedule.title,
        "training_type": schedule.training_type,
        "training_round": schedule.training_round,
        "service_year": schedule.service_year,
        "status": schedule.status,
        "demo_early_save_enabled": schedule.demo_early_save_enabled,
        "demo_early_save_used": schedule.demo_early_save_used,
        "version": schedule.version,
        "sessions": [
            {"day_number": item.day_number, "session_date": item.session_date.isoformat(),
             "credited_hours": item.credited_hours}
            for item in schedule.sessions
        ],
    }


def _validated_sessions(sessions) -> list:
    ordered = sorted(sessions, key=lambda item: item.day_number)
    day_numbers = [item.day_number for item in ordered]
    session_dates = [item.session_date for item in ordered]
    if len(day_numbers) != len(set(day_numbers)):
        raise HTTPException(status_code=422, detail="Session day numbers must be unique")
    if len(session_dates) != len(set(session_dates)):
        raise HTTPException(status_code=422, detail="Session dates must be unique")
    if day_numbers != list(range(1, len(ordered) + 1)):
        raise HTTPException(status_code=422, detail="Session days must be numbered consecutively from 1")
    if session_dates != sorted(session_dates):
        raise HTTPException(status_code=422, detail="Session dates must be in chronological order")
    if len({item.session_date.year for item in ordered}) != 1:
        raise HTTPException(status_code=422, detail="A training event must stay within one calendar year")
    return ordered


def _validate_schedule_round(training_type: str, training_round: int) -> None:
    normalized_type = "".join(training_type.split())
    if normalized_type in TYPE_I_TRAINING_NAMES and training_round != 1:
        raise HTTPException(
            status_code=422,
            detail="동원훈련Ⅰ형은 1차 일정만 등록할 수 있습니다.",
        )


def _required_round_hours(
    db: Session, person: Person, record: Education, officer_type_ii_makeup: bool = False,
    *, inputs: TrainingInputs | None = None,
) -> int | None:
    return training_record_required_hours(
        record.training_type,
        record.education_year,
        mobilization_status_for_year(db, person, record.education_year, inputs=inputs),
        person.branch,
        person.rank,
        person.position,
        officer_type_ii_makeup,
    )


def _remaining_result_hours(
    record: Education, annual_progress: dict[str, object] | None
) -> int | None:
    if annual_progress is None:
        return None
    required = int(annual_progress["required_hours"])
    completed = int(annual_progress["completed_hours"])
    current_hours = (
        record.training_hours
        if record.attendance_status in ATTENDANCE_HOURS_REQUIRED
        and record.source_kind != "estimated"
        else 0
    )
    return max(required - max(completed - current_hours, 0), 0)


def _linked_approved_postponement(db: Session, record: Education, expected_types: set[str]) -> bool:
    return bool(db.scalar(select(Postponement.id).where(
        Postponement.education_record_id == record.id,
        Postponement.person_id == record.person_id,
        Postponement.status == "approved",
        Postponement.type.in_(expected_types),
    ).limit(1)))


def create_schedule(
    db: Session, payload: TrainingScheduleCreate, actor: User
) -> TrainingSchedule:
    _validate_schedule_round(payload.training_type, payload.training_round)
    sessions = _validated_sessions(payload.sessions)

    schedule = TrainingSchedule(
        title=payload.title.strip(),
        training_type=payload.training_type.strip(),
        training_round=payload.training_round,
        service_year=payload.service_year,
        created_by_user_id=actor.id,
        sessions=[TrainingSession(
            day_number=item.day_number,
            session_date=item.session_date,
            credited_hours=item.credited_hours,
        ) for item in sessions],
    )
    db.add(schedule)
    db.flush()
    db.add(AuditLog(
        action="training_schedule.create",
        table_name="training_schedule",
        record_id=schedule.id,
        user_id=actor.id,
        actor_label=actor.username,
        after_data=json.dumps(_schedule_snapshot(schedule), ensure_ascii=False),
        created_at=_now(),
    ))
    return schedule


def enable_demo_early_save(
    db: Session, schedule_id: int, actor: User
) -> TrainingSchedule:
    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")
    if schedule.status != "scheduled":
        raise HTTPException(status_code=409, detail="Only scheduled demo events can use early result entry")
    if schedule.demo_early_save_enabled or schedule.demo_early_save_used:
        raise HTTPException(status_code=409, detail="The demo early-save allowance is already enabled or used")
    if not any(marker in schedule.title.casefold() for marker in ("demo", "test", "데모", "샘플")):
        raise HTTPException(status_code=422, detail="Only a clearly labeled demo schedule can use early result entry")

    records = db.scalars(select(Education).where(Education.schedule_id == schedule_id)).all()
    if not records or any(not record.person_id.startswith("26-TEST-") for record in records):
        raise HTTPException(status_code=422, detail="Early result entry requires a roster made only of 26-TEST people")
    last_session = max((item.session_date for item in schedule.sessions), default=None)
    if last_session is None or last_session < date.today():
        raise HTTPException(status_code=409, detail="Early result entry is only for an upcoming demo event")

    before = _schedule_snapshot(schedule)
    schedule.demo_early_save_enabled = True
    schedule.version += 1
    db.flush()
    db.add(AuditLog(
        action="training_schedule.demo_early_save.enable",
        table_name="training_schedule",
        record_id=schedule.id,
        user_id=actor.id,
        actor_label=actor.username,
        before_data=json.dumps(before, ensure_ascii=False),
        after_data=json.dumps(_schedule_snapshot(schedule), ensure_ascii=False),
        created_at=_now(),
    ))
    return schedule


def move_schedule(
    db: Session, schedule_id: int, payload: TrainingScheduleMove, actor: User
) -> TrainingSchedule:
    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")
    _advance_schedule_version(db, schedule, payload.expected_version)
    if schedule.status != "scheduled":
        raise HTTPException(status_code=409, detail="Only scheduled events can be moved")
    records = db.scalars(select(Education).where(Education.schedule_id == schedule_id)).all()
    if any(record.attendance_status not in ROUND_SCHEDULED or record.confirmed_by for record in records):
        raise HTTPException(status_code=409, detail="Events with confirmed results cannot be moved")

    sessions = _validated_sessions(payload.sessions)
    before = _schedule_snapshot(schedule)
    schedule.sessions.clear()
    db.flush()
    schedule.sessions.extend(TrainingSession(
        day_number=item.day_number,
        session_date=item.session_date,
        credited_hours=item.credited_hours,
    ) for item in sessions)
    first_session_date = sessions[0].session_date
    for record in records:
        record.scheduled_date = first_session_date
        record.training_year = first_session_date.year
    db.flush()
    db.add(AuditLog(
        action="training_schedule.move",
        table_name="training_schedule",
        record_id=schedule.id,
        user_id=actor.id,
        actor_label=actor.username,
        before_data=json.dumps(before, ensure_ascii=False),
        after_data=json.dumps(_schedule_snapshot(schedule), ensure_ascii=False),
        created_at=_now(),
    ))
    return schedule


def update_schedule(
    db: Session, schedule_id: int, payload: TrainingScheduleUpdate, actor: User
) -> TrainingSchedule:
    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")
    _advance_schedule_version(db, schedule, payload.expected_version)
    if schedule.status != "scheduled":
        raise HTTPException(status_code=409, detail="Only scheduled events can be edited")
    if schedule.demo_early_save_enabled or schedule.demo_early_save_used:
        raise HTTPException(status_code=409, detail="Demo early-save schedules cannot be edited")
    if not payload.title.strip():
        raise HTTPException(status_code=422, detail="Schedule title cannot be empty")
    _validate_schedule_round(payload.training_type, payload.training_round)

    records = db.scalars(select(Education).where(Education.schedule_id == schedule_id)).all()
    if any(record.attendance_status not in ROUND_SCHEDULED or record.confirmed_by for record in records):
        raise HTTPException(status_code=409, detail="Events with confirmed results cannot be edited")
    identity_changed = (
        schedule.training_type != payload.training_type.strip()
        or schedule.training_round != payload.training_round
        or schedule.service_year != payload.service_year
    )
    if records and identity_changed:
        raise HTTPException(
            status_code=409,
            detail="Training type, year, and round cannot change after people are assigned",
        )

    sessions = _validated_sessions(payload.sessions)
    before = _schedule_snapshot(schedule)
    schedule.title = payload.title.strip()
    schedule.training_type = payload.training_type.strip()
    schedule.training_round = payload.training_round
    schedule.service_year = payload.service_year
    schedule.sessions.clear()
    db.flush()
    schedule.sessions.extend(TrainingSession(
        day_number=item.day_number,
        session_date=item.session_date,
        credited_hours=item.credited_hours,
    ) for item in sessions)
    first_session_date = sessions[0].session_date
    for record in records:
        record.scheduled_date = first_session_date
        record.training_year = first_session_date.year
    db.flush()
    db.add(AuditLog(
        action="training_schedule.update",
        table_name="training_schedule",
        record_id=schedule.id,
        user_id=actor.id,
        actor_label=actor.username,
        before_data=json.dumps(before, ensure_ascii=False),
        after_data=json.dumps(_schedule_snapshot(schedule), ensure_ascii=False),
        created_at=_now(),
    ))
    return schedule


def cancel_schedule(
    db: Session, schedule_id: int, expected_version: int, actor: User
) -> TrainingSchedule:
    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")
    _advance_schedule_version(db, schedule, expected_version)
    if schedule.status != "scheduled":
        raise HTTPException(status_code=409, detail="Only scheduled events can be cancelled")
    records = db.scalars(select(Education).where(Education.schedule_id == schedule_id)).all()
    if any(record.attendance_status not in ROUND_SCHEDULED or record.confirmed_by for record in records):
        raise HTTPException(status_code=409, detail="Events with confirmed results cannot be cancelled")

    before = _schedule_snapshot(schedule)
    schedule.status = "cancelled"
    for record in records:
        notification = db.get(TrainingNotification, record.id)
        if notification is not None:
            notification.status = "cancelled"
            notification.updated_at = _now()
    db.add(AuditLog(
        action="training_schedule.cancel",
        table_name="training_schedule",
        record_id=schedule.id,
        user_id=actor.id,
        actor_label=actor.username,
        before_data=json.dumps(before, ensure_ascii=False),
        after_data=json.dumps(_schedule_snapshot(schedule), ensure_ascii=False),
        created_at=_now(),
    ))
    return schedule


def complete_schedule(
    db: Session, schedule_id: int, expected_version: int, actor: User,
    today: date | None = None,
) -> TrainingSchedule:
    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")
    _advance_schedule_version(db, schedule, expected_version)
    if schedule.status != "scheduled":
        raise HTTPException(status_code=409, detail="예정 상태의 일정만 완료할 수 있습니다.")

    last_session = max((item.session_date for item in schedule.sessions), default=None)
    if last_session is None:
        raise HTTPException(status_code=409, detail="세션이 없는 일정은 완료할 수 없습니다.")
    if last_session >= (today or date.today()):
        raise HTTPException(status_code=409, detail="모든 훈련 세션이 종료된 후 완료할 수 있습니다.")

    records = db.scalars(
        select(Education).where(Education.schedule_id == schedule_id)
    ).all()
    unresolved = [
        record for record in records
        if record.attendance_status in ROUND_SCHEDULED
        or (record.attendance_status in UNEXCUSED_ABSENCE and not record.confirmed_by)
    ]
    if unresolved:
        raise HTTPException(
            status_code=409,
            detail=f"배정된 훈련 결과 {len(unresolved)}건이 아직 확정되지 않았습니다.",
        )

    before = _schedule_snapshot(schedule)
    schedule.status = "completed"
    db.add(AuditLog(
        action="training_schedule.complete",
        table_name="training_schedule",
        record_id=schedule.id,
        user_id=actor.id,
        actor_label=actor.username,
        before_data=json.dumps(before, ensure_ascii=False),
        after_data=json.dumps(_schedule_snapshot(schedule), ensure_ascii=False),
        created_at=_now(),
    ))
    return schedule


def delete_schedule(
    db: Session, schedule_id: int, expected_version: int, actor: User
) -> None:
    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")
    _advance_schedule_version(db, schedule, expected_version)
    if schedule.demo_early_save_enabled or schedule.demo_early_save_used:
        raise HTTPException(status_code=409, detail="Demo early-save schedules cannot be deleted")
    if db.scalar(select(Education.id).where(Education.schedule_id == schedule_id).limit(1)) is not None:
        raise HTTPException(
            status_code=409,
            detail="Schedules with assigned people cannot be deleted; cancel the schedule instead",
        )

    before = _schedule_snapshot(schedule)
    db.add(AuditLog(
        action="training_schedule.delete",
        table_name="training_schedule",
        record_id=schedule.id,
        user_id=actor.id,
        actor_label=actor.username,
        before_data=json.dumps(before, ensure_ascii=False),
        created_at=_now(),
    ))
    db.delete(schedule)
    db.flush()


def _advance_schedule_version(
    db: Session, schedule: TrainingSchedule, expected_version: int
) -> None:
    result = db.execute(
        update(TrainingSchedule)
        .where(
            TrainingSchedule.id == schedule.id,
            TrainingSchedule.version == expected_version,
        )
        .values(version=TrainingSchedule.version + 1)
    )
    if result.rowcount != 1:
        raise HTTPException(status_code=409, detail="Training schedule was changed by another user")
    db.refresh(schedule, attribute_names=["version"])


def _schedule_person_training_round(
    db: Session, schedule: TrainingSchedule, person: Person,
    *, inputs: TrainingInputs | None = None, saved_round: int | None = None,
    round_state_loaded: bool = False,
) -> int:
    training_type = _normalized_training_type(schedule.training_type)
    if training_type in TYPE_I_TRAINING_NAMES:
        return 1

    if schedule.service_year == person.service_year:
        if saved_round is None and not round_state_loaded:
            saved_round = db.scalar(select(TrainingRoundState.current_round).where(
                TrainingRoundState.person_id == person.military_number,
                TrainingRoundState.training_type == training_type,
            ))
        if saved_round is not None:
            saved_round = max(1, min(3, saved_round))
            if saved_round == 3:
                return saved_round

    year_records = inputs.records_by_year.get(schedule.service_year, []) if inputs is not None else db.scalars(select(Education).where(
        Education.person_id == person.military_number,
        Education.education_year == schedule.service_year,
    )).all()
    if not year_records:
        return saved_round or 1
    # Only an early dismissal can advance a round based on completed hours.
    required_hours = None
    if EARLY_DISMISSAL_ADVANCES_ROUND and any(
        record.attendance_status == "조기퇴소" and record.training_hours > 0
        for record in year_records
    ):
        progress = all_training_progress(db, person, inputs=inputs)
        year_progress = progress[schedule.service_year] if schedule.service_year < len(progress) else None
        required_hours = training_record_required_hours(
            schedule.training_type,
            schedule.service_year,
            mobilization_status_for_year(db, person, schedule.service_year, inputs=inputs),
            person.branch,
            person.rank,
            person.position,
            bool(year_progress and year_progress.get("officer_type_ii_makeup")),
        )
    approved_excusal_ids = (inputs.excused_record_ids.intersection(record.id for record in year_records)
                            if inputs is not None else _approved_excusal_record_ids(db, person.military_number, year_records))
    current_round = 1
    for record in year_records:
        if record.source_kind == "estimated" or _normalized_training_type(record.training_type) != training_type:
            continue
        advances_round = (
            record.attendance_status in UNEXCUSED_ABSENCE and bool(record.confirmed_by)
            and record.id not in approved_excusal_ids
        )
        advances_round = advances_round or (
            EARLY_DISMISSAL_ADVANCES_ROUND
            and record.id not in approved_excusal_ids
            and record.attendance_status == "조기퇴소"
            and required_hours is not None
            and 0 < record.training_hours < required_hours
        )
        record_round = min(3, record.training_round + int(advances_round))
        current_round = max(current_round, record_round)
    return max(current_round, saved_round or 1)


def _unassigned_pending_round_record(
    year_records: list[Education],
    training_type: str,
    training_round: int,
) -> Education | None:
    normalized_type = _normalized_training_type(training_type)
    if normalized_type in TYPE_I_TRAINING_NAMES:
        return None
    matching = [
        record for record in year_records
        if _normalized_training_type(record.training_type) == normalized_type
        and record.training_round == training_round
    ]
    if len(matching) != 1:
        return None
    record = matching[0]
    if (
        record.schedule_id is None
        and record.attendance_status in ROUND_SCHEDULED
        and record.training_hours == 0
        and not record.confirmed_by
        and record.confirmed_at is None
    ):
        return record
    return None


def _small_remainder_review_case(
    db: Session, person: Person, record: Education,
    *, progress: list[dict[str, object]] | None = None, inputs: TrainingInputs | None = None,
) -> dict[str, object] | None:
    if (
        not EARLY_DISMISSAL_ADVANCES_ROUND
        or SMALL_REMAINDER_REVIEW_HOURS == 0
        or "".join(record.training_type.split()) not in TYPE_II_TRAINING_NAMES
        or record.attendance_status != "조기퇴소"
        or record.training_hours <= 0
    ):
        return None
    if progress is None:
        progress = all_training_progress(db, person, inputs=inputs)
    year_progress = (
        progress[record.education_year]
        if record.education_year < len(progress)
        else None
    )
    if year_progress is None:
        return None
    required_hours = training_record_required_hours(
        record.training_type,
        record.education_year,
        mobilization_status_for_year(db, person, record.education_year, inputs=inputs),
        person.branch,
        person.rank,
        person.position,
        bool(year_progress.get("officer_type_ii_makeup")),
    )
    if required_hours is None or record.training_hours >= required_hours:
        return None
    remaining_hours = required_hours - record.training_hours
    if not 0 < remaining_hours <= SMALL_REMAINDER_REVIEW_HOURS:
        return None
    return {
        "education_id": record.id,
        "training_round": record.training_round,
        "counted_hours": record.training_hours,
        "required_hours": required_hours,
        "remaining_hours": remaining_hours,
        "threshold_hours": SMALL_REMAINDER_REVIEW_HOURS,
    }


def _schedule_roster_person_error(
    db: Session, schedule: TrainingSchedule, person: Person,
    expected_round: int | None = None,
    actor_role: str = "scheduler",
    *, inputs: TrainingInputs | None = None, already_assigned: bool = False,
    roster_state_loaded: bool = False,
) -> str | None:
    if person.service_year is not None and schedule.service_year > person.service_year:
        return "Service year is in the future"
    if already_assigned or (not roster_state_loaded and db.scalar(select(Education.id).where(
        Education.person_id == person.military_number,
        Education.schedule_id == schedule.id,
    ).limit(1)) is not None):
        return "Person is already on this roster"

    progress = all_training_progress(db, person, inputs=inputs)
    if schedule.service_year >= len(progress):
        return "Service year has no training plan"
    year_progress = progress[schedule.service_year]
    if int(year_progress["required_hours"]) <= 0:
        return "Service year has no training requirement"
    year_records = inputs.records_by_year.get(schedule.service_year, []) if inputs is not None else db.scalars(select(Education).where(
        Education.person_id == person.military_number,
        Education.education_year == schedule.service_year,
    )).all()
    required_hours = training_record_required_hours(
        schedule.training_type,
        schedule.service_year,
        mobilization_status_for_year(db, person, schedule.service_year, inputs=inputs),
        person.branch,
        person.rank,
        person.position,
        bool(year_progress.get("officer_type_ii_makeup")),
    )
    assigned_round = schedule.training_round
    if _normalized_training_type(schedule.training_type) not in TYPE_I_TRAINING_NAMES:
        if expected_round is None:
            expected_round = _schedule_person_training_round(db, schedule, person, inputs=inputs)
        if assigned_round != expected_round:
            if assigned_round < expected_round and required_hours is not None:
                prior_attempt = next((
                    record for record in year_records
                    if "".join(record.training_type.split()) in TYPE_II_TRAINING_NAMES
                    and record.training_round == assigned_round
                    and record.attendance_status == "조기퇴소"
                    and required_hours > record.training_hours
                ), None)
                if prior_attempt is not None:
                    remaining = max(required_hours - prior_attempt.training_hours, 0)
                    return f"{assigned_round}차 조기퇴소 (잔여 {remaining}시간)"
            return f"이 대상자는 {expected_round}차 훈련 대상이므로 {assigned_round}차 일정에 부과할 수 없습니다."
        previous_round_record = next((
            record for record in year_records
            if "".join(record.training_type.split()) in TYPE_II_TRAINING_NAMES
            and record.training_round == assigned_round - 1
        ), None)
        review_case = (
            _small_remainder_review_case(db, person, previous_round_record, progress=progress, inputs=inputs)
            if previous_round_record is not None
            else None
        )
        if review_case is not None and actor_role != "approver":
            return (
                "승인자 검토 필요: 잔여 "
                f"{review_case['remaining_hours']}시간 "
                f"(기준 {review_case['threshold_hours']}시간 이하)"
            )
    pending_record = _unassigned_pending_round_record(
        year_records, schedule.training_type, assigned_round
    )
    sequence_records = [
        record for record in year_records
        if record.source_kind != "estimated"
        and (pending_record is None or record.id != pending_record.id)
    ]
    return training_round_sequence_error(
        sequence_records,
        schedule.training_type,
        assigned_round,
        "scheduled",
        0,
        required_hours,
        approved_deferral_record_ids=(
            _approved_excusal_record_ids(db, person.military_number, sequence_records)
            if sequence_records else None
        ),
    )


def assign_schedule_roster(
    db: Session, schedule_id: int, payload: TrainingRosterAssignment, actor: User
) -> list[Education]:
    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")
    if schedule.status != "scheduled":
        raise HTTPException(status_code=409, detail="Roster can only be changed for scheduled events")
    if schedule.demo_early_save_enabled or schedule.demo_early_save_used:
        raise HTTPException(status_code=409, detail="The roster is locked for this demo result entry")
    if len(payload.person_ids) != len(set(payload.person_ids)):
        raise HTTPException(status_code=422, detail="Roster contains duplicate military numbers")

    people = {
        person.military_number: person
        for person in db.scalars(select(Person).where(Person.military_number.in_(payload.person_ids))).all()
    }
    errors: list[dict[str, str]] = []
    first_session = schedule.sessions[0] if schedule.sessions else None
    if first_session is None:
        raise HTTPException(status_code=409, detail="Schedule has no sessions")

    records: list[Education] = []
    before_snapshots: dict[int, str] = {}
    small_remainder_reviews: dict[str, dict[str, object]] = {}
    for person_id in payload.person_ids:
        person = people.get(person_id)
        if person is None:
            errors.append({"person_id": person_id, "error": "Reservist not found"})
            continue
        training_round = schedule.training_round
        eligibility_error = _schedule_roster_person_error(
            db, schedule, person, actor_role=actor.role
        )
        if eligibility_error:
            errors.append({"person_id": person_id, "error": eligibility_error})
            continue
        year_records = db.scalars(select(Education).where(
            Education.person_id == person_id,
            Education.education_year == schedule.service_year,
        )).all()
        pending_record = _unassigned_pending_round_record(
            year_records, schedule.training_type, training_round
        )
        if pending_record is not None:
            before_snapshots[pending_record.id] = json.dumps(
                _record_snapshot(pending_record), ensure_ascii=False, sort_keys=True
            )
            pending_record.training_year = first_session.session_date.year
            pending_record.scheduled_date = first_session.session_date
            pending_record.schedule_id = schedule.id
            pending_record.training_type = schedule.training_type
            pending_record.training_round = training_round
            pending_record.attendance_status = "scheduled"
            pending_record.training_hours = 0
            pending_record.source_kind = "manual"
            pending_record.version += 1
            records.append(pending_record)
        else:
            records.append(Education(
                person_id=person_id,
                education_year=schedule.service_year,
                training_year=first_session.session_date.year,
                scheduled_date=first_session.session_date,
                schedule_id=schedule.id,
                training_type=schedule.training_type,
                training_round=training_round,
                attendance_status="scheduled",
                training_hours=0,
                source_kind="manual",
            ))
        previous_round_record = next((
            record for record in year_records
            if "".join(record.training_type.split()) in TYPE_II_TRAINING_NAMES
            and record.training_round == training_round - 1
        ), None)
        review_case = (
            _small_remainder_review_case(db, person, previous_round_record)
            if actor.role == "approver" and previous_round_record is not None
            else None
        )
        if review_case is not None:
            small_remainder_reviews[person_id] = review_case

    if errors:
        raise HTTPException(status_code=422, detail={"errors": errors})
    db.add_all(records)
    db.flush()
    for record in records:
        notification = db.get(TrainingNotification, record.id)
        if notification is None:
            db.add(TrainingNotification(education_id=record.id, status="pending"))
        else:
            notification.status = "pending"
            notification.issued_at = None
            notification.delivered_at = None
            notification.recipient = None
            notification.deliverer = None
            notification.last_attempt_at = None
            notification.retries = 0
            notification.updated_at = _now()
        db.add(AuditLog(
            action="training_schedule.assign",
            table_name="education",
            record_id=record.id,
            user_id=actor.id,
            actor_label=actor.username,
            before_data=before_snapshots.get(record.id),
            after_data=json.dumps(_record_snapshot(record), ensure_ascii=False),
            created_at=_now(),
        ))
        review_case = small_remainder_reviews.get(record.person_id)
        if review_case is not None:
            db.add(AuditLog(
                action="training_schedule.small_remainder_review",
                table_name="education",
                record_id=int(review_case["education_id"]),
                user_id=actor.id,
                actor_label=actor.username,
                before_data=json.dumps({
                    "remaining_hours": review_case["remaining_hours"],
                    "threshold_hours": review_case["threshold_hours"],
                }, ensure_ascii=False, sort_keys=True),
                after_data=json.dumps({
                    "decision": "approved_assignment",
                    "assigned_education_id": record.id,
                    "schedule_id": schedule.id,
                    "training_round": record.training_round,
                    "counted_hours": review_case["counted_hours"],
                    "required_hours": review_case["required_hours"],
                    "remaining_hours": review_case["remaining_hours"],
                    "threshold_hours": review_case["threshold_hours"],
                    "policy_verified": False,
                }, ensure_ascii=False, sort_keys=True),
                created_at=_now(),
            ))
    return records


def schedule_assignment_targets(
    db: Session, schedule_id: int, actor_role: str = "scheduler"
) -> list[dict[str, object]]:
    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")

    people = db.scalars(
        select(Person)
        .where(Person.service_year == schedule.service_year)
        .order_by(Person.name, Person.military_number)
    ).all()
    inputs_by_person = load_training_inputs(db, people)
    person_ids = [person.military_number for person in people]
    assigned_ids = set(db.scalars(select(Education.person_id).where(
        Education.schedule_id == schedule.id,
    )))
    normalized_type = _normalized_training_type(schedule.training_type)
    saved_rounds = {
        row.person_id: row.current_round
        for row in db.scalars(select(TrainingRoundState).where(
            TrainingRoundState.person_id.in_(person_ids),
            TrainingRoundState.training_type == normalized_type,
        ))
    } if person_ids else {}
    targets: list[dict[str, object]] = []
    for person in people:
        inputs = inputs_by_person[person.military_number]
        if not training_plan_has_type(
            schedule.training_type,
            schedule.service_year,
            mobilization_status_for_year(db, person, schedule.service_year, inputs=inputs),
            person.branch,
            person.rank,
            person.position,
        ):
            continue
        training_round = _schedule_person_training_round(
            db, schedule, person, inputs=inputs, saved_round=saved_rounds.get(person.military_number),
            round_state_loaded=True,
        )
        if schedule.status != "scheduled":
            error = "Schedule is not open for roster assignment"
        elif schedule.demo_early_save_enabled or schedule.demo_early_save_used:
            error = "Roster is locked for this demo result entry"
        elif not schedule.sessions:
            error = "Schedule has no sessions"
        else:
            error = _schedule_roster_person_error(
                db, schedule, person, expected_round=training_round, actor_role=actor_role,
                inputs=inputs, already_assigned=person.military_number in assigned_ids,
                roster_state_loaded=True,
            )
        targets.append({
            "military_number": person.military_number,
            "training_round": training_round,
            "assignment_error": error,
        })
    return targets


def schedule_assignment_candidates(
    db: Session, schedule_id: int, actor_role: str = "scheduler"
) -> list[str]:
    return [
        str(target["military_number"])
        for target in schedule_assignment_targets(db, schedule_id, actor_role)
        if target["assignment_error"] is None
    ]


def assignment_selection_data(
    db: Session, schedule_id: int, targets: list[dict[str, object]],
) -> dict[str, object]:
    """Display metadata for the existing assignment cohort; never changes eligibility."""
    from user.app.services.training_planning import training_planning

    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")
    assigned = set(db.scalars(select(Education.person_id).where(Education.schedule_id == schedule_id)))
    target_map = {str(row["military_number"]): row for row in targets}
    report = training_planning(db, person_ids=set(target_map) | assigned)
    planning = {row.military_number: row for row in report.people}
    people = db.scalars(select(Person).where(
        Person.military_number.in_(set(target_map) | assigned),
    ).order_by(Person.name, Person.military_number))
    rows = []
    counts = {"assignable": 0, "assigned": 0, "unavailable": 0}
    reasons: dict[str, int] = {}
    for person in people:
        target = target_map.get(person.military_number)
        error = target["assignment_error"] if target is not None else None
        state = "assigned" if person.military_number in assigned else "unavailable" if error else "assignable"
        counts[state] += 1
        reason = "이미 이 일정에 부과됨" if state == "assigned" else str(error) if error else None
        if state == "unavailable" and reason:
            reasons[reason] = reasons.get(reason, 0) + 1
        hours = planning[person.military_number]
        rows.append({
            "military_number": person.military_number, "name": person.name,
            "branch": person.branch, "rank": person.rank, "service_year": person.service_year,
            "specialty": person.specialty, "personnel_category": hours.personnel_category,
            "registration_status": person.status,
            "training_round": target["training_round"] if target is not None else None,
            "assignment_state": state, "assignment_reason": reason,
            "hours_state": hours.hours_state, "hours_label": hours.hours_label,
            "current_hours": hours.current_hours.model_dump(),
            "warnings": hours.review_reasons,
        })
    return {
        "people": rows, "counts": {**counts, "all": len(rows)},
        "unavailable_by_reason": reasons, "as_of": report.as_of.isoformat(),
        "schedule": {
            "id": schedule.id, "title": schedule.title, "training_type": schedule.training_type,
            "training_round": schedule.training_round, "service_year": schedule.service_year,
            "status": schedule.status, "version": schedule.version,
            "sessions": [{"session_date": row.session_date.isoformat()} for row in schedule.sessions],
        },
    }


# Subset of resolve_person_status labels that block taking part in a training session.
SCHEDULE_BLOCKING_LABELS = (
    "보류", "연기", "비활성", "휴가 중", "국외 체류", "등록 상태 확인 필요", "직책 미등록", "동원 상태 확인 필요",
)


def _conflicting_schedule_people(db: Session, schedule: TrainingSchedule) -> dict[str, str]:
    """People already on another scheduled roster that meets on one of this schedule's dates."""
    dates = [session.session_date for session in schedule.sessions]
    if not dates:
        return {}
    rows = db.execute(
        select(Education.person_id, TrainingSchedule.training_type, TrainingSchedule.training_round,
               TrainingSession.session_date)
        .join(TrainingSchedule, TrainingSchedule.id == Education.schedule_id)
        .join(TrainingSession, TrainingSession.schedule_id == TrainingSchedule.id)
        .where(
            Education.schedule_id != schedule.id,
            TrainingSchedule.status == "scheduled",
            TrainingSession.session_date.in_(dates),
        )
        .order_by(TrainingSession.session_date)
    ).all()
    conflicts: dict[str, str] = {}
    for person_id, training_type, training_round, session_date in rows:
        conflicts.setdefault(
            person_id,
            f"일정 중복 ({session_date.isoformat()} {training_type} {training_round}차)",
        )
    return conflicts


def schedule_eligible_people(
    db: Session, schedule_id: int, actor_role: str = "scheduler",
) -> dict[str, object]:
    """Read-only list of people who suit a schedule, grouped by 순위, plus the excluded and why.

    Built on the shared training plan, status and ranking functions; nothing is written.
    """
    from user.app.services.formation_rules import (
        CATEGORY_LABELS, formation_columns, rank_candidate, training_info,
    )
    from user.app.services.person_status import resolve_person_status, _today_korea
    from user.app.services.ranking_rules import TIER_LABELS, rules_by_unit

    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")
    people = list(db.scalars(
        select(Person)
        .where(Person.service_year == schedule.service_year)
        .order_by(Person.name, Person.military_number)
    ))
    inputs = load_training_inputs(db, people)
    columns = formation_columns(db, people)
    hours = training_info(db, people)
    conflicts = _conflicting_schedule_people(db, schedule)
    today = _today_korea()
    if schedule.status != "scheduled":
        schedule_error = "Schedule is not open for roster assignment"
    elif schedule.demo_early_save_enabled or schedule.demo_early_save_used:
        schedule_error = "Roster is locked for this demo result entry"
    elif not schedule.sessions:
        schedule_error = "Schedule has no sessions"
    else:
        schedule_error = None

    groups: dict[int, list[dict[str, object]]] = {tier: [] for tier in range(1, len(TIER_LABELS) + 1)}
    rules_for = rules_by_unit(db)
    ranked_keys: dict[str, tuple] = {}
    excluded: list[dict[str, object]] = []
    categories: set[str] = set()
    for person in people:
        info = columns[person.military_number]
        row: dict[str, object] = {
            "military_number": person.military_number, "name": person.name,
            "rank": person.rank, "branch": person.branch, "service_year": person.service_year,
            "position": person.position, "specialty": person.specialty,
            "driver_license_class": person.driver_license_class,
            "category": info["formation_category"], "category_label": info["formation_category_label"],
            "training_type": info["training_type"],
            "required_hours": hours[person.military_number]["required_hours"],
            "completed_hours": hours[person.military_number]["completed_hours"],
            "remaining_hours": hours[person.military_number]["remaining_hours"],
        }
        if not training_plan_has_type(
            schedule.training_type, schedule.service_year,
            mobilization_status_for_year(db, person, schedule.service_year, inputs=inputs[person.military_number]),
            person.branch, person.rank, person.position,
        ):
            excluded.append({**row, "reason": f"훈련 유형 불일치 ({info['training_type']})"})
            continue
        if info["formation_category"]:
            categories.add(str(info["formation_category"]))
        labels = resolve_person_status(person, inputs[person.military_number], today).labels
        blocking = [label for label in SCHEDULE_BLOCKING_LABELS if label in labels]
        remaining = row["remaining_hours"]
        if blocking:
            reason = " · ".join(blocking)
        elif remaining is not None and int(remaining) <= 0:
            reason = "잔여 시간 없음"
        elif person.military_number in conflicts:
            reason = conflicts[person.military_number]
        else:
            reason = schedule_error or _schedule_roster_person_error(
                db, schedule, person, actor_role=actor_role,
            )
        if reason:
            excluded.append({**row, "reason": reason})
            continue
        ranked = rank_candidate(person, rules_for(person))
        ranked_keys[person.military_number] = ranked.key
        groups[ranked.priority].append({**row, **ranked.as_dict()})

    for rows in groups.values():
        rows.sort(key=lambda item: ranked_keys[str(item["military_number"])])
    counts: dict[str, int] = {}
    for item in excluded:
        reason = str(item["reason"]).split(" (")[0].split(" · ")[0]
        counts[reason] = counts.get(reason, 0) + 1
    return {
        "schedule": {
            "id": schedule.id, "training_type": schedule.training_type,
            "training_round": schedule.training_round, "service_year": schedule.service_year,
            "status": schedule.status,
            "categories": sorted(categories),
            "category_labels": [CATEGORY_LABELS.get(item, item) for item in sorted(categories)],
            "session_dates": [session.session_date.isoformat() for session in schedule.sessions],
        },
        "eligible": {TIER_LABELS[priority - 1]: rows for priority, rows in groups.items()},
        "eligible_count": sum(len(rows) for rows in groups.values()),
        "excluded": excluded,
        "excluded_by_reason": counts,
        "notice": None,
    }


def schedule_roster(
    db: Session, schedule_id: int, session_id: int | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    today = today or date.today()
    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")
    if session_id is not None and all(item.id != session_id for item in schedule.sessions):
        raise HTTPException(status_code=404, detail="Session does not belong to this schedule")
    last_day = max((item.session_date for item in schedule.sessions), default=None)
    due_date = last_day + timedelta(days=RESULT_GRACE_DAYS) if last_day else None
    missing_due = due_date is not None and today > due_date
    rows = db.scalars(select(Education).options(selectinload(Education.person)).where(
        Education.schedule_id == schedule_id,
    ).order_by(Education.person_id)).all()
    people = {record.person_id: record.person for record in rows if record.person is not None}
    inputs_by_person = load_training_inputs(db, list(people.values()))
    progress_by_person: dict[str, list[dict[str, object]]] = {}
    notifications = {
        notification.education_id: notification
        for notification in db.scalars(select(TrainingNotification).where(
            TrainingNotification.education_id.in_([record.id for record in rows]),
        )).all()
    } if rows else {}
    results = []
    counts = {"attended": 0, "completed": 0, "absent": 0, "missing": 0, "deferred": 0}
    for record in rows:
        person = record.person
        if person is not None and record.person_id not in progress_by_person:
            progress_by_person[record.person_id] = all_training_progress(
                db, person, inputs=inputs_by_person[record.person_id],
            )
        progress = progress_by_person.get(record.person_id, [])
        annual_progress = (
            progress[record.education_year]
            if 0 <= record.education_year < len(progress)
            else None
        )
        officer_type_ii_makeup = bool(
            annual_progress and annual_progress.get("officer_type_ii_makeup")
        )
        required_round_hours = (
            _required_round_hours(
                db, person, record, officer_type_ii_makeup,
                inputs=inputs_by_person[record.person_id],
            )
            if person else None
        )
        status_value = record.attendance_status
        displayed_status = "결과 미입력" if status_value in ROUND_SCHEDULED and missing_due else status_value
        is_completed = training_round_satisfied(
            status_value, record.training_hours, required_round_hours,
        )
        if status_value in {"참석", "attended"}:
            counts["attended"] += 1
        if is_completed:
            counts["completed"] += 1
        if status_value in UNEXCUSED_ABSENCE:
            counts["absent"] += 1
        if displayed_status == "결과 미입력":
            counts["missing"] += 1
        if status_value in {"연기", "postponed", "보류", "round_hold"}:
            counts["deferred"] += 1
        notification = notifications.get(record.id)
        results.append({
            "education_id": record.id,
            "version": record.version,
            "military_number": record.person_id,
            "name": person.name if person else "",
            "training_type": record.training_type,
            "training_round": record.training_round,
            "attendance_status": status_value,
            "result_status": displayed_status,
            "training_hours": record.training_hours,
            "required_hours": required_round_hours,
            "remaining_hours": _remaining_result_hours(record, annual_progress),
            "confirmed_by": record.confirmed_by,
            "notes": record.notes,
            "source_kind": record.source_kind,
            "schedule_id": record.schedule_id,
            "notification": {
                "status": notification.status,
                "issued_at": notification.issued_at,
                "last_attempt_at": notification.last_attempt_at,
                "retries": notification.retries,
            } if notification else None,
        })
    return {
        "schedule": {
            "id": schedule.id,
            "title": schedule.title,
            "training_type": schedule.training_type,
            "training_round": schedule.training_round,
            "service_year": schedule.service_year,
            "status": schedule.status,
            "last_session_date": last_day,
            "result_due_date": due_date,
            "sessions": [
                {"id": item.id, "day_number": item.day_number,
                 "session_date": item.session_date, "credited_hours": item.credited_hours}
                for item in schedule.sessions
            ],
        },
        "selected_session_id": session_id,
        "counts": counts,
        "roster": results,
    }


def result_worklists(db: Session, today: date | None = None) -> dict[str, list[dict[str, Any]]]:
    today = today or date.today()
    records = db.scalars(select(Education).options(
        selectinload(Education.person),
        selectinload(Education.schedule).selectinload(TrainingSchedule.sessions),
    ).where(or_(
        Education.schedule_id.is_not(None),
        Education.attendance_status.in_(UNEXCUSED_ABSENCE),
    ))).all()
    missing: list[dict[str, Any]] = []
    scheduler_confirmable: list[dict[str, Any]] = []
    approver_required: list[dict[str, Any]] = []
    last_days: dict[int, date | None] = {}
    for record in records:
        schedule = record.schedule if record.schedule_id else None
        person = record.person
        if schedule is None and record.schedule_id is not None:
            continue
        if schedule is not None and schedule.status != "scheduled":
            continue
        base = {
            "education_id": record.id,
            "version": record.version,
            "military_number": record.person_id,
            "name": person.name if person else "",
            "schedule_id": schedule.id if schedule else None,
            "schedule_title": schedule.title if schedule else "기존 훈련 기록",
            "training_type": record.training_type,
            "training_round": record.training_round,
            "attendance_status": record.attendance_status,
        }
        if schedule is not None:
            if schedule.id not in last_days:
                last_days[schedule.id] = max((item.session_date for item in schedule.sessions), default=None)
            last_day = last_days[schedule.id]
        else:
            last_day = record.scheduled_date
        if (
            record.attendance_status in ROUND_SCHEDULED
            and last_day is not None
            and today > last_day + timedelta(days=RESULT_GRACE_DAYS)
        ):
            missing.append({**base, "result_status": "결과 미입력", "last_session_date": last_day})
        if record.attendance_status in UNEXCUSED_ABSENCE and not record.confirmed_by:
            target = approver_required if (
                record.training_round >= 3
                or record.training_type in {"동원훈련Ⅰ형", "동원훈련I형", "동원훈련1형"}
            ) else scheduler_confirmable
            target.append(base)
    late_deferral_review: list[dict[str, Any]] = []
    records_by_id = {record.id: record for record in records}
    audit_rows = db.scalars(select(AuditLog).where(
        AuditLog.table_name == "education",
        AuditLog.action == "training_result.bulk_confirm",
        AuditLog.record_id.is_not(None),
    ).order_by(AuditLog.created_at.desc())).all()
    for audit in audit_rows:
        record = records_by_id.get(audit.record_id or -1)
        if record is None or record.attendance_status not in {"연기", "보류"}:
            continue
        try:
            before = json.loads(audit.before_data or "{}")
            after = json.loads(audit.after_data or "{}")
        except json.JSONDecodeError:
            continue
        if before.get("attendance_status") not in UNEXCUSED_ABSENCE or after.get("attendance_status") not in {"연기", "보류"}:
            continue
        person = record.person
        schedule = record.schedule if record.schedule_id else None
        late_deferral_review.append({
            "education_id": record.id,
            "military_number": record.person_id,
            "name": person.name if person else "",
            "schedule_title": schedule.title if schedule else "기존 훈련 기록",
            "approved_state": record.attendance_status,
            "actor": audit.actor_label,
            "created_at": audit.created_at.isoformat(),
        })
    small_remainder_reviews: list[dict[str, Any]] = []
    if EARLY_DISMISSAL_ADVANCES_ROUND and SMALL_REMAINDER_REVIEW_HOURS > 0:
        reviewed_record_ids = {
            record_id for record_id in db.scalars(select(AuditLog.record_id).where(
                AuditLog.table_name == "education",
                AuditLog.action == "training_schedule.small_remainder_review",
                AuditLog.record_id.is_not(None),
            )).all() if record_id is not None
        }
        partial_rows = db.scalars(select(Education).options(
            selectinload(Education.person), selectinload(Education.schedule),
        ).where(
            Education.attendance_status == "조기퇴소",
            Education.training_type.in_(TYPE_II_TRAINING_NAMES),
            Education.training_round < 3,
        ).order_by(Education.education_year, Education.training_year, Education.id)).all()
        partial_people = {
            record.person_id: record.person for record in partial_rows
            if record.id not in reviewed_record_ids and record.person is not None
            and record.training_hours > 0
        }
        partial_inputs = load_training_inputs(db, list(partial_people.values()))
        partial_progress: dict[str, list[dict[str, object]]] = {}
        for record in partial_rows:
            if record.id in reviewed_record_ids:
                continue
            person = record.person
            if person is None or record.training_hours <= 0:
                continue
            if record.person_id not in partial_progress:
                partial_progress[record.person_id] = all_training_progress(
                    db, person, inputs=partial_inputs[record.person_id],
                )
            review_case = _small_remainder_review_case(
                db, person, record, progress=partial_progress[record.person_id],
                inputs=partial_inputs[record.person_id],
            )
            if review_case is None:
                continue
            source_schedule = record.schedule if record.schedule_id else None
            counted_hours = int(review_case["counted_hours"])
            required_hours = int(review_case["required_hours"])
            remaining_hours = int(review_case["remaining_hours"])
            threshold_hours = int(review_case["threshold_hours"])
            small_remainder_reviews.append({
                "education_id": record.id,
                "military_number": record.person_id,
                "name": person.name,
                "schedule_title": source_schedule.title if source_schedule else "기존 훈련 기록",
                "training_round": record.training_round,
                "next_round": record.training_round + 1,
                "counted_hours": counted_hours,
                "required_hours": required_hours,
                "remaining_hours": remaining_hours,
                "threshold_hours": threshold_hours,
                "reason": (
                    f"조기퇴소 {counted_hours}/{required_hours}시간 인정 · "
                    f"잔여 {remaining_hours}시간 (검토 기준 {threshold_hours}시간 이하, 정책 미검증)"
                ),
            })
    return {
        "missing_results": missing,
        "import_review": [],
        "absences_scheduler_can_confirm": scheduler_confirmable,
        "absences_needing_approver": approver_required,
        "late_deferral_review": late_deferral_review,
        "small_remainder_reviews": small_remainder_reviews,
    }


def person_result_history(db: Session, military_number: str) -> dict[str, Any]:
    person = db.get(Person, military_number)
    if person is None:
        raise HTTPException(status_code=404, detail="Reservist not found")
    progress = all_training_progress(db, person)
    records = db.scalars(select(Education).where(
        Education.person_id == military_number,
    ).order_by(Education.education_year, Education.training_year, Education.training_round, Education.id)).all()
    record_ids = [record.id for record in records]
    audits = db.scalars(select(AuditLog).where(
        AuditLog.table_name == "education",
        AuditLog.record_id.in_(record_ids) if record_ids else AuditLog.record_id.is_(None),
    ).order_by(AuditLog.created_at.desc())).all()
    audit_by_record: dict[int, list[dict[str, Any]]] = {}
    for audit in audits:
        if audit.record_id is None:
            continue
        audit_by_record.setdefault(audit.record_id, []).append({
            "action": audit.action,
            "user_id": audit.user_id,
            "actor": audit.actor_label,
            "created_at": audit.created_at.isoformat(),
            "before": json.loads(audit.before_data) if audit.before_data else None,
            "after": json.loads(audit.after_data) if audit.after_data else None,
        })
    return {
        "military_number": military_number,
        "name": person.name,
        "years": [
            {
                "service_year": item["service_year"],
                "required_hours": item["required_hours"],
                "counted_hours": item["completed_hours"],
                "remaining_hours": item["remaining_hours"],
                "prosecution_status": item["prosecution_status"],
            }
            for item in progress if int(item["service_year"]) > 0
        ],
        "records": [
            {
                "education_id": record.id,
                "service_year": record.education_year,
                "training_year": record.training_year,
                "schedule_id": record.schedule_id,
                "training_type": record.training_type,
                "training_round": record.training_round,
                "attendance_status": record.attendance_status,
                "training_hours": record.training_hours,
                "counted_hours": record.training_hours if (
                    record.attendance_status in ATTENDANCE_HOURS_REQUIRED
                    and record.source_kind != "estimated"
                ) else 0,
                "source_kind": record.source_kind,
                "version": record.version,
                "audit": audit_by_record.get(record.id, []),
            }
            for record in records
        ],
    }


def _entry_errors(
    db: Session,
    record: Education,
    person: Person,
    entry,
    actor: User,
    today: date,
) -> list[str]:
    errors: list[str] = []
    early_demo_save_enabled = False
    canonical = STATUS_ALIASES.get(entry.attendance_status)
    if canonical not in VALID_RESULT_STATES:
        return ["지원하지 않는 결과 상태입니다."]
    entry.attendance_status = canonical
    state_hours_error = result_state_hours_error(canonical, entry.training_hours)
    if state_hours_error:
        errors.append(state_hours_error)
    counted = canonical in {"이수", "참석"} or (
        canonical == "조기퇴소" and EARLY_DISMISSAL_COUNTS_HOURS
    )
    progress = all_training_progress(db, person) if counted else []
    annual_progress = (
        progress[record.education_year]
        if 0 <= record.education_year < len(progress)
        else None
    )
    officer_type_ii_makeup = bool(
        annual_progress and annual_progress.get("officer_type_ii_makeup")
    )
    if canonical == "이수":
        required_round_hours = _required_round_hours(
            db, person, record, officer_type_ii_makeup
        )
        if required_round_hours is not None and entry.training_hours < required_round_hours:
            errors.append(
                f"이수로 기록하려면 최소 {required_round_hours}시간이 필요합니다. "
                "부분 참석은 참석 또는 조기퇴소로 기록하세요."
            )
    if canonical in {"연기", "보류"}:
        linked_type = DELAY_TYPES if canonical == "연기" else HOLD_TYPES
        if not _linked_approved_postponement(db, record, linked_type):
            errors.append("승인된 연기/보류 기록이 Education 기록에 연결되어야 합니다.")

    last_session = record.scheduled_date
    event_capacity: int | None = None
    if record.schedule_id is not None:
        schedule = db.get(TrainingSchedule, record.schedule_id)
        if schedule is None:
            errors.append("연결된 훈련 일정이 없습니다.")
        elif schedule.status != "scheduled":
            errors.append("취소되거나 종료된 일정에는 결과를 저장할 수 없습니다.")
        else:
            early_demo_save_enabled = schedule.demo_early_save_enabled
            sessions = schedule.sessions
            if not sessions:
                errors.append("일정에 세션 날짜가 없습니다.")
            else:
                last_session = max(item.session_date for item in sessions)
                event_capacity = sum(item.credited_hours for item in sessions)
    if last_session is None:
        errors.append("결과에 연결된 훈련일이 없습니다.")
    elif last_session >= today and not early_demo_save_enabled:
        errors.append("훈련 종료일 이후에만 결과를 저장할 수 있습니다.")
    if event_capacity is not None and entry.training_hours > event_capacity:
        errors.append(f"입력 시간이 일정 인정시간({event_capacity})을 초과합니다.")

    if record.attendance_status in UNEXCUSED_ABSENCE and canonical not in UNEXCUSED_ABSENCE:
        if not (entry.reversal_reason and entry.reversal_reason.strip()):
            errors.append(REVERSAL_REASON_REQUIRED)

    if canonical == "무단불참":
        needs_approver = (
            record.training_round >= 3
            or record.training_type in {"동원훈련Ⅰ형", "동원훈련I형", "동원훈련1형"}
        )
        if needs_approver and actor.role != "approver":
            errors.append("3차 또는 동원훈련Ⅰ형 무단불참은 approver 확인이 필요합니다.")
    elif record.attendance_status in UNEXCUSED_ABSENCE and record.confirmed_by and actor.role != "approver":
        errors.append("확정된 무단불참의 취소/정정은 approver 권한이 필요합니다.")

    if counted:
        if annual_progress is None:
            errors.append("해당 복무연도의 훈련 부과 정보를 찾을 수 없습니다.")
        else:
            required_annual = int(annual_progress["required_hours"])
            current_counted = (
                record.training_hours
                if record.attendance_status in ATTENDANCE_HOURS_REQUIRED
                and record.source_kind != "estimated"
                else 0
            )
            other_hours = max(int(annual_progress["completed_hours"]) - current_counted, 0)
            remaining = max(required_annual - other_hours, 0)
            if entry.training_hours > remaining:
                if not entry.override_allowance:
                    errors.append(
                        f"연간 잔여 허용시간({remaining})을 초과합니다. 사유를 입력하고 초과 허용을 선택하세요."
                    )
                elif actor.role != "approver":
                    errors.append("연간 허용시간 초과 확인은 approver 권한이 필요합니다.")
                elif not (entry.override_reason and entry.override_reason.strip()):
                    errors.append(OVERRIDE_REASON_REQUIRED)
    elif entry.override_allowance or entry.override_reason:
        errors.append("초과 허용은 인정시간 결과에서만 사용할 수 있습니다.")
    return errors


def confirm_result_batch(
    db: Session, payload: TrainingResultBatchConfirm, actor: User,
    today: date | None = None,
    *, audit_context: dict[str, str] | None = None,
) -> dict[str, Any]:
    today = today or date.today()
    if payload.source_kind not in {"manual", "기록 초안"}:
        raise HTTPException(status_code=422, detail="Result source must be manual or 기록 초안")
    entry_ids = [entry.education_id for entry in payload.entries]
    if len(entry_ids) != len(set(entry_ids)):
        raise ResultBatchValidationError([
            {"education_id": entry_id, "errors": ["한 묶음에 같은 기록이 두 번 있습니다."]}
            for entry_id in sorted({value for value in entry_ids if entry_ids.count(value) > 1})
        ])

    normalized_request = payload.model_dump(mode="json", exclude={"idempotency_key"})
    if audit_context is not None:
        normalized_request["audit_context"] = audit_context
    normalized_request["entries"] = sorted(normalized_request["entries"], key=lambda row: row["education_id"])
    request_hash = hashlib.sha256(
        json.dumps(normalized_request, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    prior_batch = db.get(TrainingResultBatch, payload.idempotency_key)
    if prior_batch is not None:
        if prior_batch.user_id != actor.id or prior_batch.request_hash != request_hash:
            raise HTTPException(status_code=409, detail="Idempotency key was used for a different request")
        cached = json.loads(prior_batch.response_data)
        cached["replayed"] = True
        return cached

    records = {
        record.id: record
        for record in db.scalars(select(Education).where(Education.id.in_(entry_ids))).all()
    }
    people = {
        person.military_number: person
        for person in db.scalars(select(Person).where(
            Person.military_number.in_({record.person_id for record in records.values()})
        )).all()
    }
    errors: list[dict[str, Any]] = []
    stale = False
    early_demo_schedules_to_consume: set[int] = set()
    for entry in payload.entries:
        record = records.get(entry.education_id)
        row_errors: list[str] = []
        if record is None:
            row_errors.append("훈련 기록을 찾을 수 없습니다.")
        else:
            person = people.get(record.person_id)
            if person is None:
                row_errors.append("예비군 정보를 찾을 수 없습니다.")
            if record.version != entry.expected_version:
                stale = True
                row_errors.append("기록이 변경되었습니다. 새로고침 후 다시 편집하세요.")
            if person is not None:
                row_errors.extend(_entry_errors(db, record, person, entry, actor, today))
            if record.schedule_id is not None:
                schedule = db.get(TrainingSchedule, record.schedule_id)
                last_session = max((item.session_date for item in schedule.sessions), default=None) if schedule else None
                if (schedule is not None and schedule.demo_early_save_enabled
                        and last_session is not None and last_session >= today):
                    early_demo_schedules_to_consume.add(schedule.id)
        if row_errors:
            errors.append({"education_id": entry.education_id, "errors": row_errors})
    if errors:
        permission_error = any(
            "approver" in message.lower()
            for row in errors for message in row["errors"]
        )
        raise ResultBatchValidationError(errors, 409 if stale else 403 if permission_error else 422)

    for schedule_id in early_demo_schedules_to_consume:
        schedule = db.get(TrainingSchedule, schedule_id)
        if schedule is None or not schedule.demo_early_save_enabled:
            raise HTTPException(status_code=409, detail="The demo early-save allowance changed; reload and try again")
        before = _schedule_snapshot(schedule)
        schedule.demo_early_save_enabled = False
        schedule.demo_early_save_used = True
        schedule.version += 1
        db.flush()
        db.add(AuditLog(
            action="training_schedule.demo_early_save.consume",
            table_name="training_schedule",
            record_id=schedule.id,
            user_id=actor.id,
            actor_label=actor.username,
            before_data=json.dumps(before, ensure_ascii=False),
            after_data=json.dumps(_schedule_snapshot(schedule), ensure_ascii=False),
            created_at=_now(),
        ))

    updated: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    changed_people: dict[str, int] = {}
    for entry in payload.entries:
        record = records[entry.education_id]
        canonical = STATUS_ALIASES[entry.attendance_status]
        before = _record_snapshot(record)
        values = {
            "attendance_status": canonical,
            "training_hours": entry.training_hours,
            "notes": entry.notes,
            "source_kind": payload.source_kind,
            "confirmed_by": actor.username if canonical == "무단불참" else None,
            "confirmed_at": _now() if canonical == "무단불참" else None,
            "version": record.version + 1,
        }
        result = db.execute(
            update(Education)
            .where(Education.id == record.id, Education.version == entry.expected_version)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise ResultBatchValidationError([{
                "education_id": record.id,
                "errors": ["기록이 동시에 변경되었습니다. 묶음 전체를 저장하지 않았습니다."],
            }], 409)
        db.expire(record)
        db.refresh(record)
        after = _record_snapshot(record)
        db.add(AuditLog(
            action="training_result.bulk_confirm",
            table_name="education",
            record_id=record.id,
            user_id=actor.id,
            actor_label=actor.username,
            before_data=json.dumps(before, ensure_ascii=False, sort_keys=True),
            after_data=json.dumps({
                **after,
                "override_reason": entry.override_reason,
                "reversal_reason": entry.reversal_reason,
                "input_source": entry.input_source,
                **(audit_context or {}),
            },
                                  ensure_ascii=False, sort_keys=True),
            created_at=_now(),
        ))
        changed_people[record.person_id] = min(
            changed_people.get(record.person_id, record.education_year), record.education_year
        )
        if entry.override_allowance:
            warnings.append({
                "education_id": record.id,
                "warning": "hours_exceed_remaining_allowance",
                "override_reason": entry.override_reason.strip() if entry.override_reason else "",
            })
        updated.append({
            "education_id": record.id,
            "version": record.version,
            "attendance_status": record.attendance_status,
            "training_hours": record.training_hours,
            "source_kind": record.source_kind,
        })

    for person_id, from_year in changed_people.items():
        recalculate_person(
            db, person_id, from_year, "training_result_bulk_confirmed", actor.username
        )
    db.flush()
    response = {
        "updated": updated,
        "warnings": warnings,
        "replayed": False,
        "recalculated_people": sorted(changed_people),
    }
    db.add(TrainingResultBatch(
        idempotency_key=payload.idempotency_key,
        user_id=actor.id,
        request_hash=request_hash,
        response_data=json.dumps(response, ensure_ascii=False, sort_keys=True),
        created_at=_now(),
    ))
    db.flush()
    return response


def export_results_csv(db: Session, service_year: int | None = None) -> str:
    query = select(Education).where(Education.schedule_id.is_not(None)).order_by(
        Education.education_year, Education.training_year, Education.id
    )
    if service_year is not None:
        query = query.where(Education.education_year == service_year)
    records = db.scalars(query).all()
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "military_number", "name", "service_year", "training_year", "schedule_id",
        "training_type", "training_round", "scheduled_date", "attendance_status",
        "training_hours", "source_kind", "confirmed_by", "notes",
    ])

    for record in records:
        person = db.get(Person, record.person_id)
        writer.writerow([csv_safe_cell(value) for value in [
            record.person_id, person.name if person else "", record.education_year,
            record.training_year or "", record.schedule_id or "", record.training_type,
            record.training_round, record.scheduled_date.isoformat() if record.scheduled_date else "",
            record.attendance_status, record.training_hours, record.source_kind,
            record.confirmed_by or "", record.notes or "",
        ]])
    return output.getvalue()


def csv_safe_cell(value: object) -> object:
    """Prefix spreadsheet formula characters so exported cells are read as text."""
    if isinstance(value, str) and value.lstrip(" \t\r\n")[:1] in CSV_FORMULA_PREFIXES:
        return f"'{value}"
    return value


def _schedule_or_404(db: Session, schedule_id: int) -> TrainingSchedule:
    schedule = db.get(TrainingSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Training schedule not found")
    return schedule


def results_template_csv(db: Session, schedule_id: int) -> bytes:
    _schedule_or_404(db, schedule_id)
    records = db.scalars(select(Education).where(
        Education.schedule_id == schedule_id,
    ).order_by(Education.person_id, Education.id)).all()
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(RESULT_CSV_COLUMNS)
    for record in records:
        has_result = record.attendance_status in VALID_RESULT_STATES
        writer.writerow([csv_safe_cell(value) for value in [
            record.person_id,
            record.attendance_status if has_result else "",
            record.training_hours if has_result else "",
            "",
            record.notes or "",
        ]])
    return output.getvalue().encode("utf-8-sig")


def _decode_results_csv(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        return content.decode("cp949")
    except UnicodeDecodeError as error:
        raise HTTPException(
            status_code=422, detail="CSV 인코딩을 읽을 수 없습니다. UTF-8 또는 CP949(엑셀 한글)로 저장해 주세요.",
        ) from error


def _imported_text(value: str) -> str:
    value = value.strip()
    # Undo the export/template neutralization so a round trip keeps the original text.
    if value.startswith("'") and value[1:].lstrip(" \t")[:1] in CSV_FORMULA_PREFIXES:
        return value[1:]
    return value


def preview_results_import(
    db: Session, schedule_id: int, content: bytes, actor: User,
    today: date | None = None,
) -> dict[str, Any]:
    """Validate an uploaded result CSV against one schedule roster without writing anything."""
    today = today or date.today()
    schedule = _schedule_or_404(db, schedule_id)
    if len(content) > RESULT_CSV_MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"CSV 파일은 {RESULT_CSV_MAX_BYTES // 1024}KB 이하여야 합니다.")
    text_content = _decode_results_csv(content)
    if not text_content.strip():
        raise HTTPException(status_code=422, detail="CSV 파일이 비어 있습니다.")
    try:
        rows = list(csv.reader(io.StringIO(text_content, newline="")))
    except csv.Error as error:
        raise HTTPException(status_code=422, detail=f"CSV 형식을 읽을 수 없습니다: {error}") from error
    header = [cell.strip().lstrip("\ufeff") for cell in rows[0]]
    missing = [column for column in RESULT_CSV_COLUMNS if column not in header]
    if missing:
        raise HTTPException(
            status_code=422,
            detail=f"CSV 머리글에 필요한 열이 없습니다: {', '.join(missing)}. 양식을 내려받아 사용해 주세요.",
        )
    data_rows = [
        (index + 2, row) for index, row in enumerate(rows[1:])
        if any(cell.strip() for cell in row)
    ]
    if len(data_rows) > RESULT_CSV_MAX_ROWS:
        raise HTTPException(status_code=413, detail=f"CSV는 {RESULT_CSV_MAX_ROWS}행 이하여야 합니다.")
    position = {column: header.index(column) for column in RESULT_CSV_COLUMNS}

    def cell(row: list[str], column: str) -> str:
        index = position[column]
        return row[index] if index < len(row) else ""

    records_by_person: dict[str, list[Education]] = {}
    for record in db.scalars(select(Education).where(
        Education.schedule_id == schedule_id,
    ).order_by(Education.id)).all():
        records_by_person.setdefault(record.person_id, []).append(record)
    people = {
        person.military_number: person
        for person in db.scalars(select(Person).where(
            Person.military_number.in_(list(records_by_person)),
        )).all()
    } if records_by_person else {}
    occurrences: dict[str, int] = {}
    for _, row in data_rows:
        military_number = _imported_text(cell(row, "군번"))
        if military_number:
            occurrences[military_number] = occurrences.get(military_number, 0) + 1

    draft: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    skipped = 0
    for row_number, row in data_rows:
        military_number = _imported_text(cell(row, "군번"))

        def issue(kind: str, errors: list[str]) -> None:
            issues.append({
                "row_number": row_number, "military_number": military_number or None,
                "kind": kind, "errors": errors,
            })

        if not military_number:
            issue("invalid", ["군번이 비어 있습니다."])
            continue
        if occurrences.get(military_number, 0) > 1:
            issue("duplicate", [f"같은 군번이 파일에 {occurrences[military_number]}번 있습니다."])
            continue
        records = records_by_person.get(military_number, [])
        if not records:
            issue("unmatched", ["선택한 훈련일정에 배정된 인원이 아닙니다."])
            continue
        if len(records) > 1:
            issue("invalid", ["이 일정에 같은 군번의 기록이 여러 개 있어 자동으로 맞출 수 없습니다."])
            continue
        record = records[0]
        result = _imported_text(cell(row, "결과"))
        hours_text = _imported_text(cell(row, "인정시간"))
        override_text = _imported_text(cell(row, "시간 초과 허용"))
        notes = _imported_text(cell(row, "메모"))
        if not result:
            skipped += 1
            continue
        row_errors: list[str] = []
        if result not in VALID_RESULT_STATES:
            row_errors.append(f"결과 '{result}'는 지원하지 않습니다. ({', '.join(sorted(VALID_RESULT_STATES))})")
        hours: int | None = None
        counted_result = result in {"이수", "참석"} or (result == "조기퇴소" and EARLY_DISMISSAL_COUNTS_HOURS)
        if hours_text == "":
            hours = None if counted_result else 0
            if hours is None:
                row_errors.append("인정시간이 비어 있습니다.")
        elif not hours_text.isdigit():
            row_errors.append(f"인정시간 '{hours_text}'은 0 이상의 정수여야 합니다.")
        else:
            hours = int(hours_text)
        if override_text.lower() in CSV_TRUE_VALUES:
            override = True
        elif override_text.lower() in CSV_FALSE_VALUES:
            override = False
        else:
            override = False
            row_errors.append(f"시간 초과 허용 '{override_text}'은 Y 또는 N으로 입력해 주세요.")
        if row_errors:
            issue("invalid", row_errors)
            continue
        try:
            entry = TrainingResultEntry(
                education_id=record.id, expected_version=record.version,
                attendance_status=result, training_hours=hours,
                notes=notes or None, override_allowance=override,
            )
        except ValidationError as error:
            issue("invalid", [str(item.get("msg")) for item in error.errors()])
            continue
        person = people.get(record.person_id)
        if person is None:
            issue("invalid", ["예비군 정보를 찾을 수 없습니다."])
            continue
        entry_errors = _entry_errors(db, record, person, entry, actor, today)
        needs_input = [
            message for message in entry_errors
            if message in {OVERRIDE_REASON_REQUIRED, REVERSAL_REASON_REQUIRED}
        ]
        blocking = [message for message in entry_errors if message not in needs_input]
        if blocking:
            issue("invalid", blocking)
            continue
        draft.append({
            "row_number": row_number,
            "education_id": record.id,
            "expected_version": record.version,
            "military_number": record.person_id,
            "name": person.name,
            "attendance_status": entry.attendance_status,
            "training_hours": entry.training_hours,
            "override_allowance": override,
            "notes": entry.notes,
            "needs_input": needs_input,
        })
    return {
        "schedule_id": schedule.id,
        "draft": draft,
        "issues": issues,
        "skipped": skipped,
        "total_rows": len(data_rows),
    }
