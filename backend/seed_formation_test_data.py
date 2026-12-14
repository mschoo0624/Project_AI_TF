"""Regenerate the synthetic formation test data (people and squad layout).

Synthetic people are found by Person.is_test_data, the TEST-/가상 markers, removed
together with every row that references them, and recreated with realistic names and
군번. The 온빛누리동대 tree is restructured to 1중대 (3 direct 분대 + 3 소대 × 3 분대 =
12 squads × 11 seats) and each squad gets a category: one 5~6년차, one 7~8년차 and
the other ten split 동원지정/동원미지정 (random, seed 42). Real people are never
deleted; the restructure fails closed if a non-synthetic person sits in any squad.

    python seed_formation_test_data.py --db C:\\path\\to\\copy.db [--auto-fill]
    python seed_formation_test_data.py --db ...\\project_ai_tf.db --allow-live BACKUP

The live database is refused unless --allow-live points at a verified backup taken
outside the repository (backend stopped first).
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import random
import re

from db_safety import LIVE_DB, bind_app_engine, count_diff, resolve_target, table_counts

UNIT = "온빛누리동대"
COMPANY = "1중대"
CONTROL_UNITS = ("평창동대", "온빛누리 동대")
SEED = 42
SQUAD_COUNT = 12
SQUAD_CAPACITY = 11
# Seats per category with the D11 layout: 지정 5개 / 미지정 5개 / 5~6년차 1개 / 7~8년차 1개.
CATEGORY_SEATS = {"동원지정": 55, "동원미지정": 55, "5~6년차": 11, "7~8년차": 11}

SURNAMES = ("김", "이", "박", "최", "정", "강", "조", "윤", "장", "임", "한", "오", "서", "신",
            "권", "황", "안", "송", "류", "전", "홍", "고", "문", "양", "손", "배", "백", "허")
GIVEN = ("민", "준", "서", "도", "현", "우", "지", "훈", "성", "재", "영", "진", "호", "석",
         "태", "윤", "승", "원", "혁", "범", "규", "동", "건", "찬", "희", "주", "경", "선")
SOLDIER_NUMBER = re.compile(r"\d{2}-\d{8}")
CADRE_NUMBER = re.compile(r"\d{2}-\d{6}")
LICENSES = ("대형", "중형", "소형")


@dataclass(frozen=True)
class Spec:
    """One block of generated people sharing formation attributes."""
    label: str
    count: int
    position: str
    years: tuple[int, ...]
    branch: str = "육군"
    branches: tuple[str, ...] = ()
    rank: str = "병장"
    ranks: tuple[str, ...] = ()
    unit: str = UNIT
    status: str = "active"
    mobilization: str = "동원미지정"
    current_mobilization: str | None = None  # current-year annual override (동원 conflict)
    licenses: tuple[str, ...] = ()           # 운전병 면허 등급, cycled
    exclusion: str | None = None             # expected shared-eligibility reason
    prosecution: str | None = None           # "Ⅰ형" or "Ⅱ형": 고발 검토 대상 (warning only)


SPECS = (
    # 동원지정 pool (병·육군, 1~4년차): 5개 분대 55석 + 예비 25명 = 80명.
    Spec("지정 보병 병장", 16, "보병", (4, 3, 2, 1), mobilization="동원지정",
         ranks=("병장", "병장", "병장", "상병")),
    Spec("지정 운전병", 12, "운전병", (1, 2, 3, 4), mobilization="동원지정", licenses=LICENSES),
    Spec("지정 소총수", 30, "소총수", (1, 2, 3, 4), mobilization="동원지정"),
    Spec("지정 기갑", 8, "기갑", (1, 2, 3, 4), mobilization="동원지정"),
    Spec("지정 야포", 8, "야포", (2, 3, 4, 1), mobilization="동원지정"),
    Spec("지정 방공", 6, "방공", (1, 2, 3, 4), mobilization="동원지정"),
    # 동원미지정 pool (병·육군, 1~4년차): 80명.
    Spec("미지정 보병 병장", 16, "보병", (4, 3, 2, 1), ranks=("병장", "병장", "병장", "상병")),
    Spec("미지정 운전병", 12, "운전병", (1, 2, 3, 4), licenses=LICENSES),
    Spec("미지정 소총수", 30, "소총수", (1, 2, 3, 4)),
    Spec("미지정 기갑", 8, "기갑", (1, 2, 3, 4)),
    Spec("미지정 야포", 8, "야포", (2, 3, 4, 1)),
    Spec("미지정 방공", 6, "방공", (1, 2, 3, 4)),
    # 5~6년차 pool: 1개 분대 11석 + 예비 25명 = 36명.
    Spec("5~6 보병 병장", 8, "보병", (5, 6)),
    Spec("5~6 운전병", 6, "운전병", (5, 6), licenses=LICENSES),
    Spec("5~6 소총수", 12, "소총수", (5, 6)),
    Spec("5~6 야포", 6, "야포", (6, 5)),
    Spec("5~6 정보", 4, "정보", (5, 6)),
    # 7~8년차 pool (이제 편성 대상): 36명.
    Spec("7~8 보병 병장", 8, "보병", (7, 8)),
    Spec("7~8 운전병", 6, "운전병", (7, 8), licenses=LICENSES),
    Spec("7~8 소총수", 12, "소총수", (7, 8)),
    Spec("7~8 기갑", 6, "기갑", (8, 7)),
    Spec("7~8 정보", 4, "정보", (7, 8)),
    # 부사관·장교 (동원 연차는 1~6년차).
    Spec("부사관 지정", 2, "보병", (2, 5), rank="중사", mobilization="동원지정"),
    Spec("부사관 미지정", 2, "보병", (3, 6), rank="중사"),
    Spec("부사관 7~8", 2, "정보", (7, 8), rank="중사"),
    Spec("장교 지정", 1, "보병", (4,), rank="대위", mobilization="동원지정"),
    Spec("장교 미지정", 1, "정보", (5,), rank="대위"),
    Spec("장교 7~8", 2, "보병", (7, 8), rank="대위"),
    # 공유 군별 그룹(해군·해병대)과 별도 군(공군).
    Spec("해군·해병대 지정", 3, "소총수", (1, 2, 3), branches=("해군", "해병대"),
         mobilization="동원지정"),
    Spec("해군·해병대 미지정", 3, "소총수", (2, 3, 4), branches=("해병대", "해군")),
    Spec("공군 지정", 2, "소총수", (2, 3), branch="공군", mobilization="동원지정"),
    Spec("공군 미지정", 2, "소총수", (1, 2), branch="공군"),
    # 의도적 제외 (최소 인원에 포함되지 않음).
    Spec("제외: 보류", 3, "소총수", (2, 3, 4), exclusion="보류"),
    Spec("제외: 연기", 3, "소총수", (2, 3, 4), exclusion="연기"),
    Spec("제외: 비활성", 2, "소총수", (2, 3), status="inactive", exclusion="비활성"),
    Spec("제외: 0년차", 2, "소총수", (0,), exclusion="0년차"),
    Spec("제외: 학생예비군", 2, "소총수", (2, 3), mobilization="학생예비군", exclusion="학생예비군"),
    Spec("제외: 9년차 이상", 3, "소총수", (9, 10, 12), exclusion="9년차 이상"),
    Spec("제외: 동원 상태 충돌", 3, "소총수", (2, 3, 4), mobilization="동원지정",
         current_mobilization="동원미지정", exclusion="동원 상태 확인 필요"),
    Spec("제외: 동원 구분 미등록", 2, "소총수", (1, 2), mobilization="", exclusion="동원 구분 미등록"),
    # 고발 검토 대상 (편성 가능, 경고만): 확정된 무단불참.
    Spec("고발 지정 Ⅰ형", 4, "소총수", (1, 2, 3, 4), mobilization="동원지정", prosecution="Ⅰ형"),
    Spec("고발 미지정 Ⅱ형", 4, "소총수", (1, 2, 3, 4), prosecution="Ⅱ형"),
    # 대조군: 다른 소속 (소속 불일치로 제외되어야 함).
    Spec("대조군: 평창동대", 6, "소총수", (1, 2, 3, 4), unit=CONTROL_UNITS[0], exclusion="소속 불일치"),
    Spec("대조군: '온빛누리 동대'", 2, "소총수", (2, 3), unit=CONTROL_UNITS[1], exclusion="소속 불일치"),
    # 예비 운전병 (좌석 수를 넘는 교체 후보): 연차 × 대형/중형/소형 조합을 고르게 채운다.
    # Appended last so the names and 군번 generated for the blocks above stay unchanged.
    Spec("예비 운전병 지정", 36, "운전병", (1, 2, 3, 4), mobilization="동원지정", licenses=LICENSES),
    Spec("예비 운전병 미지정", 36, "운전병", (1, 2, 3, 4), licenses=LICENSES),
    Spec("예비 운전병 5~6", 6, "운전병", (5, 6), licenses=LICENSES),
    Spec("예비 운전병 7~8", 6, "운전병", (7, 8), licenses=LICENSES),
    Spec("예비 운전병 부사관 지정", 3, "운전병", (1, 3, 5), rank="중사", mobilization="동원지정",
         licenses=LICENSES),
    Spec("예비 운전병 부사관 미지정", 3, "운전병", (2, 4, 6), rank="중사", licenses=LICENSES),
    Spec("예비 운전병 부사관 7~8", 3, "운전병", (7, 8, 7), rank="중사", licenses=LICENSES),
    Spec("예비 운전병 장교 지정", 3, "운전병", (2, 4, 6), rank="대위", mobilization="동원지정",
         licenses=LICENSES),
    Spec("예비 운전병 장교 미지정", 3, "운전병", (1, 3, 5), rank="대위", licenses=LICENSES),
    Spec("예비 운전병 장교 7~8", 3, "운전병", (8, 7, 8), rank="대위", licenses=LICENSES),
)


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
    from user.app.services.specialties import POSITION_SPECIALTIES, TEST_POSITION_SPECIALTIES

    if position in TEST_POSITION_SPECIALTIES:
        primary, alternate = TEST_POSITION_SPECIALTIES[position]
    else:
        primary, alternate = POSITION_SPECIALTIES[position]
    # A few alternate-specialty people make the 적소/유사 ranking visible.
    if alternate and index % 5 == 4:
        return alternate[index % len(alternate)]
    return primary[index % len(primary)]


def _is_synthetic(person) -> bool:
    return bool(person.is_test_data) or (person.name or "").startswith("가상") \
        or (person.military_number or "").startswith("TEST-")


def synthetic_people(db) -> tuple[set[str], list]:
    """Split everyone into (synthetic numbers, remaining real people)."""
    from sqlalchemy import select
    from user.app.models.person import Person

    people = list(db.scalars(select(Person)))
    synthetic = {person.military_number for person in people if _is_synthetic(person)}
    real = [person for person in people if person.military_number not in synthetic]
    return synthetic, real


def delete_test_people(db) -> dict[str, int]:
    """Delete synthetic people and all rows that reference deleted rows, in FK order."""
    from sqlalchemy import delete, select, tuple_
    from user.app.database import Base
    from user.app.models.audit_log import AuditLog
    from user.app.models.transfer_intake import TransferIntake

    ids, _ = synthetic_people(db)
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


def restructure_tree(db, actor: str = "seed") -> dict[str, object]:
    """Rebuild 온빛누리동대 as 1중대 (3 직속 분대 + 3 소대 × 3 분대) and set squad categories.

    Existing squads are reused (never deleted); the step fails closed when a
    non-synthetic person is assigned to any squad or extra squads exist.
    """
    from sqlalchemy import select
    from user.app.models.audit_log import AuditLog
    from user.app.models.organization import OrganizationNode
    from user.app.models.person import Person
    from user.app.models.squad import Squad
    from user.app.services.assignment import _natural_name_key

    assigned = [person for person in db.scalars(select(Person).where(Person.squad_id.is_not(None)))
                if not _is_synthetic(person)]
    if assigned:
        names = ", ".join(f"{person.name}({person.military_number})" for person in assigned)
        raise SystemExit(f"Refusing to restructure: non-synthetic people are assigned to squads: {names}")

    nodes = list(db.scalars(select(OrganizationNode)))
    roots = sorted((node for node in nodes if node.kind == "root"), key=lambda node: node.id)
    if not roots:
        raise SystemExit("No root 동대 node found.")
    root = roots[0]
    root.name = UNIT

    companies = sorted((node for node in nodes if node.kind == "company"), key=lambda node: node.id)
    if len(companies) > 1:
        raise SystemExit(f"Expected at most one 중대 node, found {len(companies)}.")
    company = companies[0] if companies else OrganizationNode(kind="company", parent_id=root.id)
    company.name, company.parent_id = COMPANY, root.id
    db.add(company)
    db.flush()

    platoons = sorted((node for node in nodes if node.kind == "platoon"),
                      key=lambda node: (_natural_name_key(node.name), node.id))
    if len(platoons) > 3:
        raise SystemExit(f"Expected at most 3 소대 nodes, found {len(platoons)}.")
    while len(platoons) < 3:
        platoon = OrganizationNode(kind="platoon", parent_id=company.id, name="소대")
        db.add(platoon)
        platoons.append(platoon)
    for index, platoon in enumerate(platoons, start=1):
        platoon.name, platoon.parent_id = f"{index}소대", company.id
    db.flush()

    squad_nodes = sorted((node for node in nodes if node.kind == "squad"),
                         key=lambda node: (node.parent_id or 0, _natural_name_key(node.name), node.id))
    if len(squad_nodes) > SQUAD_COUNT:
        raise SystemExit(f"Expected at most {SQUAD_COUNT} squads, found {len(squad_nodes)};"
                         " remove the extra squads first.")
    while len(squad_nodes) < SQUAD_COUNT:
        squad = Squad(name="분대")
        db.add(squad)
        db.flush()
        node = OrganizationNode(kind="squad", name=squad.name, squad_id=squad.id)
        db.add(node)
        squad_nodes.append(node)

    categories = ["5~6년차", "7~8년차"]
    mobilization = ["동원지정"] * 5 + ["동원미지정"] * 5
    random.Random(SEED).shuffle(mobilization)
    categories += mobilization

    parents = [company, *platoons]
    layout: list[dict[str, object]] = []
    for index, node in enumerate(squad_nodes):
        parent = parents[index // 3]
        number = index % 3 + 1
        squad = db.get(Squad, node.squad_id)
        node.parent_id, node.name = parent.id, f"{number}분대"
        node.planned_strength = node.planned_strength or SQUAD_CAPACITY
        squad.name = f"{parent.name} {number}분대"
        squad.category = categories[index]
        layout.append({"node_id": node.id, "squad_id": squad.id, "name": squad.name,
                       "category": squad.category, "capacity": node.planned_strength})
    db.flush()
    seats = Counter()
    for row in layout:
        seats[str(row["category"])] += int(row["capacity"])
    if dict(seats) != CATEGORY_SEATS:
        raise SystemExit(f"Unexpected category seats {dict(seats)}; expected {CATEGORY_SEATS}.")
    db.add(AuditLog(
        action="organization.restructure", table_name="organization_node",
        entity_key=str(root.id), actor_label=actor,
        after_data=json.dumps(layout, ensure_ascii=False),
        created_at=datetime.now(),
    ))
    db.flush()
    return {"root": root.name, "squads": layout}


def _add_prosecution_records(db, person, year: int, kind: str, actor: str, today: date):
    """Mirror reset_test_data scenarios 6/7: confirmed 무단불참 that triggers 고발 검토."""
    from user.app.models.education import Education
    from user.app.services.training import training_plan

    day = today - timedelta(days=14)
    for component in training_plan(year, person.mobilization_status, person.branch,
                                   person.rank, person.position):
        rounds = (1, 2, 3) if kind == "Ⅱ형" else (1,)
        for round_number in rounds:
            record_day = day - timedelta(days=(rounds[-1] - round_number) * 14)
            db.add(Education(
                person_id=person.military_number, education_year=year, training_year=today.year,
                scheduled_date=record_day, training_type=str(component["name"]),
                training_round=round_number, attendance_status="무단불참", training_hours=0,
                confirmed_by=actor, confirmed_at=datetime.combine(record_day, datetime.min.time()),
                notes="가상 테스트 자료",
            ))
    db.flush()


def _seed_person(db, spec: Spec, *, number: str, name: str, year: int, branch: str, rank: str,
                 specialty: str, license_class: str | None, actor: str, today: date):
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
        military_number=number, name=name, branch=branch, rank=rank, unit=spec.unit,
        specialty=specialty, origin_type="현역", service_year=year, discharge_date=discharge,
        position=spec.position, status=spec.status, mobilization_status=spec.mobilization,
        driver_license_class=license_class,
        registration_type="신규" if year == 0 else "예비군 전입", is_test_data=True,
    )
    db.add(person)
    db.flush()
    current = spec.current_mobilization or spec.mobilization
    for service_year in range(1, year + 1):
        mobilization = current if service_year == year else spec.mobilization
        if not mobilization.strip():
            continue  # 동원 구분 미등록: no annual designation rows either.
        db.add(AnnualStatus(person_id=number, service_year=service_year,
                            mobilization_status=mobilization))
        if service_year == year or service_year > 8:
            continue
        for component in training_plan(service_year, mobilization, branch, rank, spec.position):
            day = date(discharge.year + service_year, 6, 1)
            db.add(Education(
                person_id=number, education_year=service_year, training_year=day.year,
                scheduled_date=day, training_type=str(component["name"]), training_round=1,
                attendance_status="이수", training_hours=int(component["hours"]),
                confirmed_by=actor, confirmed_at=datetime.combine(day, datetime.min.time()),
                notes="가상 테스트 자료",
            ))
    if spec.prosecution:
        _add_prosecution_records(db, person, year, spec.prosecution, actor, today)
    if spec.exclusion in {"보류", "연기"}:
        for component in training_plan(year, current, branch, rank, spec.position)[:1]:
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
    from user.app.services.formation_rules import squad_category_for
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
            rank = spec.ranks[index % len(spec.ranks)] if spec.ranks else spec.rank
            license_class = (spec.licenses[index % len(spec.licenses)]
                             if spec.licenses and spec.position == "운전병" else None)
            category = personnel_category(rank)
            # 군번 year prefix approximates enlistment: about two years before discharge.
            number = military_number(rng, taken_numbers, category, today.year - year - 2)
            _seed_person(db, spec, number=number, name=names[index], year=year, branch=branch,
                         rank=rank, specialty=_specialty(spec.position, index),
                         license_class=license_class, actor="seed", today=today)
            squad_category = squad_category_for(
                rank, year, spec.mobilization, spec.current_mobilization or spec.mobilization,
            ).category
            rows.append({"group": spec.label, "military_number": number, "name": names[index],
                         "unit": spec.unit, "branch": branch, "category": category, "rank": rank,
                         "position": spec.position, "service_year": year,
                         "license": license_class, "squad_category": squad_category,
                         "prosecution": spec.prosecution,
                         "expected": spec.exclusion or "편성 대상"})
    db.flush()
    for row in rows:
        recalculate_person(db, str(row["military_number"]), reason="formation_test_seed",
                           actor="seed", today=today)
    return rows


def validate(db, rows: list[dict[str, object]], today: date) -> dict[str, object]:
    from sqlalchemy import select, text
    from user.app.models.person import Person
    from user.app.services.organization import formation_overview, root_node_id
    from user.app.services.training_summary import prosecution_reasons

    people = list(db.scalars(select(Person).where(Person.is_test_data.is_(True))))
    names = [person.name for person in people]
    if len(set(names)) != len(names) or not all(re.fullmatch(r"[가-힣]{3}", name) for name in names):
        raise RuntimeError("Names must be unique 3-syllable Korean names.")
    by_number = {str(row["military_number"]): row for row in rows}
    for person in people:
        row = by_number[person.military_number]
        pattern = SOLDIER_NUMBER if row["category"] == "병사" else CADRE_NUMBER
        if not pattern.fullmatch(person.military_number):
            raise RuntimeError(f"Bad 군번 format: {person.military_number}")
    root_id = root_node_id(db)
    overview = formation_overview(db, root_id)
    actual = {str(row["military_number"]): row.get("exclusion_reason") or "편성 대상"
              for row in overview["people"] if str(row["military_number"]) in by_number}
    mismatches = [(number, row["expected"], actual.get(number))
                  for number, row in by_number.items() if actual.get(number) != row["expected"]]
    if mismatches:
        raise RuntimeError(f"Shared eligibility disagrees with the seed design: {mismatches}")
    flagged = set(prosecution_reasons(db, people))
    expected_flagged = {number for number, row in by_number.items() if row["prosecution"]}
    if flagged != expected_flagged:
        raise RuntimeError(f"고발 검토 대상 mismatch: expected {sorted(expected_flagged)},"
                           f" got {sorted(flagged)}")
    if db.execute(text("PRAGMA foreign_key_check")).all():
        raise RuntimeError("Foreign-key verification failed.")
    return {"root": overview["root_name"], "people": len(people),
            "counts": overview["counts"], "excluded_by_reason": overview["excluded_by_reason"]}


def regenerate(db, today: date) -> dict[str, object]:
    deleted = delete_test_people(db)
    tree = restructure_tree(db)
    rows = seed_people(db, today)
    checks = validate(db, rows, today)
    return {"deleted": deleted, "tree": tree, "rows": rows, **checks}


def distribution_table(rows: list[dict[str, object]]) -> str:
    counts = Counter(
        (row["unit"], row["branch"], row["category"], row["position"],
         row["squad_category"] or "-", row["expected"])
        for row in rows
    )
    header = ("소속", "군별", "구분", "직책", "분대 구분", "예상 판정", "인원")
    lines = [" | ".join(header), " | ".join("---" for _ in header)]
    for key, count in sorted(counts.items(), key=lambda item: (item[0][5] != "편성 대상", item[0])):
        lines.append(" | ".join([*map(str, key), str(count)]))
    lines.append(f"합계 | | | | | | {sum(counts.values())}")
    return "\n".join(lines)


def driver_report(db) -> list[dict[str, object]]:
    """Per squad: 운전병 seated (saved + preview) and 운전병 left in its legal pool.

    Report only; no squad is required to contain a 운전병. The pool comes from the shared
    `focus_squad` validation of the current preview, so it uses the same placement rules.
    """
    from user.app.services.organization import formation_overview, root_node_id, validate_formation_plan

    root_id = root_node_id(db)
    preview = formation_overview(db, root_id)
    placements = [(row["military_number"], row["squad_id"]) for row in preview["assignments"]]
    report = []
    for squad in preview["squads"]:
        pool = validate_formation_plan(db, root_id, placements, focus_squad=squad["squad_id"])["squad_pool"]
        report.append({"squad_id": squad["squad_id"], "path": squad["path"], "category": squad["category"],
                       "seated_drivers": pool["driver_count"], "pool_drivers": pool["driver_candidates"]})
    return report


def driver_table(report: list[dict[str, object]]) -> str:
    header = ("분대", "분대 구분", "배치 운전병", "배치 가능 운전병 후보")
    lines = [" | ".join(header), " | ".join("---" for _ in header)]
    for row in report:
        lines.append(" | ".join(str(row[key]) for key in ("path", "category", "seated_drivers", "pool_drivers")))
    missing = [str(row["path"]) for row in report if not row["seated_drivers"]]
    lines.append(f"운전병 없는 분대: {', '.join(missing) if missing else '없음'}")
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
    result = confirm_formation_preview(db, root_id, preview["snapshot_id"], actor.id,
                                       f"{actor.username} (seed)")
    nodes = {node.id: node for node in db.scalars(select(OrganizationNode))}
    squads = []
    for row in hierarchy(db):
        if row["kind"] != "squad":
            continue
        members = list(db.scalars(select(Person).where(Person.squad_id == row["squad_id"])))
        parent = nodes.get(row["parent_id"])
        squads.append({"node_id": row["id"], "path": f"{parent.name if parent else '?'} {row['name']}",
                       "category": row["category"], "count": row["person_count"],
                       "capacity": row["planned_strength"], "remaining": row["shortfall"],
                       "group": sorted({f"{m.branch}/{m.position}" for m in members}),
                       "years": sorted({m.service_year for m in members})})
    return {"preview_counts": preview["counts"],
            "excluded_by_reason": preview["excluded_by_reason"],
            "unplaced_by_reason": preview["unplaced_by_reason"],
            "result": result, "squads": squads}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, required=True, help="Database to reseed")
    parser.add_argument("--auto-fill", action="store_true",
                        help="Run 자동편성 for the root unit after seeding")
    parser.add_argument("--allow-live", type=Path, default=None, metavar="BACKUP",
                        help="Required for the live DB: a verified backup outside the repository")
    args = parser.parse_args()
    path, live = resolve_target(args.db, args.allow_live)
    bind_app_engine(path)

    from sqlalchemy.orm import Session
    from reset_test_data import backup_database
    from user.app.database import engine, init_db
    from user.app.services.training_recalculation import _today_korea

    if not live:
        print(f"Backup of copy: {backup_database(path)}", flush=True)
    init_db()
    today = _today_korea()
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        connection.commit()
        before = table_counts(connection)
        connection.exec_driver_sql("BEGIN EXCLUSIVE")
        with Session(bind=connection) as db:
            result = regenerate(db, today)
            db.commit()
        connection.commit()
        after = table_counts(connection)
    print(f"DB: {path} ({'LIVE' if live else 'copy'})")
    print(f"Deleted: {json.dumps(result['deleted'], ensure_ascii=False)}")
    print(count_diff(before, after))
    print(json.dumps(result["tree"], ensure_ascii=False, indent=1))
    print(distribution_table(result["rows"]))
    print(json.dumps({"counts": result["counts"],
                      "excluded_by_reason": result["excluded_by_reason"]},
                     ensure_ascii=False, indent=1))
    with Session(engine) as db:
        print("운전병 (미리보기 기준)")
        print(driver_table(driver_report(db)))
    if args.auto_fill:
        with Session(engine) as db:
            report = run_auto_fill(db)
            print(json.dumps(report, ensure_ascii=False, indent=1, default=str))
            print("운전병 (자동편성 확정 후)")
            print(driver_table(driver_report(db)))
    engine.dispose()


if __name__ == "__main__":
    main()
