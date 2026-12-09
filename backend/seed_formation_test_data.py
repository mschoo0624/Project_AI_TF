"""Regenerate formation test people in an isolated SQLite copy; never the live DB.

Test people are found by Person.is_test_data, removed together with every row that
references them (directly or through another deleted row), and recreated with
realistic names and 군번. Squads, the organization tree, accounts and non-test
people are kept.

    python seed_formation_test_data.py --db C:\\path\\to\\copy.db [--auto-fill]
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import random
import re
import sys

LIVE_DB = (Path(__file__).resolve().parent / "project_ai_tf.db").resolve()
UNIT = "삼각동대"
CONTROL_UNITS = ("평창동대", "삼각 동대")
SEED = 20261209

SURNAMES = ("김", "이", "박", "최", "정", "강", "조", "윤", "장", "임", "한", "오", "서", "신",
            "권", "황", "안", "송", "류", "전", "홍", "고", "문", "양", "손", "배", "백", "허")
GIVEN = ("민", "준", "서", "도", "현", "우", "지", "훈", "성", "재", "영", "진", "호", "석",
         "태", "윤", "승", "원", "혁", "범", "규", "동", "건", "찬", "희", "주", "경", "선")
SOLDIER_NUMBER = re.compile(r"\d{2}-\d{8}")
CADRE_NUMBER = re.compile(r"\d{2}-\d{6}")


@dataclass(frozen=True)
class Spec:
    """One block of generated people sharing formation attributes."""
    label: str
    count: int
    position: str
    years: tuple[int, ...]
    branch: str = "육군"
    rank: str = "병장"
    unit: str = UNIT
    status: str = "active"
    mobilization: str = "동원미지정"
    exclusion: str | None = None
    branches: tuple[str, ...] = ()


SPECS = (
    # Full and multi-squad groups (11+ people in one formation group).
    Spec("소총수 5~6 (만원)", 11, "소총수", (5, 6)),
    Spec("소총수 1~4 (2개 분대)", 22, "소총수", (1, 2, 3, 4)),
    Spec("보병 5~6 (만원)", 11, "보병", (5, 6)),
    Spec("보병 1~4 (만원+잔여)", 13, "보병", (1, 2, 3, 4)),
    Spec("기갑 1~4 (만원)", 11, "기갑", (1, 2, 3, 4)),
    Spec("야포 5~6 (만원)", 11, "야포", (5, 6)),
    # Partial groups.
    Spec("방공 1~4 (일부)", 6, "방공", (1, 2, 3, 4)),
    Spec("정보 1~4 (일부)", 4, "정보", (1, 2, 3, 4)),
    Spec("해군·해병대 보병 1~4 (공유)", 6, "보병", (1, 2, 3, 4), branches=("해군", "해병대")),
    Spec("공군 기갑 1~4 (별도 군)", 2, "기갑", (2, 3), branch="공군"),
    Spec("부사관 소총수 5~6", 2, "소총수", (5, 6), rank="중사"),
    Spec("장교 정보 5~6", 1, "정보", (5,), rank="대위"),
    # Deliberate exclusions; each would otherwise join the 소총수 1~4 group.
    Spec("제외: 보류", 2, "소총수", (2, 3), exclusion="보류"),
    Spec("제외: 연기", 2, "소총수", (2, 3), exclusion="연기"),
    Spec("제외: 비활성", 2, "소총수", (2, 3), status="inactive", exclusion="비활성"),
    Spec("제외: 0년차", 2, "소총수", (0,), exclusion="0년차"),
    Spec("제외: 학생예비군", 2, "소총수", (2, 3), mobilization="학생예비군", exclusion="학생예비군"),
    Spec("제외: 7년차 이상", 3, "소총수", (7, 8), exclusion="7년차 이상"),
    Spec("제외: 동원 상태 충돌", 2, "소총수", (2, 3), mobilization="동원지정", exclusion="동원 상태 확인 필요"),
    # Control: enough to fill a squad if the unit name were ignored.
    Spec("대조군: 평창동대", 11, "소총수", (1, 2, 3, 4), unit=CONTROL_UNITS[0], exclusion="소속 불일치"),
    Spec("대조군: '삼각 동대'", 2, "소총수", (2, 3), unit=CONTROL_UNITS[1], exclusion="소속 불일치"),
)


def guard_isolated_path(raw: Path) -> Path:
    path = raw.resolve()
    if path == LIVE_DB or (LIVE_DB.exists() and path.exists() and path.samefile(LIVE_DB)):
        raise SystemExit(f"Refusing to seed the live database: {path}")
    if not path.is_file():
        raise SystemExit(f"Isolated DB copy not found: {path}")
    return path


def _names(rng: random.Random, taken: set[str], count: int) -> list[str]:
    names: list[str] = []
    while len(names) < count:
        name = rng.choice(SURNAMES) + rng.choice(GIVEN) + rng.choice(GIVEN)
        if name[1] != name[2] and name not in taken:
            taken.add(name)
            names.append(name)
    return names


def military_number(rng: random.Random, taken: set[str], category: str, enlisted: int) -> str:
    digits = 8 if category == "병사" else 6
    while True:
        value = f"{enlisted % 100:02d}-{rng.randrange(10 ** (digits - 1), 10 ** digits)}"
        if value not in taken:
            taken.add(value)
            return value


def _specialty(position: str, index: int) -> str:
    from user.app.services.specialties import TEST_POSITION_SPECIALTIES

    primary, alternate = TEST_POSITION_SPECIALTIES[position]
    # A few alternate-specialty people make the 적소/유사 ranking visible.
    if alternate and index % 5 == 4:
        return alternate[index % len(alternate)]
    return primary[index % len(primary)]


def delete_test_people(db) -> dict[str, int]:
    """Delete flagged people and all rows that reference deleted rows, in FK order."""
    from sqlalchemy import delete, select, tuple_
    from user.app.database import Base
    from user.app.models.audit_log import AuditLog
    from user.app.models.person import Person
    from user.app.models.transfer_intake import TransferIntake

    ids = set(db.scalars(select(Person.military_number).where(Person.is_test_data.is_(True))))
    tables = Base.metadata.tables

    def key_of(table):
        columns = list(table.primary_key.columns)
        return columns[0] if len(columns) == 1 else tuple_(*columns)

    def as_key(table, row):
        return row[0] if len(table.primary_key.columns) == 1 else tuple(row)

    doomed: dict[str, set[object]] = {"person": set(ids)}
    changed = True
    while changed:
        changed = False
        for table in tables.values():
            for fk in table.foreign_keys:
                target = fk.column.table
                if not doomed.get(target.name):
                    continue
                values = set(db.scalars(select(fk.column).where(key_of(target).in_(doomed[target.name]))))
                rows = {as_key(table, row) for row in db.execute(
                    select(*table.primary_key.columns).where(fk.parent.in_(values)))}
                new = rows - doomed.setdefault(table.name, set())
                if new:
                    doomed[table.name] |= new
                    changed = True
    deleted: dict[str, int] = {}
    for table in reversed(Base.metadata.sorted_tables):
        keys = doomed.get(table.name)
        if keys:
            db.execute(delete(table).where(key_of(table).in_(keys)))
            deleted[table.name] = len(keys)
    # No FK links these to person, so stale fixture references are removed explicitly.
    quoted = {f'"{value}"' for value in ids}
    stale_audit = [
        row.id for row in db.scalars(select(AuditLog))
        if row.entity_key in ids or any(
            token in text for text in (row.before_data, row.after_data, row.detail) if text
            for token in quoted
        )
    ]
    if stale_audit:
        db.execute(delete(AuditLog).where(AuditLog.id.in_(stale_audit)))
        deleted["audit_log"] = len(stale_audit)
    intakes = [row.id for row in db.scalars(select(TransferIntake))
               if row.military_number in ids or re.fullmatch(r"INTAKE-\d{4}", row.military_number)]
    if intakes:
        db.execute(delete(TransferIntake).where(TransferIntake.id.in_(intakes)))
        deleted["transfer_intake"] = len(intakes)
    db.flush()
    db.expire_all()
    return deleted


def _seed_person(db, spec: Spec, *, number: str, name: str, year: int, branch: str,
                 specialty: str, actor: str, today: date):
    from user.app.models.annual_status import AnnualStatus
    from user.app.models.education import Education
    from user.app.models.person import Person
    from user.app.models.postpoment import Postponement
    from user.app.services.training import training_plan
    from user.app.services.training_recalculation import service_year_for_date

    discharge = date(today.year - year, 1, 1)
    if service_year_for_date(discharge, today) != year:
        raise RuntimeError(f"Discharge date does not produce service year {year}")
    person = Person(
        military_number=number, name=name, branch=branch, rank=spec.rank, unit=spec.unit,
        specialty=specialty, origin_type="현역", service_year=year, discharge_date=discharge,
        position=spec.position, status=spec.status, mobilization_status=spec.mobilization,
        registration_type="신규" if year == 0 else "예비군 전입", is_test_data=True,
    )
    db.add(person)
    db.flush()
    current_mobilization = "동원미지정" if spec.exclusion == "동원 상태 확인 필요" else spec.mobilization
    for service_year in range(1, year + 1):
        mobilization = current_mobilization if service_year == year else spec.mobilization
        db.add(AnnualStatus(person_id=number, service_year=service_year, mobilization_status=mobilization))
        if service_year == year:
            continue
        for component in training_plan(service_year, mobilization, branch, spec.rank, spec.position):
            day = date(discharge.year + service_year, 6, 1)
            db.add(Education(
                person_id=number, education_year=service_year, training_year=day.year,
                scheduled_date=day, training_type=str(component["name"]), training_round=1,
                attendance_status="이수", training_hours=int(component["hours"]),
                confirmed_by=actor, confirmed_at=datetime.combine(day, datetime.min.time()),
                notes="가상 테스트 자료",
            ))
    if spec.exclusion in {"보류", "연기"}:
        for component in training_plan(year, current_mobilization, branch, spec.rank, spec.position)[:1]:
            record = Education(
                person_id=number, education_year=year, training_year=today.year,
                scheduled_date=today, training_type=str(component["name"]), training_round=1,
                attendance_status=spec.exclusion, training_hours=0, confirmed_by=actor,
                confirmed_at=datetime.combine(today, datetime.min.time()), notes="가상 테스트 자료",
            )
            db.add(record)
            db.flush()
            db.add(Postponement(
                person_id=number, type="hold" if spec.exclusion == "보류" else "delay",
                reason="가상 개인사유 테스트", category="policy.test", status="approved",
                training_year=today.year, education_record_id=record.id,
                start_date=today - timedelta(days=7), end_date=today + timedelta(days=30),
                decided_by=actor, approved_at=datetime.now(),
            ))
    return person


def seed_people(db, today: date) -> list[dict[str, object]]:
    """Caller owns the transaction. Returns one row per generated person."""
    from sqlalchemy import select
    from user.app.models.person import Person
    from user.app.models.transfer_intake import TransferIntake
    from user.app.services.assignment import personnel_category
    from user.app.services.training_recalculation import recalculate_person

    rng = random.Random(SEED)
    taken_numbers = set(db.scalars(select(Person.military_number)))
    taken_numbers |= set(db.scalars(select(TransferIntake.military_number)))
    taken_names = set(db.scalars(select(Person.name)))
    rows: list[dict[str, object]] = []
    for spec in SPECS:
        names = _names(rng, taken_names, spec.count)
        for index in range(spec.count):
            year = spec.years[index % len(spec.years)]
            branch = spec.branches[index % len(spec.branches)] if spec.branches else spec.branch
            category = personnel_category(spec.rank)
            # 군번 year prefix approximates enlistment: about two years before discharge.
            number = military_number(rng, taken_numbers, category, today.year - year - 2)
            _seed_person(db, spec, number=number, name=names[index], year=year, branch=branch,
                         specialty=_specialty(spec.position, index), actor="seed", today=today)
            rows.append({"group": spec.label, "military_number": number, "name": names[index],
                         "unit": spec.unit, "branch": branch, "category": category,
                         "position": spec.position, "service_year": year,
                         "expected": spec.exclusion or "편성 대상"})
    db.flush()
    for row in rows:
        recalculate_person(db, str(row["military_number"]), reason="formation_test_seed",
                           actor="seed", today=today)
    return rows


def validate(db, rows: list[dict[str, object]], today: date) -> dict[str, object]:
    from sqlalchemy import select, text
    from user.app.models.organization import OrganizationNode
    from user.app.models.person import Person
    from user.app.services.organization import _candidate_pool, _root_node, _nodes
    from user.app.services.person_status import assignment_blockers

    people = list(db.scalars(select(Person).where(Person.is_test_data.is_(True))))
    names = [person.name for person in people]
    if len(set(names)) != len(names) or not all(re.fullmatch(r"[가-힣]{3}", name) for name in names):
        raise RuntimeError("Names must be unique 3-syllable Korean names.")
    for person, row in zip(sorted(people, key=lambda p: p.military_number),
                           sorted(rows, key=lambda r: str(r["military_number"]))):
        pattern = SOLDIER_NUMBER if row["category"] == "병사" else CADRE_NUMBER
        if not pattern.fullmatch(person.military_number):
            raise RuntimeError(f"Bad 군번 format: {person.military_number}")
    root_id = db.scalar(select(OrganizationNode.id).where(OrganizationNode.kind == "root")
                        .order_by(OrganizationNode.id))
    root = _root_node(_nodes(db), root_id)
    _, reasons, _ = _candidate_pool(root.name, people, assignment_blockers(db, people, today=today))
    mismatches = [
        (row["military_number"], row["expected"], reasons.get(str(row["military_number"]), "편성 대상"))
        for row in rows if reasons.get(str(row["military_number"]), "편성 대상") != row["expected"]
    ]
    if mismatches:
        raise RuntimeError(f"Shared eligibility disagrees with the seed design: {mismatches}")
    if db.execute(text("PRAGMA foreign_key_check")).all():
        raise RuntimeError("Foreign-key verification failed.")
    return {"root": root.name, "people": len(people)}


def regenerate(db, today: date) -> dict[str, object]:
    deleted = delete_test_people(db)
    rows = seed_people(db, today)
    checks = validate(db, rows, today)
    return {"deleted": deleted, "rows": rows, **checks}


def distribution_table(rows: list[dict[str, object]]) -> str:
    from user.app.services.formation_year import formation_year_band

    counts = Counter(
        (row["unit"], row["branch"], row["category"], row["position"],
         formation_year_band(int(row["service_year"]), None) or f"{row['service_year']}년차",
         row["expected"])
        for row in rows
    )
    header = ("소속", "군별", "구분", "직책", "연차 구간", "예상 판정", "인원")
    lines = [" | ".join(header), " | ".join("---" for _ in header)]
    for key, count in sorted(counts.items(), key=lambda item: (item[0][5] != "편성 대상", item[0])):
        lines.append(" | ".join([*map(str, key), str(count)]))
    lines.append(f"합계 | | | | | | {sum(counts.values())}")
    return "\n".join(lines)


def run_auto_fill(db) -> dict[str, object]:
    """Preview and confirm 자동편성 for the root through the shared service."""
    from sqlalchemy import select
    from user.app.models.organization import OrganizationNode
    from user.app.models.person import Person
    from user.app.models.user import User
    from user.app.services.organization import (
        confirm_formation_preview, formation_overview, hierarchy, root_node_id,
    )

    root_id = root_node_id(db)
    actor = db.scalar(select(User).where(User.role == "approver", User.is_active.is_(True))
                      .order_by(User.id))
    if root_id is None or actor is None:
        raise RuntimeError("A root unit and an active approver account are required.")
    preview = formation_overview(db, root_id)
    result = confirm_formation_preview(db, root_id, preview["preview_id"], actor.id, f"{actor.username} (seed)")
    nodes = {node.id: node for node in db.scalars(select(OrganizationNode))}
    squads = []
    for row in hierarchy(db):
        if row["kind"] != "squad":
            continue
        members = list(db.scalars(select(Person).where(Person.squad_id == row["squad_id"])))
        groups = {(m.branch, m.position, m.service_year) for m in members}
        parent = nodes.get(row["parent_id"])
        squads.append({"node_id": row["id"], "path": f"{parent.name if parent else '?'} {row['name']}",
                       "count": row["person_count"], "capacity": row["planned_strength"],
                       "remaining": row["shortfall"],
                       "group": sorted({f"{m.branch}/{m.position}" for m in members}),
                       "years": sorted({m.service_year for m in members}), "_n": len(groups)})
    return {"preview_counts": preview["counts"], "result": result, "squads": squads}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, required=True, help="Isolated copy to modify (never the live DB)")
    parser.add_argument("--auto-fill", action="store_true", help="Run 자동편성 for the root unit after seeding")
    args = parser.parse_args()
    path = guard_isolated_path(args.db)
    # The app engine is created at import time, so point it at the copy first.
    os.environ["DB_PATH"] = str(path)
    os.environ["DATABASE_URL"] = f"sqlite:///{path}"
    sys.path.insert(0, str(Path(__file__).resolve().parent))

    from sqlalchemy.orm import Session
    from reset_test_data import backup_database
    from user.app.database import engine, init_db, main_db_path
    from user.app.services.training_recalculation import _today_korea

    if main_db_path().resolve() != path:
        raise SystemExit(f"Engine is not bound to the isolated copy: {main_db_path()}")
    print(f"Backup of copy: {backup_database(path)}", flush=True)
    init_db()
    today = _today_korea()
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        connection.commit()
        connection.exec_driver_sql("BEGIN EXCLUSIVE")
        with Session(bind=connection) as db:
            result = regenerate(db, today)
            db.commit()
        connection.commit()
    print(f"DB: {path}\nDeleted: {json.dumps(result['deleted'], ensure_ascii=False)}")
    print(distribution_table(result["rows"]))
    if args.auto_fill:
        with Session(engine) as db:
            report = run_auto_fill(db)
        print(json.dumps(report, ensure_ascii=False, indent=1, default=str))
    engine.dispose()


if __name__ == "__main__":
    main()
