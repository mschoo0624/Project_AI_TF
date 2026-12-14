"""Shared training API client and scheduled-record setup."""

from datetime import date, timedelta
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from user.app.database import get_db
from user.app.models import Education, TrainingSchedule, TrainingSession
from user.app.models.user import User
from user.app.services.auth import issue_session
from user.app.main import app


def authenticated_client(db: Session, *users: User) -> tuple[TestClient, dict[str, str]]:
    for user in users:
        db.add(user)
    db.flush()
    token, _ = issue_session(db, users[0])
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app), {"Authorization": f"Bearer {token}"}


def make_result_record(db: Session, person_id: str, *, training_type: str = "동원훈련Ⅱ형",
                       training_round: int = 1, credited_hours: int = 32) -> Education:
    past = date.today() - timedelta(days=2)
    schedule = TrainingSchedule(
        title="결과 입력 시험",
        training_type=training_type,
        training_round=training_round,
        service_year=1,
        sessions=[TrainingSession(day_number=1, session_date=past, credited_hours=credited_hours)],
    )
    db.add(schedule)
    db.flush()
    record = Education(
        person_id=person_id,
        education_year=1,
        training_year=past.year,
        scheduled_date=past,
        schedule_id=schedule.id,
        training_type=training_type,
        training_round=training_round,
        attendance_status="scheduled",
        training_hours=0,
        version=1,
    )
    db.add(record)
    db.flush()
    return record
