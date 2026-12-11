"""Restore the six curated complaint examples without resetting other personnel."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import sqlite3
import tempfile

from sqlalchemy import create_engine, delete, event, or_, select, text
from sqlalchemy.orm import Session

from align_demo_training_dates import align_generated_training
from demo_training_dates import demo_training_location, demo_training_sessions
from user.app import models  # noqa: F401: register tables for dependency ordering
from user.app.database import Base
from user.app.models.annual_status import AnnualStatus
from user.app.models.education import Education
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.training_recalculation import TrainingCarryover
from user.app.models.training_schedule import TrainingNotification, TrainingSchedule, TrainingSession
from user.app.services.training_recalculation import _today_korea, recalculate_person, service_year_for_date


_EXAMPLES = json.loads((Path(__file__).parent / "demo_data/prosecution_examples.json").read_text(encoding="utf-8"))
EXAMPLE_PERSON_IDS = frozenset(item["attributes"]["military_number"] for item in _EXAMPLES["people"])
LEGACY_PERSON_IDS = frozenset(f"TEST-{number:04d}" for number in range(31, 41))


def seed_prosecution_examples(db: Session, *, today: date, align_calendar: bool = True) -> list[Person]:
    """Insert source facts and recalculate with current rules; the caller commits."""
    if db.scalar(select(Person.military_number).where(Person.military_number.in_(EXAMPLE_PERSON_IDS)).limit(1)):
        raise ValueError("고발 예시 군번이 이미 존재합니다. 기존 인원을 덮어쓰지 않습니다.")
    unit = db.scalar(select(OrganizationNode.name).where(OrganizationNode.kind == "root")
                     .order_by(OrganizationNode.id).limit(1))
    schedules: dict[tuple, TrainingSchedule] = {}
    people = []
    for spec in _EXAMPLES["people"]:
        attributes = dict(spec["attributes"])
        for field in ("discharge_date", "callup_release_date"):
            if attributes.get(field):
                attributes[field] = date.fromisoformat(attributes[field])
        # Keep the historical dates; the person's current year advances normally.
        base_date = attributes.get("callup_release_date") or attributes.get("discharge_date")
        if base_date:
            attributes["service_year"] = service_year_for_date(base_date, today)
        person = Person(**attributes)
        db.add(person)
        db.flush()
        people.append(person)
        for annual in spec["annual_statuses"]:
            db.add(AnnualStatus(person_id=person.military_number, **annual))
        for training in spec["trainings"]:
            kind = training["training_type"]
            hours = training["required_hours"]
            sessions = demo_training_sessions(date.fromisoformat(training["start_date"]), kind, hours,
                                              completed=training["completed"])
            start, end = sessions[0][0], sessions[-1][0]
            location = demo_training_location(kind, hours, unit)
            if kind.startswith("작계") and not location:
                raise ValueError("작계훈련 장소에 사용할 동대 편제가 없습니다.")
            key = (kind, training["service_year"], training["training_round"], sessions, location)
            if key not in schedules:
                schedules[key] = TrainingSchedule(
                    title=f"{start.year}년 {kind} {training['training_round']}차",
                    training_type=kind, training_round=training["training_round"],
                    service_year=training["service_year"], location=location,
                    sessions=[TrainingSession(day_number=index, session_date=day, credited_hours=credit)
                              for index, (day, credit) in enumerate(sessions, 1)],
                )
            record = Education(
                person_id=person.military_number, education_year=training["service_year"],
                training_year=start.year, scheduled_date=start, schedule=schedules[key],
                training_type=kind, training_round=training["training_round"],
                training_hours=training["completed_hours"], attendance_status=training["attendance_status"],
                confirmed_by=training["confirmed_by"],
                confirmed_at=datetime.combine(end, time(18)) - timedelta(hours=9),
                absence_reason=training["absence_reason"], notes=training["notes"],
            )
            db.add(record)
            db.flush()
            delivery_day = start - timedelta(days=training["receipt_lead_days"])
            while delivery_day.weekday() >= 5:
                delivery_day -= timedelta(days=1)
            # Delivery timestamps are UTC-naive in storage, displayed as 14:30 KST.
            delivered = datetime.combine(delivery_day, time(14, 30)) - timedelta(hours=9)
            db.add(TrainingNotification(
                education_id=record.id, status="sent", issued_at=delivered,
                delivered_at=delivered, recipient=f"{person.name}(본인)",
                deliverer=training["deliverer"], last_attempt_at=delivered,
            ))
    if align_calendar:
        align_generated_training(db, person_ids=EXAMPLE_PERSON_IDS)
        for person in people:
            recalculate_person(db, person.military_number, reason="prosecution_examples_restored",
                               actor="홍길동", today=today)
    return people


def replace_prosecution_examples(db: Session, *, today: date) -> dict[str, object]:
    """Replace only the identified ten fixtures, preserving unrelated rows and history."""
    from user.app.api.reservists import list_prosecution_targets

    existing = set(db.scalars(select(Person.military_number)))
    old = existing & LEGACY_PERSON_IDS
    restored = existing & EXAMPLE_PERSON_IDS
    if not old and restored == EXAMPLE_PERSON_IDS:
        return {"removed": 0, "created": 0, "unchanged": 6}
    if old != LEGACY_PERSON_IDS or restored:
        raise ValueError("교체할 기존 고발 예시 10명 또는 새 예시 군번의 상태를 확인하세요.")
    people = list(db.scalars(select(Person).where(Person.military_number.in_(old))))
    if any(not person.is_test_data or not person.name.startswith(("가상일형고발", "가상이형3"))
           for person in people):
        raise ValueError("기존 고발 예시로 식별되지 않는 인원이 있어 교체를 중단합니다.")
    targets_before = {row["military_number"] for row in list_prosecution_targets(db)}
    records = list(db.scalars(select(Education).where(Education.person_id.in_(old))))
    education_ids = {row.id for row in records}
    schedule_ids = {row.schedule_id for row in records if row.schedule_id is not None}
    carryover_ids = set(db.scalars(select(TrainingCarryover.id).where(TrainingCarryover.person_id.in_(old))))
    references = {
        ("person", "military_number"): old,
        ("education", "id"): education_ids,
        ("training_carryover", "id"): carryover_ids,
    }
    # Remove direct dependents in FK order. Unknown deeper references fail atomically.
    # Worklog snapshots and audit history deliberately retain their original contents.
    for table in reversed(Base.metadata.sorted_tables):
        conditions = [fk.parent.in_(references[(fk.column.table.name, fk.column.name)])
                      for fk in table.foreign_keys
                      if references.get((fk.column.table.name, fk.column.name))]
        if conditions:
            db.execute(delete(table).where(or_(*conditions)))
    db.execute(delete(Person).where(Person.military_number.in_(old)))
    orphan_schedules = set(db.scalars(select(TrainingSchedule.id).where(
        TrainingSchedule.id.in_(schedule_ids),
        ~TrainingSchedule.id.in_(select(Education.schedule_id).where(Education.schedule_id.is_not(None))),
    )))
    db.execute(delete(TrainingSession).where(TrainingSession.schedule_id.in_(orphan_schedules)))
    db.execute(delete(TrainingSchedule).where(TrainingSchedule.id.in_(orphan_schedules)))
    db.expire_all()
    created = seed_prosecution_examples(db, today=today)
    db.flush()
    actual = {row["military_number"] for row in list_prosecution_targets(db)}
    if actual != (targets_before - old) | EXAMPLE_PERSON_IDS:
        raise ValueError("교체 후 고발 대상 판정이 예시 6명과 일치하지 않습니다.")
    if db.execute(text("PRAGMA foreign_key_check")).all():
        raise ValueError("고발 예시 교체 후 참조 무결성 검사에 실패했습니다.")
    return {"removed": len(old), "created": len(created), "unchanged": 0,
            "people": [person.name for person in created]}


def _snapshot(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original, \
            closing(sqlite3.connect(destination)) as backup:
        original.backup(backup)
        if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("DB 백업 무결성 검사에 실패했습니다.")


def _apply(path: Path) -> dict[str, object]:
    from user.app import database

    engine = create_engine("sqlite:///" + path.as_posix())

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    original_engine = database.engine
    try:
        # Standalone tool only: run the existing additive migrations for older demo DBs.
        database.engine = engine
        database.init_db(repair_legacy_data=False)
        with Session(engine) as db, db.begin():
            db.execute(text("BEGIN IMMEDIATE"))
            return replace_prosecution_examples(db, today=_today_korea())
    finally:
        database.engine = original_engine
        engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="백업 후 지정 DB에 적용 (기본: 임시 사본 검증)")
    args = parser.parse_args()
    source = args.db.resolve(strict=True)
    if args.apply:
        backup = source.parent / "db_backups" / datetime.now().strftime("%Y%m%d-%H%M%S-%f-prosecution-examples") / source.name
        _snapshot(source, backup)
        report = _apply(source)
        report["backup"] = str(backup)
    else:
        with tempfile.TemporaryDirectory(prefix="aitf-prosecution-preview-") as directory:
            copy = Path(directory) / source.name
            _snapshot(source, copy)
            report = _apply(copy)
    print(json.dumps({"database": str(source), "applied": args.apply, **report}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
