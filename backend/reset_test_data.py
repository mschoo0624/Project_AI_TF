"""Explicit, backed-up replacement of demo accounts and personnel in the shared DB."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3

from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from align_demo_training_dates import align_generated_training
from demo_prosecution import EXAMPLE_PERSON_IDS, LEGACY_PERSON_IDS, seed_prosecution_examples
from demo_training_dates import (
    DEMO_TRAINING_LOCATIONS, demo_training_location, demo_training_sessions,
)
from user.app import models  # noqa: F401
from user.app.database import Base, main_db_path
from user.app.models.annual_status import AnnualStatus
from user.app.models.assignment import Assignment
from user.app.models.audit_log import AuditLog
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.models.training_schedule import TrainingNotification, TrainingSchedule, TrainingSession
from user.app.models.transfer_intake import TransferIntake
from user.app.models.unit_schedule import UnitSchedule
from user.app.models.user import User
from user.app.schemas.person import PersonRead
from user.app.schemas.transfer_intake import TransferIntakeCreate
from user.app.services import travel, travel_tasks
from user.app.services.auth import hash_password
from user.app.services.person_status import operational_statuses
from user.app.services.assignment import reconcile_assignment_eligibility
from user.app.services.specialties import demo_specialty
from user.app.services.training import training_plan
from user.app.services.training_recalculation import _today_korea, recalculate_person
from user.app.seeds.demo_personnel import RETIRED_PERSON_NAMES, RETIRED_SCENARIOS

TEST_PASSWORD = "DemoOnly!2026"
SCENARIOS = (
    "신규0년차", "편성가능", "편성완료", "올해이수", "조기퇴소", "불참미확정",
    "일형고발", "이형3회고발", "보류승인", "보류대기", "보류반려", "보류만료",
    "보류예정", "연기승인", "연기대기", "연기반려", "결과미등록", "학생이수",
    "학생검토", "국외체류", "귀국완료", "국외보류", "올해완료이월잔여", "7년차이월",
)
# Keep the other scenario IDs stable; these two blocks were replaced by six named examples.
RETIRED_PROSECUTION_SCENARIOS = frozenset({6, 7})
STANDARD_PERSON_IDS = (frozenset(f"TEST-{number:04d}" for number in range(1, 121))
                       - LEGACY_PERSON_IDS - RETIRED_PERSON_NAMES.keys())
ACCOUNTS = (
    ("demo-chief", "approver", "310101", "동대장", True),
    ("demo-clerk", "scheduler", "310101", "상근예비역", True),
    ("demo-other", "approver", "310102", "동대장", True),
    ("demo-audit", "viewer", "3101", "감사실", True),
    ("demo-outside", "viewer", "9999", "감사실", True),
    ("demo-disabled", "scheduler", "310101", "상근예비역", False),
)
PRESERVED_TABLES = {"squad", "organization_node", "training_status_policy"}
EXTRA_TABLES = ("worklog_revision", "worklog_event", "worklog_day", "submissions")


def _record(db: Session, person: Person, year: int, kind: str, hours: int,
            day: date, status: str = "이수", round_number: int = 1,
            confirmed: bool = True, *, required_hours: int, actor: User,
            schedules: dict[tuple, TrainingSchedule],
            not_before: date | None = None, as_of: date | None = None) -> Education:
    sessions = demo_training_sessions(day, kind, required_hours, not_before=not_before,
                                      completed=status == "이수")
    day, last_day = sessions[0][0], sessions[-1][0]
    if status == "이수" and as_of is not None and last_day > as_of:
        status, hours, confirmed = "훈련 예정", 0, False
    row = Education(
        person_id=person.military_number, education_year=year,
        training_year=day.year, scheduled_date=day, training_type=kind,
        training_round=round_number, attendance_status=status, training_hours=hours,
        confirmed_by="demo-chief" if confirmed else None,
        confirmed_at=datetime.combine(last_day, datetime.min.time()) if confirmed else None,
        notes="가상 테스트 자료",
    )
    location = demo_training_location(kind, required_hours, person.unit)
    key = (kind, year, round_number, sessions, location)
    if key not in schedules:
        schedules[key] = TrainingSchedule(
            title=f"가상 {year}년차 {kind} {round_number}차",
            location=location,
            training_type=kind, training_round=round_number, service_year=year,
            created_by_user_id=actor.id,
            sessions=[TrainingSession(day_number=index, session_date=day, credited_hours=credit)
                      for index, (day, credit) in enumerate(sessions, start=1)],
        )
    row.schedule = schedules[key]
    db.add(row)
    db.flush()
    return row


def _plan(person: Person, year: int) -> list[dict[str, int | str]]:
    return training_plan(year, person.mobilization_status, person.branch, person.rank, person.position)


def _test_rank(number: int, rank: str) -> str:
    scenario, variant = divmod(number - 1, 5)
    if variant == 4 and (scenario <= 14 or scenario in {16, 20, 22, 23}):
        return "병장"
    return rank


def _seed_person(db: Session, scenario: int, variant: int, squads: list[Squad],
                 actor: User, today: date, schedules: dict[tuple, TrainingSchedule]) -> Person:
    if scenario in RETIRED_PROSECUTION_SCENARIOS | RETIRED_SCENARIOS:
        raise ValueError("Retired demo scenarios must not be recreated")
    number = scenario * 5 + variant + 1
    year = (1, 2, 4, 5, 6)[variant]
    if scenario == 0:
        year = 0
    elif scenario in {17, 18, 19, 20, 21}:
        year = 2
    elif scenario == 22:
        year = 6
    elif scenario == 23:
        year = 7
    mobilization = "동원미지정"
    if scenario in {17, 18}:
        mobilization = "학생예비군"
    branch = ("육군", "해군", "공군", "해병대", "육군")[variant]
    specialty = demo_specialty(number, branch)
    rank = _test_rank(number, ("병장", "병장", "병장", "중사", "대위")[variant])
    person = Person(
        military_number=f"TEST-{number:04d}", name=f"가상{SCENARIOS[scenario]}{variant + 1}",
        branch=branch,
        rank=rank,
        unit="가상동대A" if variant < 3 else "가상동대B", specialty=specialty.code,
        origin_type="현역", service_year=year, discharge_date=date(today.year - year, 1, 1),
        position=specialty.position, status="active", mobilization_status=mobilization,
        registration_type="신규" if scenario == 0 else "예비군 전입", is_test_data=True,
    )
    if scenario == 22:
        person.rank = "병장"
    if scenario == 0 and variant == 3:
        person.status = "on_leave"
    elif scenario == 0 and variant == 4:
        person.status = "inactive"
    db.add(person)
    db.flush()
    if person.squad_id is not None:
        db.add(Assignment(person_id=person.military_number, squad_id=person.squad_id,
                          assigned_date=today - timedelta(days=30)))
    for training_year in range(1, year + 1):
        db.add(AnnualStatus(
            person_id=person.military_number, service_year=training_year,
            mobilization_status=mobilization,
            semester_completed=(True if scenario == 17 else None) if scenario in {17, 18} else None,
        ))
        if training_year < year:
            for component in _plan(person, training_year):
                # Debt of a different type remains visible after this year's training is complete.
                if (scenario == 22 and training_year == 4) or (scenario == 23 and training_year == 6):
                    continue
                _record(db, person, training_year, str(component["name"]), int(component["hours"]),
                        date(today.year - year + training_year, 6, 1),
                        required_hours=int(component["hours"]), actor=actor, schedules=schedules, as_of=today)
    components = _plan(person, year)
    current: list[Education] = []
    if scenario not in {0, 1, 18, 23}:
        for component in components:
            kind, required = str(component["name"]), int(component["hours"])
            status, hours, day, confirmed, round_number = "훈련 예정", 0, today + timedelta(days=7), False, 1
            if scenario in {3, 17, 22}:
                status, hours, day, confirmed = "이수", required, today - timedelta(days=14), True
            elif scenario == 4:
                status, hours, day, confirmed = "조기퇴소", min(4, required), today - timedelta(days=14), True
            elif scenario == 5:
                status, day, confirmed = "무단불참", today - timedelta(days=14), False
            elif scenario in {8, 11}:
                status, day, confirmed = "보류", today if scenario == 8 else today - timedelta(days=60), True
            elif scenario == 12:
                day = today + timedelta(days=30)
            elif scenario == 13:
                status, day, confirmed = "연기", today, True
            elif scenario == 16:
                day = today - timedelta(days=30)
            elif scenario in {19, 21}:
                day = today
            current.append(_record(db, person, year, kind, hours, day, status, round_number, confirmed,
                                   required_hours=required, actor=actor, schedules=schedules,
                                   not_before=today + timedelta(days=1) if day > today else None, as_of=today))
    if scenario in {8, 9, 10, 11, 12, 13, 14, 15}:
        state = "pending" if scenario in {9, 14} else "rejected" if scenario in {10, 15} else "approved"
        start, end = today - timedelta(days=7), today + timedelta(days=14)
        if scenario == 11:
            start, end = today - timedelta(days=90), today - timedelta(days=30)
        elif scenario == 12:
            start, end = today + timedelta(days=30), today + timedelta(days=60)
        for record in current:
            db.add(Postponement(
                person_id=person.military_number, type="delay" if scenario >= 13 else "hold",
                reason="가상 개인사유 테스트", category="policy.test", status=state,
                training_year=record.training_year, education_record_id=record.id,
                start_date=min(start, record.scheduled_date) if scenario == 12 else start, end_date=end,
                decided_by=actor.username if state != "pending" else None,
                approved_at=datetime.now() if state == "approved" else None,
            ))
    if scenario in {2, 16} and current:
        record = current[0]
        db.add(TrainingNotification(education_id=record.id,
                                   status=("pending", "sent", "failed", "pending", "sent")[variant]))
    db.flush()
    if scenario in {19, 20, 21}:
        recalculate_person(db, person.military_number, reason="test_data_reset", actor=actor.username, today=today)
        travel.create_record(
            db, actor, military_number=person.military_number, country="가상국가",
            departure_date=today - timedelta(days=400 if scenario == 21 else 20),
            actual_return_date=today - timedelta(days=1) if scenario == 20 else None,
        )
        if scenario == 21:
            state = travel_tasks.load_states(db, [person.military_number])[person.military_number]
            task = next(item for item in travel_tasks.person_tasks(state, today) if item["type"] == "hold")
            travel_tasks.confirm_task(db, str(task["key"]), str(task["signature"]), "가상 테스트",
                                      actor.username, actor.id, today)
    return person


def reset_test_data(db: Session, today: date) -> dict[str, object]:
    """Caller owns the exclusive transaction; any validation failure must roll it back."""
    tables = set(inspect(db.connection()).get_table_names())
    unknown = tables - set(Base.metadata.tables) - set(EXTRA_TABLES)
    if unknown:
        raise RuntimeError(f"Unrecognized tables; review reset scope first: {sorted(unknown)}")
    squads = list(db.scalars(select(Squad).order_by(Squad.id)))
    if len(squads) < 5:
        raise RuntimeError("At least five squads are required to keep branches/personnel categories separate.")
    for name in EXTRA_TABLES:
        if name in tables:
            db.execute(text(f'DELETE FROM "{name}"'))
    for table in reversed(Base.metadata.sorted_tables):
        if table.name not in PRESERVED_TABLES:
            db.execute(table.delete())
    db.expire_all()
    users = []
    for username, role, unit, position, active in ACCOUNTS:
        user = User(username=username, password_hash=hash_password(TEST_PASSWORD), role=role,
                    unit_code=unit, position=position, service_number=f"DEMO-{len(users) + 1}",
                    is_active=active)
        db.add(user)
        users.append(user)
    db.flush()
    schedules: dict[tuple, TrainingSchedule] = {}
    for scenario in range(len(SCENARIOS)):
        if scenario in RETIRED_PROSECUTION_SCENARIOS | RETIRED_SCENARIOS:
            continue
        for variant in range(5):
            _seed_person(db, scenario, variant, squads, users[0], today, schedules)
    seed_prosecution_examples(db, today=today, align_calendar=False)
    for index, state in enumerate(("pending", "pending", "rejected", "confirmed")):
        number = "TEST-0006" if state == "confirmed" else f"INTAKE-{index + 1:04d}"
        person_data = PersonRead.model_validate(db.get(Person, "TEST-0006")).model_dump(mode="json")
        person_data.update(military_number=number, name=f"가상전입{state}{index + 1}", squad_id=None)
        if state == "confirmed":
            person_data = PersonRead.model_validate(db.get(Person, number)).model_dump(mode="json")
        payload = TransferIntakeCreate.model_validate({"person": person_data})
        db.add(TransferIntake(
            military_number=number, person_details=payload.person.model_dump(mode="json"),
            training_records=[], status=state,
            reviewed_at=datetime.now() if state != "pending" else None,
        ))
    for unit, manager in (("310101", "demo-chief"), ("310102", "demo-other")):
        db.add(UnitSchedule(
            unit_code=unit, date=today.isoformat(), title=f"가상 {unit} 업무점검",
            manager=manager, created_by=manager, updated_by=manager,
            tasks=[{"id": 1, "label": "가상 대상자 훈련 상태 확인", "done": False}],
        ))
    align_generated_training(db)
    people = list(db.scalars(select(Person)))
    for person in people:
        recalculate_person(db, person.military_number, reason="test_data_reset", actor=users[0].username, today=today)
    badges = operational_statuses(db, people)
    counts = dict(Counter(label for labels in badges.values() for label in labels))
    prosecution_ids = {person_id for person_id, labels in badges.items() if "고발대상자" in labels}
    if (len(people) != len(STANDARD_PERSON_IDS) + len(EXAMPLE_PERSON_IDS)
            or prosecution_ids != EXAMPLE_PERSON_IDS
            or any(counts.get(label, 0) < 5 for label in ("보류", "연기", "편성 가능"))):
        raise RuntimeError(f"Seed scenario validation failed: {len(people)} people, {counts}")
    errors = db.execute(text("PRAGMA foreign_key_check")).all()
    integrity = db.scalar(text("PRAGMA integrity_check"))
    if errors or integrity != "ok":
        raise RuntimeError(f"Database validation failed: {errors}, integrity={integrity}")
    return {
        "anchor_date": today.isoformat(), "reservists": len(people),
        "accounts": len(users), "badges": counts,
        "squads_preserved": len(squads),
        "education_records": db.scalar(select(func.count()).select_from(Education)),
    }


def update_test_specialties(db: Session) -> dict[str, object]:
    """Update standard fixtures, preserving the six curated prosecution profiles."""
    people = list(db.scalars(select(Person).where(
        Person.military_number.in_(STANDARD_PERSON_IDS | LEGACY_PERSON_IDS | RETIRED_PERSON_NAMES.keys()),
    ).order_by(Person.military_number)))
    if not STANDARD_PERSON_IDS <= {person.military_number for person in people}:
        raise RuntimeError("All standard TEST fixtures must exist. No data was updated.")
    categories: Counter[str] = Counter()
    positions: set[str] = set()
    codes: set[str] = set()
    for person in people:
        number = int(person.military_number.removeprefix("TEST-"))
        specialty = demo_specialty(number, person.branch)
        before = {"position": person.position, "specialty": person.specialty, "rank": person.rank}
        person.position, person.specialty = specialty.position, specialty.code
        person.rank = _test_rank(number, person.rank)
        categories[specialty.category] += 1
        positions.add(specialty.position)
        codes.add(specialty.code)
        after = {"position": person.position, "specialty": person.specialty, "rank": person.rank}
        if before != after:
            db.add(AuditLog(
                action="test_data.specialties", table_name="person", entity_key=person.military_number,
                actor_label="test_data_update", before_data=json.dumps(before, ensure_ascii=False),
                after_data=json.dumps(after, ensure_ascii=False),
            ))
    fixture_numbers = {person.military_number for person in people}
    fixture_intakes = {f"INTAKE-{number:04d}": number + 5 for number in range(1, 4)}
    for intake in db.scalars(select(TransferIntake)):
        if intake.military_number not in fixture_numbers and intake.military_number not in fixture_intakes:
            continue
        details = dict(intake.person_details)
        person = db.get(Person, intake.military_number)
        if person is not None:
            details.update(position=person.position, specialty=person.specialty, rank=person.rank)
        else:
            number = fixture_intakes[intake.military_number]
            specialty = demo_specialty(number, details["branch"])
            details.update(position=specialty.position, specialty=specialty.code,
                           rank=_test_rank(number, details["rank"]))
        intake.person_details = details
    db.flush()
    if db.execute(text("PRAGMA foreign_key_check")).all():
        raise RuntimeError("Foreign-key verification failed; roll back the update.")
    return {"updated_reservists": len(people), "positions": len(positions), "specialties": len(codes),
            "categories": dict(categories), "test_data_prefix": "TEST-"}


def backup_database(path: Path) -> Path:
    destination = path.parent / "db_backups" / datetime.now().strftime("%Y%m%d-%H%M%S-%f-pre-test-reset") / path.name
    destination.parent.mkdir(parents=True, exist_ok=False)
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as source:
        with sqlite3.connect(destination) as backup:
            source.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError(f"Backup integrity check failed: {destination}")
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=main_db_path())
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--confirm-reset", action="store_true", help="Delete ALL accounts, personnel and linked history")
    actions.add_argument("--update-specialties-only", action="store_true",
                         help="Back up and update standard TEST formation fields; retain curated prosecution profiles/accounts/history")
    actions.add_argument("--reconcile-assignments", action="store_true",
                         help="Back up and release ineligible or mixed-position squad memberships; retain designation/history")
    args = parser.parse_args()
    path = args.db.resolve()
    if not path.is_file():
        parser.error(f"Existing initialized database required: {path}")
    backup = backup_database(path)
    print(f"Verified backup: {backup}", flush=True)
    engine = create_engine(URL.create("sqlite", database=str(path)), connect_args={"timeout": 30})
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.commit()
            connection.exec_driver_sql("BEGIN EXCLUSIVE")
            with Session(bind=connection) as db:
                if args.update_specialties_only:
                    result = update_test_specialties(db)
                elif args.reconcile_assignments:
                    result = reconcile_assignment_eligibility(db, actor_label="formation rule migration")
                else:
                    result = reset_test_data(db, _today_korea())
                db.commit()
            connection.commit()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
