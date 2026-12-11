"""Personnel read/export access and audit records."""

import csv
import io
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from user.app.database import get_db
from user.app.models import Person
from user.app.models.user import User
from user.app.models.audit_log import AuditLog
from user.app.services.auth import hash_password, issue_session
from user.app.main import app
from backend.tests.support.database import make_session
from backend.tests.support.training_api import authenticated_client, make_result_record


def test_personnel_reads_and_export_work_without_auth_and_are_audited_anonymously() -> None:
    db = make_session()
    viewer = User(username="viewer-private-reads", password_hash=hash_password("long-enough-password"), role="viewer")
    scheduler = User(username="scheduler-private-reads", password_hash=hash_password("long-enough-password"), role="scheduler")
    person = Person(
        military_number="26-RESULT-PRIVATE", name="  =2+2 한글", branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    record = make_result_record(db, person.military_number)
    record.notes = "  =1+1 확인"
    client, viewer_headers = authenticated_client(db, viewer, scheduler)

    anonymous_read = client.get(f"/reservists/{person.military_number}/training-hours")
    anonymous_dashboard = client.get("/dashboard/summary")
    anonymous_hierarchy = client.get("/organization")
    viewer_read = client.get(f"/reservists/{person.military_number}/training-hours", headers=viewer_headers)
    history = client.get(f"/reservists/training-results/people/{person.military_number}", headers=viewer_headers)
    viewer_export = client.get("/reservists/training-results/export.csv", headers=viewer_headers)
    scheduler_token, _ = issue_session(db, scheduler)
    db.commit()
    scheduler_export = client.get("/reservists/training-results/export.csv", headers={
        "Authorization": f"Bearer {scheduler_token}",
    })

    assert anonymous_read.status_code == 200
    assert anonymous_dashboard.status_code == 200
    assert anonymous_hierarchy.status_code == 200
    assert viewer_read.status_code == 200
    assert history.status_code == 200
    assert viewer_export.status_code == 200
    assert scheduler_export.status_code == 200
    csv_text = scheduler_export.content.decode("utf-8")
    exported_row = next(csv.DictReader(io.StringIO(csv_text)))
    assert exported_row["name"] == "'  =2+2 한글"
    assert exported_row["notes"] == "'  =1+1 확인"
    view_audit = db.scalars(select(AuditLog).where(
        AuditLog.action == "training_result.history.view",
        AuditLog.entity_key == person.military_number,
    ).order_by(AuditLog.id.desc())).first()
    export_audit = db.scalars(select(AuditLog).where(
        AuditLog.action == "training_results.export",
    ).order_by(AuditLog.id.desc())).first()
    assert view_audit.user_id is None
    assert export_audit.user_id is None
    assert view_audit.actor_label == "unauthenticated"
    assert export_audit.actor_label == "unauthenticated"
    app.dependency_overrides.clear()
    db.close()


@pytest.mark.parametrize(("path", "expected_status"), [
    ('/reservists/prosecution-targets', 200),
    ('/reservists/training-review-targets', 200),
    ('/reservists', 200),
    ('/persons', 200),
    ('/persons/assignment-candidates?position=소총수', 200),
    ('/reservists/private-read-matrix', 404),
    ('/persons/private-read-matrix', 404),
    ('/reservists/private-read-matrix/training-hours', 404),
    ('/squads/assignment-candidates', 410),
    ('/squads/assignments/recommendations/private-read-matrix', 400),
    ('/squads', 200),
    ('/squads/999', 404),
    ('/reservists/training-schedules', 200),
    ('/reservists/training-schedules/1/roster', 404),
    ('/reservists/training-schedules/1/assignment-candidates', 404),
    ('/reservists/training-results/worklists', 200),
    ('/reservists/training-results/people/private-read-matrix', 404),
    ('/reservists/training-results/export.csv', 200),
    ('/transfers', 200),
    ('/postponements', 200),
    ('/dashboard/summary', 200),
    ('/dashboard/daily', 200),
    ('/organization', 200),
])
def test_personnel_read_routes_do_not_require_authentication(path: str, expected_status: int) -> None:
    db = make_session()
    app.dependency_overrides[get_db] = lambda: db
    response = TestClient(app).get(path)
    assert response.status_code == expected_status, f"{path}: {response.text}"
    app.dependency_overrides.clear()
    db.close()
