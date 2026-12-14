from datetime import date, timedelta

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.database import Base
from user.app.models import Education, Person, TrainingSchedule, TrainingSession
from user.app.models.squad import Squad
from user.app.services.formation_rules import formation_columns
from user.app.services.training_results import schedule_eligible_people

SESSION_DATE = date.today() + timedelta(days=60)


def make_session() -> Session:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return Session(engine)


def person(number: str, *, designation: str = "동원지정", position: str | None = "보병",
           rank: str = "병장", status: str = "active", year: int = 2, **extra) -> Person:
    return Person(
        military_number=number, name=number, branch="육군", rank=rank, service_year=year,
        mobilization_status=designation, position=position, status=status, unit="삼각동대", **extra,
    )


def schedule(training_type: str = "동원훈련Ⅰ형", year: int = 2, on: date = SESSION_DATE) -> TrainingSchedule:
    return TrainingSchedule(
        title=f"{training_type} {on}", training_type=training_type, training_round=1, service_year=year,
        sessions=[TrainingSession(day_number=1, session_date=on, credited_hours=12)],
    )


def by_number(rows: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    return {str(row["military_number"]): row for row in rows}


def test_schedule_filters_by_training_type_status_and_groups_by_priority() -> None:
    db = make_session()
    db.add_all([
        person("A-INFANTRY"),
        person("A-DRIVER", position="운전병", driver_license_class="대형"),
        person("A-RIFLE", position="소총수"),
        person("B-UNDESIGNATED", designation="동원미지정"),
        person("C-HOLD", status="보류"),
        person("D-NO-POSITION", position=None),
        person("E-OTHER-YEAR", year=3),
    ])
    target = schedule()
    db.add(target)
    db.commit()

    result = schedule_eligible_people(db, target.id)

    assert [row["military_number"] for row in result["eligible"]["1순위"]] == ["A-INFANTRY"]
    assert [row["military_number"] for row in result["eligible"]["2순위"]] == ["A-DRIVER"]
    assert [row["military_number"] for row in result["eligible"]["3순위"]] == ["A-RIFLE"]
    assert result["eligible"]["1순위"][0]["category"] == "동원지정"
    excluded = by_number(result["excluded"])
    assert excluded["B-UNDESIGNATED"]["reason"].startswith("훈련 유형 불일치")
    assert excluded["C-HOLD"]["reason"] == "보류"
    assert excluded["D-NO-POSITION"]["reason"] == "직책 미등록"
    assert "E-OTHER-YEAR" not in excluded
    assert result["excluded_by_reason"] == {"훈련 유형 불일치": 1, "보류": 1, "직책 미등록": 1}
    assert result["schedule"]["categories"] == ["동원지정"]


def test_schedule_excludes_people_on_another_roster_the_same_day_without_writing() -> None:
    db = make_session()
    busy, free = person("BUSY"), person("FREE")
    other, target = schedule("동원훈련Ⅰ형"), schedule("동원훈련Ⅰ형")
    other.title = "다른 일정"
    db.add_all([busy, free, other, target])
    db.flush()
    db.add(Education(
        person_id=busy.military_number, education_year=2, training_year=SESSION_DATE.year,
        scheduled_date=SESSION_DATE, schedule_id=other.id, training_type=other.training_type,
        training_round=1, attendance_status="scheduled", training_hours=0, version=1,
    ))
    db.commit()
    before = db.scalar(select(func.count()).select_from(Education))

    result = schedule_eligible_people(db, target.id)

    assert [row["military_number"] for row in result["eligible"]["1순위"]] == ["FREE"]
    assert by_number(result["excluded"])["BUSY"]["reason"].startswith("일정 중복")
    assert db.scalar(select(func.count()).select_from(Education)) == before


def test_formation_columns_report_person_and_squad_category() -> None:
    db = make_session()
    squad = Squad(name="1분대", category="동원미지정")
    db.add(squad)
    db.flush()
    member = person("MISMATCH", squad_id=squad.id)
    senior = person("SENIOR", year=7, designation="동원미지정")
    db.add_all([member, senior])
    db.commit()

    columns = formation_columns(db, [member, senior])

    assert columns["MISMATCH"]["formation_category"] == "동원지정"
    assert columns["MISMATCH"]["squad_category"] == "동원미지정"
    assert columns["SENIOR"]["formation_category"] == "7~8년차"
    assert columns["SENIOR"]["squad_category"] is None
