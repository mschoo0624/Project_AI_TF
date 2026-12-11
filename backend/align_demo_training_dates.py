"""Align demo training periods and venues without resetting people or business history."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from demo_training_dates import (
    DemoOperationRequest, demo_training_location, demo_training_sessions,
    plan_demo_operation_sessions,
)
from user.app.services.training import (
    TYPE_I_TRAINING_NAMES, TYPE_II_TRAINING_NAMES, training_record_required_hours,
)
from user.app.services.training_recalculation import _training_type_key


def _shift(value: str | None, delta: timedelta, *, weekday: bool = False) -> str | None:
    if not value:
        return value
    parsed = datetime.fromisoformat(value) if len(value) > 10 else date.fromisoformat(value)
    parsed += delta
    if weekday and parsed.weekday() > 4:
        parsed -= timedelta(days=parsed.weekday() - 4)
    return parsed.isoformat(sep=" ") if isinstance(parsed, datetime) else parsed.isoformat()


def _fixture_records(records: list[sqlite3.Row]) -> list[sqlite3.Row]:
    examples = json.loads((Path(__file__).parent / "demo_data/prosecution_examples.json").read_text(encoding="utf-8"))
    known = {
        (person["attributes"]["military_number"], item["service_year"],
         date.fromisoformat(item["start_date"]).year, item["training_type"],
         item["training_round"], item["attendance_status"], item["completed_hours"], item["notes"])
        for person in examples["people"] for item in person["trainings"]
    }
    return [row for row in records if row["notes"] == "가상 테스트 자료" or (
        row["person_id"], row["education_year"], row["training_year"], row["training_type"],
        row["training_round"], row["attendance_status"], row["training_hours"], row["notes"],
    ) in known]


def align_generated_training(db, *, person_ids: set[str] | frozenset[str] | None = None) -> dict[str, int]:
    """Share alignment with seed tools inside their existing transaction."""
    db.flush()
    connection = db.connection().connection.driver_connection
    row_factory = connection.row_factory
    try:
        report = align_dates(connection, strict_fixtures=True, person_ids=person_ids)
    finally:
        connection.row_factory = row_factory
    db.expire_all()
    return report


def align_dates(connection: sqlite3.Connection, *, strict_fixtures: bool = False,
                person_ids: set[str] | frozenset[str] | None = None) -> dict[str, int]:
    """Caller owns the transaction. Only explicitly identified demo education is edited."""
    connection.row_factory = sqlite3.Row
    columns = {row[1] for row in connection.execute("PRAGMA table_info(person)")}
    fixture = "p.is_test_data = 1 OR " if "is_test_data" in columns else ""
    records = list(connection.execute(f"""
        SELECT e.*, p.branch, p.rank, p.position, p.unit,
               COALESCE(a.mobilization_status, p.mobilization_status) AS designation
        FROM education e JOIN person p ON p.military_number = e.person_id
        LEFT JOIN annual_status a ON a.person_id = e.person_id AND a.service_year = e.education_year
        WHERE ({fixture}(p.military_number GLOB 'TEST-[0-9][0-9][0-9][0-9]'
               AND p.name LIKE '가상%' AND e.notes = '가상 테스트 자료'))
          AND e.scheduled_date IS NOT NULL AND e.source_kind != 'estimated'
        ORDER BY e.id
    """))
    records = [row for row in records if row["training_type"] in
               TYPE_I_TRAINING_NAMES | TYPE_II_TRAINING_NAMES | {"기본훈련", "학생예비군"}
               or row["training_type"].startswith("작계훈련")]
    if strict_fixtures:
        records = _fixture_records(records)
    if person_ids is not None:
        records = [row for row in records if row["person_id"] in person_ids]
    if not records:
        if strict_fixtures:
            return {"checked_education": 0}
        raise ValueError("No marked demo training records found; nothing changed.")
    selected_ids = {row["id"] for row in records}
    schedule_ids = {row["schedule_id"] for row in records if row["schedule_id"] is not None}
    for schedule_id in schedule_ids:
        linked = {row[0] for row in connection.execute(
            "SELECT id FROM education WHERE schedule_id = ?", (schedule_id,))}
        if linked - selected_ids:
            raise ValueError(f"Schedule {schedule_id} is shared with non-demo records; nothing changed.")

    counts: Counter[str] = Counter()
    changed_schedules: dict[int, tuple] = {}
    new_schedules: dict[tuple, int] = {}
    split_schedules: dict[tuple, int] = {}
    if "location" not in {row[1] for row in connection.execute("PRAGMA table_info(training_schedule)")}:
        connection.execute("ALTER TABLE training_schedule ADD COLUMN location VARCHAR(200)")
    notification_columns = {row[1] for row in connection.execute("PRAGMA table_info(training_notification)")}
    stamp = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(sep=" ")
    prepared: dict[int, tuple] = {}
    operation_requests = []
    occupied_days: dict[str, set[date]] = {}
    for item in connection.execute("""
        SELECT e.id, e.person_id, COALESCE(t.session_date, e.scheduled_date) AS day
        FROM education e LEFT JOIN training_session t ON t.schedule_id=e.schedule_id
        WHERE e.source_kind != 'estimated'
    """):
        if item["id"] not in selected_ids and item["day"]:
            occupied_days.setdefault(item["person_id"], set()).add(date.fromisoformat(item["day"]))
    for row in records:
        old_start = date.fromisoformat(row["scheduled_date"])
        schedule_id = row["schedule_id"]
        existing = list(connection.execute(
            "SELECT * FROM training_session WHERE schedule_id = ? ORDER BY day_number", (schedule_id,)))
        required = sum(item["credited_hours"] for item in existing) or training_record_required_hours(
            row["training_type"], row["education_year"], row["designation"],
            row["branch"], row["rank"], row["position"],
        )
        if required not in {6, 8, 12, 28, 32}:
            raise ValueError(f"Education {row['id']}: unsupported demo hours {required}.")
        # The schedule is the date source when it exists; a stale person date follows it.
        anchor = min(date.fromisoformat(item["session_date"]) for item in existing) if existing else old_start
        sessions = demo_training_sessions(
            anchor, row["training_type"], required,
            completed=row["attendance_status"] in {"이수", "completed"},
        )
        unit = row["unit"]
        if row["training_type"].startswith("작계훈련") and not unit:
            if connection.execute("SELECT 1 FROM sqlite_master WHERE name='organization_node'").fetchone():
                root = connection.execute("SELECT name FROM organization_node WHERE kind='root' ORDER BY id LIMIT 1").fetchone()
                unit = root[0] if root else None
        location = demo_training_location(row["training_type"], required, unit)
        prepared[row["id"]] = (existing, sessions, location)
        if row["training_type"].startswith("작계훈련"):
            completed = row["attendance_status"] in {"이수", "completed"}
            preserve_window = (required == 12 and not completed) or row["attendance_status"] in {
                "scheduled", "훈련 예정", "연기", "postponed", "보류", "round_hold", "조기퇴소",
            }
            operation_requests.append(DemoOperationRequest(
                key=row["id"], person_id=row["person_id"], year=anchor.year,
                training_round=row["training_round"], hours=required, anchor=anchor,
                location=location, completed=completed, notes=row["notes"] or "",
                not_before=anchor - timedelta(days=anchor.weekday()) if preserve_window else None,
            ))
        else:
            occupied_days.setdefault(row["person_id"], set()).update(day for day, _ in sessions)
    operation_sessions = plan_demo_operation_sessions(operation_requests, occupied_days=occupied_days)
    for row in records:
        old_start = date.fromisoformat(row["scheduled_date"])
        schedule_id = row["schedule_id"]
        existing, sessions, location = prepared[row["id"]]
        sessions = operation_sessions.get(row["id"], sessions)
        start, end = sessions[0][0], sessions[-1][0]
        delta = start - old_start
        # Shared operation schedules split when units or assigned weekdays differ.
        original_schedule = schedule_id
        split_key = (original_schedule, sessions, location)
        if schedule_id in changed_schedules and changed_schedules[schedule_id] != (sessions, location):
            schedule_id = split_schedules.get(split_key)
        if schedule_id is None:
            key = (row["training_type"], row["education_year"], row["training_round"], sessions, location)
            schedule_id = new_schedules.get(key)
            if schedule_id is None:
                cursor = connection.execute("""
                    INSERT INTO training_schedule
                    (title, training_type, training_round, service_year, location, status,
                     created_at, updated_at, version, demo_early_save_enabled, demo_early_save_used)
                    VALUES (?, ?, ?, ?, ?, 'scheduled', ?, ?, 1, 0, 0)
                """, (f"가상 {row['training_type']} {start} ({row['education_year']}년차 {row['training_round']}차)",
                      row["training_type"], row["training_round"], row["education_year"], location, stamp, stamp))
                schedule_id = cursor.lastrowid
                new_schedules[key] = schedule_id
                counts["created_schedules"] += 1
            existing = []
        if original_schedule is not None:
            split_schedules[split_key] = schedule_id
        if schedule_id in changed_schedules and changed_schedules[schedule_id] != (sessions, location):
            raise ValueError(f"Schedule {schedule_id} has conflicting demo dates.")
        if schedule_id not in changed_schedules:
            saved = tuple((date.fromisoformat(item["session_date"]), item["credited_hours"]) for item in existing)
            if saved != sessions:
                connection.execute("DELETE FROM training_session WHERE schedule_id = ?", (schedule_id,))
                connection.executemany("""
                    INSERT INTO training_session (schedule_id, day_number, session_date, credited_hours)
                    VALUES (?, ?, ?, ?)
                """, [(schedule_id, index, day.isoformat(), hours)
                      for index, (day, hours) in enumerate(sessions, 1)])
            old_location = connection.execute("SELECT location FROM training_schedule WHERE id=?", (schedule_id,)).fetchone()[0]
            if saved != sessions or old_location != location:
                if schedule_id == row["schedule_id"]:
                    connection.execute("UPDATE training_schedule SET location=?, version=version+1, updated_at=? WHERE id=?",
                                       (location, stamp, schedule_id))
                    counts["updated_schedules"] += 1
            changed_schedules[schedule_id] = (sessions, location)

        confirmed = _shift(row["confirmed_at"], delta)
        if confirmed and datetime.fromisoformat(confirmed).date() < end:
            # Original test records confirm at their first day's midnight. A multi-day
            # completed/absent result belongs after the final session, not before it.
            confirmed = datetime.combine(end, datetime.fromisoformat(confirmed).time()).isoformat(sep=" ")
        if (row["scheduled_date"], row["schedule_id"], row["confirmed_at"]) != (
                start.isoformat(), schedule_id, confirmed):
            connection.execute("""
                UPDATE education SET scheduled_date=?, schedule_id=?, confirmed_at=?, version=version+1
                WHERE id=?
            """, (start.isoformat(), schedule_id, confirmed, row["id"]))
            counts["updated_education"] += 1
        if delta:
            notification = connection.execute(
                "SELECT * FROM training_notification WHERE education_id=?", (row["id"],)).fetchone()
            if notification:
                changes = {name: _shift(notification[name], delta, weekday=True)
                           for name in ("issued_at", "delivered_at", "last_attempt_at")
                           if name in notification_columns and notification[name]}
                if changes:
                    assignments = ", ".join(f"{name}=?" for name in changes)
                    connection.execute(f"UPDATE training_notification SET {assignments}, updated_at=? WHERE education_id=?",
                                       (*changes.values(), stamp, row["id"]))
                    counts["updated_notifications"] += 1
            for application in connection.execute("""
                SELECT id, start_date, end_date FROM postponement
                WHERE education_record_id=? AND category='policy.test'
            """, (row["id"],)).fetchall():
                if application["start_date"] or application["end_date"]:
                    connection.execute("UPDATE postponement SET start_date=?, end_date=? WHERE id=?",
                                       (_shift(application["start_date"], delta),
                                        _shift(application["end_date"], delta), application["id"]))
                    counts["updated_applications"] += 1
        counts["checked_education"] += 1
    venue_days: dict[tuple[str, str], str] = {}
    person_days: dict[tuple[str, str], int] = {}
    for item in connection.execute("""
        SELECT e.id, e.person_id, e.training_type, s.location, t.session_date
        FROM education e JOIN training_schedule s ON s.id=e.schedule_id
        JOIN training_session t ON t.schedule_id=s.id
    """):
        if item["id"] not in selected_ids:
            continue
        kind = "작계훈련" if item["training_type"].startswith("작계훈련") else _training_type_key(item["training_type"])
        venue_day = (item["location"], item["session_date"])
        if venue_days.setdefault(venue_day, kind) != kind:
            raise ValueError(f"Different demo training kinds share {venue_day}; roll back the update.")
        person_day = (item["person_id"], item["session_date"])
        if person_days.setdefault(person_day, item["id"]) != item["id"]:
            raise ValueError(f"Demo person has overlapping training at {person_day}; roll back the update.")
    violations = connection.execute("PRAGMA foreign_key_check").fetchall()
    if violations or connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError(f"Database integrity verification failed: {violations}")
    return dict(counts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="Back up and save; otherwise inspect a memory copy")
    args = parser.parse_args()
    path = args.db.resolve(strict=True)
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as source:
        if args.apply:
            backup = path.parent / "db_backups" / datetime.now().strftime("%Y%m%d-%H%M%S-%f-training-dates") / path.name
            backup.parent.mkdir(parents=True, exist_ok=False)
            with sqlite3.connect(backup) as target:
                source.backup(target)
                if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise RuntimeError("Backup integrity verification failed")
            print(f"Backup: {backup}")
        else:
            with sqlite3.connect(":memory:") as target:
                source.backup(target)
                print(json.dumps(align_dates(target, strict_fixtures=True), ensure_ascii=False))
            return
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE")
        report = align_dates(connection, strict_fixtures=True)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
