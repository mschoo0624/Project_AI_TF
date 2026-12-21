"""Preview canonical result corrections in memory before touching persisted rows."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import date

from fastapi import HTTPException
from sqlalchemy import create_engine, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.database import Base
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.training_schedule import TrainingResultBatch
from user.app.models.user import User
from user.app.schemas.training_results import PersonResultCorrection, TrainingResultBatchConfirm
from user.app.services.training import all_training_progress
from user.app.services.training_planning import planning_now, training_planning
from user.app.services.training_results import confirm_result_batch

_TIMESTAMPS = {"updated_at", "recalculated_at", "confirmed_at", "created_at"}
_LABELS = {
    "education": "훈련 기록", "training_carryover": "이월",
    "training_carryover_resolution": "이월 충당", "training_year_result": "연차별 집계",
    "training_round_state": "차수 상태", "annual_status": "연도별 동원 구분",
    "training_schedule": "훈련 일정", "training_session": "훈련 날짜",
    "training_status_policy": "훈련 상태 정책",
}


def past_result(record: Education, person: Person, today: date) -> bool:
    return bool(
        (record.training_year is not None and record.training_year < today.year)
        or (person.service_year is not None and record.education_year < person.service_year)
    )


def _json(value):
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _state(db: Session, person_id: str) -> dict:
    records = list(db.scalars(select(Education).where(Education.person_id == person_id)))
    education_ids = [record.id for record in records]
    schedule_ids = [record.schedule_id for record in records if record.schedule_id is not None]
    carryovers = Base.metadata.tables["training_carryover"]
    carryover_ids = list(db.scalars(select(carryovers.c.id).where(carryovers.c.person_id == person_id)))
    state = {}
    for table in sorted(Base.metadata.tables.values(), key=lambda item: item.name):
        if table.name == "person":
            condition = table.c.military_number == person_id
        elif "person_id" in table.c:
            condition = table.c.person_id == person_id
        elif table.name == "training_schedule":
            condition = table.c.id.in_(schedule_ids)
        elif table.name == "training_session":
            condition = table.c.schedule_id.in_(schedule_ids)
        elif table.name == "training_carryover_resolution":
            condition = or_(table.c.carryover_id.in_(carryover_ids), table.c.education_id.in_(education_ids))
        elif table.name in {"training_status_policy", "training_rollover_run"}:
            condition = True
        else:
            continue
        state[table.name] = {
            json.dumps([_json(row[column.name]) for column in table.primary_key.columns]): _json(dict(row))
            for row in db.execute(select(table).where(condition)).mappings()
        }
    return state


def _changes(before: dict, after: dict) -> list[dict]:
    changes = []
    for table in sorted(before.keys() | after.keys()):
        old, new = before.get(table, {}), after.get(table, {})
        for key in sorted(old.keys() | new.keys()):
            previous, following = old.get(key), new.get(key)
            if previous == following:
                continue
            displayed = None if following is None else {
                field: "저장 시각" if field in _TIMESTAMPS and value is not None
                and value != (previous or {}).get(field) else value
                for field, value in following.items()
            }
            changes.append({
                "table": table, "label": _LABELS.get(table, "관련 기록"),
                "key": key, "before": previous, "after": displayed,
            })
    return changes


@contextmanager
def _memory_copy(db: Session):
    if db.get_bind().dialect.name != "sqlite":
        raise HTTPException(503, "현재 데이터베이스에서는 안전한 미리보기를 사용할 수 없습니다.")
    source = db.connection().connection.driver_connection
    if not isinstance(source, sqlite3.Connection):
        raise HTTPException(503, "데이터베이스 복사 기능을 확인할 수 없습니다.")
    engine = create_engine("sqlite://", poolclass=StaticPool)
    try:
        with engine.connect() as connection:
            target = connection.connection.driver_connection
            # iterdump also works inside BEGIN IMMEDIATE and with WAL databases.
            target.executescript("\n".join(source.iterdump()))
        with Session(engine) as copy:
            yield copy
    finally:
        engine.dispose()


def _request(db: Session, person_id: str, payload: PersonResultCorrection, today: date):
    person = db.get(Person, person_id)
    record = db.get(Education, payload.entry.education_id)
    if person is None or record is None or record.person_id != person_id:
        raise HTTPException(404, "선택한 인원의 훈련 기록을 찾을 수 없습니다.")
    if (db.get(TrainingResultBatch, payload.idempotency_key) is None
            and past_result(record, person, today) and not payload.correction_reason.strip()):
        raise HTTPException(422, "과거 연차의 결과를 바꾸려면 정정 사유가 필요합니다.")
    batch = TrainingResultBatchConfirm(
        idempotency_key=payload.idempotency_key, entries=[payload.entry.model_copy(deep=True)],
    )
    context = {"source": "훈련현황", "correction_reason": payload.correction_reason.strip()}
    return person, batch, context


def _hours(db: Session, person_id: str, now) -> dict:
    person = db.get(Person, person_id)
    planning = training_planning(db, as_of=now, person_id=person_id).people[0]
    return {
        "years": _json(all_training_progress(db, person)),
        "current_hours": planning.current_hours.model_dump(),
        "projected_carryover_hours": planning.projected_carryover_hours,
        "target_year": planning.as_of.year + 1,
    }


def preview_person_result(db: Session, person_id: str, payload: PersonResultCorrection, actor: User) -> dict:
    now = planning_now()
    _, batch, context = _request(db, person_id, payload, now.date())
    with _memory_copy(db) as copy:
        before = _state(copy, person_id)
        old_hours = _hours(copy, person_id, now)
        confirm_result_batch(copy, batch, actor, today=now.date(), audit_context=context)
        copy.flush()
        changes = _changes(before, _state(copy, person_id))
        hours = _hours(copy, person_id, now)
    token_data = {
        "state": before, "request": payload.model_dump(exclude={"preview_token"}),
        "actor": [actor.id, actor.role], "date": now.date().isoformat(), "changes": changes,
        "hours": hours,
    }
    token = hashlib.sha256(json.dumps(
        token_data, ensure_ascii=False, sort_keys=True, default=str,
    ).encode("utf-8")).hexdigest()
    return {
        "preview_token": token, "as_of": now.isoformat(),
        "before": old_hours, "after": hours, "changes": changes,
        "timestamp_note": "생성·정정 시각은 실제 저장 시각으로 기록됩니다.",
    }


def save_person_result(db: Session, person_id: str, payload: PersonResultCorrection, actor: User) -> dict:
    now = planning_now()
    _, batch, context = _request(db, person_id, payload, now.date())
    if db.get(TrainingResultBatch, payload.idempotency_key) is not None:
        return confirm_result_batch(db, batch, actor, today=now.date(), audit_context=context)
    preview = preview_person_result(db, person_id, payload, actor)
    if not payload.preview_token or payload.preview_token != preview["preview_token"]:
        raise HTTPException(409, "자료가 변경되었습니다. 입력은 유지됩니다. 다시 미리보기를 확인해 주세요.")
    before = _state(db, person_id)
    result = confirm_result_batch(db, batch, actor, today=now.date(), audit_context=context)
    if _changes(before, _state(db, person_id)) != preview["changes"]:
        raise HTTPException(409, "미리보기와 저장 결과가 달라 전체 저장을 취소했습니다. 다시 검토해 주세요.")
    result["preview"] = preview
    stored = db.get(TrainingResultBatch, payload.idempotency_key)
    stored.response_data = json.dumps(result, ensure_ascii=False, default=str, sort_keys=True)
    return result
