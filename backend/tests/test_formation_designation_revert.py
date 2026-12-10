"""The one-off revert of designation values written by the retired assignment logic."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.database import Base
from user.app.models.annual_status import AnnualStatus
from user.app.models.audit_log import AuditLog
from user.app.models.formation_designation import FormationDesignation
from user.app.models.person import Person
from user.app.services.formation_designation import (
    DESIGNATION_ACTION, REVERT_ACTION, revert_formation_designations,
)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


BASE_TIME = datetime(2026, 6, 1, 9, 0, 0)


def _audit(db, person_id, action, when, *, entity_key=..., after=None):
    db.add(AuditLog(
        action=action, table_name="person",
        entity_key=person_id if entity_key is ... else entity_key,
        actor_label="test", created_at=when, after_data=after,
    ))
    db.flush()


def _designated_person(db, number, *, year=2, previous="동원미지정", annual_existed=True,
                       status="동원지정", annual_status="동원지정", semester=None):
    """A person the old assign-sets-동원지정 logic changed, with its snapshot and audit row."""
    db.add(Person(military_number=number, name=number, branch="육군", rank="병장",
                  unit="삼각동대", position="소총수", service_year=year,
                  mobilization_status=status, is_test_data=True))
    db.flush()
    db.add(AnnualStatus(person_id=number, service_year=year,
                        mobilization_status=annual_status, semester_completed=semester))
    db.add(FormationDesignation(
        person_id=number, service_year=year, previous_status=previous,
        previous_annual_status=previous if annual_existed else None,
        previous_annual_exists=annual_existed, changed=True,
    ))
    _audit(db, number, DESIGNATION_ACTION, BASE_TIME)
    db.flush()


def test_restores_person_and_annual_and_removes_the_snapshot(db):
    _designated_person(db, "26-10000001")
    report = revert_formation_designations(db, apply=True)
    db.flush()

    assert [item.person_id for item in report.reverted] == ["26-10000001"]
    assert db.get(Person, "26-10000001").mobilization_status == "동원미지정"
    assert db.get(AnnualStatus, ("26-10000001", 2)).mobilization_status == "동원미지정"
    assert db.get(FormationDesignation, "26-10000001") is None
    audit = db.scalars(select(AuditLog).where(AuditLog.action == REVERT_ACTION)).all()
    assert len(audit) == 1 and audit[0].entity_key == "26-10000001"


def test_dry_run_reports_without_writing(db):
    _designated_person(db, "26-10000002")
    report = revert_formation_designations(db, apply=False)
    db.flush()

    assert [item.person_id for item in report.reverted] == ["26-10000002"]
    assert report.reverted[0].person_after == "동원미지정"
    assert db.get(Person, "26-10000002").mobilization_status == "동원지정"
    assert db.get(FormationDesignation, "26-10000002") is not None
    assert not db.scalars(select(AuditLog).where(AuditLog.action == REVERT_ACTION)).all()


def test_later_manual_edit_is_a_conflict_and_left_alone(db):
    _designated_person(db, "26-10000003")
    _audit(db, "26-10000003", "person.update", BASE_TIME + timedelta(hours=1),
           after='{"mobilization_status": "동원지정"}')
    report = revert_formation_designations(db, apply=True)

    assert [item.person_id for item in report.conflicts] == ["26-10000003"]
    assert "person.update" in report.conflicts[0].reason
    assert db.get(Person, "26-10000003").mobilization_status == "동원지정"
    assert db.get(FormationDesignation, "26-10000003") is not None


def test_unattributed_annual_edit_fails_closed(db):
    _designated_person(db, "26-10000004")
    # Older annual_status.update rows carry no entity key; they cannot be ruled out.
    _audit(db, "26-10000004", "annual_status.update", BASE_TIME + timedelta(hours=1),
           entity_key=None)
    report = revert_formation_designations(db, apply=True)

    assert [item.person_id for item in report.conflicts] == ["26-10000004"]
    assert db.get(Person, "26-10000004").mobilization_status == "동원지정"


def test_annual_row_created_by_the_old_logic_is_removed(db):
    _designated_person(db, "26-10000005", annual_existed=False)
    report = revert_formation_designations(db, apply=True)
    db.flush()

    assert report.reverted and report.reverted[0].annual_removed is True
    assert db.get(AnnualStatus, ("26-10000005", 2)) is None
    assert db.get(Person, "26-10000005").mobilization_status == "동원미지정"


def test_created_annual_row_with_other_data_is_a_conflict(db):
    _designated_person(db, "26-10000006", annual_existed=False, semester=True)
    report = revert_formation_designations(db, apply=True)

    assert [item.person_id for item in report.conflicts] == ["26-10000006"]
    assert db.get(AnnualStatus, ("26-10000006", 2)) is not None


def test_values_no_longer_designated_are_skipped_and_the_snapshot_is_cleared(db):
    _designated_person(db, "26-10000007", status="동원미지정", annual_status="동원미지정")
    report = revert_formation_designations(db, apply=True)
    db.flush()

    assert [item.person_id for item in report.unchanged] == ["26-10000007"]
    assert db.get(Person, "26-10000007").mobilization_status == "동원미지정"
    assert db.get(FormationDesignation, "26-10000007") is None
