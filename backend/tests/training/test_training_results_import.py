"""훈련결과 CSV 가져오기: session roster, draft-only preview, atomic audited save."""

import json
from datetime import date

from sqlalchemy import func, select

from user.app.main import app
from user.app.models import Education, Person
from user.app.models.audit_log import AuditLog
from user.app.models.user import User
from user.app.services.auth import hash_password
from backend.tests.support.database import make_session
from backend.tests.support.training_api import authenticated_client, make_result_record

HEADER = "군번,결과,인정시간,시간 초과 허용,메모"


def _person(db, military_number: str, name: str) -> Person:
    person = Person(
        military_number=military_number, name=name, branch="육군", rank="병장",
        service_year=1, mobilization_status="동원미지정", status="active",
    )
    db.add(person)
    db.flush()
    return person


def _setup():
    db = make_session()
    user = User(username="scheduler-import", password_hash=hash_password("long-enough-password"), role="scheduler")
    first = _person(db, "26-CSV-001", "가져오기 일")
    second = _person(db, "26-CSV-002", "가져오기 이")
    outsider = _person(db, "26-CSV-009", "다른 일정")
    db.add(Education(
        person_id=first.military_number, education_year=1, training_year=date.today().year,
        training_type="기본훈련", training_round=1, attendance_status="이수", training_hours=8, version=1,
    ))
    first_record = make_result_record(db, first.military_number)
    second_record = Education(
        person_id=second.military_number, education_year=1, training_year=first_record.training_year,
        scheduled_date=first_record.scheduled_date, schedule_id=first_record.schedule_id,
        training_type=first_record.training_type, training_round=1,
        attendance_status="scheduled", training_hours=0, version=1,
    )
    db.add(second_record)
    make_result_record(db, outsider.military_number)
    db.flush()
    client, headers = authenticated_client(db, user)
    return db, client, headers, first_record.schedule_id, first_record, second_record


def _upload(client, headers, schedule_id: int, lines: list[str] | bytes):
    content = lines if isinstance(lines, bytes) else "\n".join([HEADER, *lines]).encode("utf-8-sig")
    return client.post(
        f"/reservists/training-schedules/{schedule_id}/results-import/preview",
        files={"file": ("results.csv", content, "text/csv")}, headers=headers,
    )


def _db_state(db) -> tuple:
    db.expire_all()
    rows = db.execute(select(
        Education.id, Education.attendance_status, Education.training_hours, Education.version, Education.notes,
    ).order_by(Education.id)).all()
    return [tuple(row) for row in rows], db.scalar(select(func.count(AuditLog.id)))


def _issue_kinds(response) -> set[tuple[int, str]]:
    return {(issue["row_number"], issue["kind"]) for issue in response.json()["issues"]}


def test_session_roster_lists_only_people_assigned_to_that_schedule() -> None:
    db, client, headers, schedule_id, *_ = _setup()
    try:
        response = client.get(f"/reservists/training-schedules/{schedule_id}/roster", headers=headers)
        assert response.status_code == 200, response.text
        assert [row["military_number"] for row in response.json()["roster"]] == ["26-CSV-001", "26-CSV-002"]
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_template_is_utf8_bom_with_roster_and_neutralized_cells() -> None:
    db, client, headers, schedule_id, first_record, _ = _setup()
    try:
        first_record.notes = "=HYPERLINK(1)"
        db.commit()
        response = client.get(
            f"/reservists/training-schedules/{schedule_id}/results-template.csv", headers=headers,
        )
        assert response.status_code == 200, response.text
        assert response.content.startswith(b"\xef\xbb\xbf")
        lines = response.content.decode("utf-8-sig").splitlines()
        assert lines[0] == HEADER
        assert [line.split(",")[0] for line in lines[1:]] == ["26-CSV-001", "26-CSV-002"]
        assert "'=HYPERLINK(1)" in lines[1]
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_preview_is_draft_only_and_rejects_bad_rows_and_over_limit_hours() -> None:
    db, client, headers, schedule_id, first_record, _ = _setup()
    try:
        before = _db_state(db)

        limits = _upload(client, headers, schedule_id, [
            "26-CSV-001,참석,30,N,",  # only 24 annual hours remain after 기본훈련 8h
            "26-CSV-002,참석,40,N,",  # session capacity is 32h
            "26-CSV-009,참석,8,N,",   # assigned to another schedule
            "26-CSV-404,참석,8,N,",
            ",참석,8,N,",
        ])
        assert limits.status_code == 200, limits.text
        assert limits.json()["draft"] == []
        assert _issue_kinds(limits) == {
            (2, "invalid"), (3, "invalid"), (4, "unmatched"), (5, "unmatched"), (6, "invalid"),
        }

        bad_cells = _upload(client, headers, schedule_id, [
            "26-CSV-001,없는결과,8,N,", "26-CSV-002,참석,abc,N,",
            "26-CSV-002,참석,8,N,",
        ])
        assert bad_cells.json()["draft"] == []
        assert _issue_kinds(bad_cells) == {(2, "invalid"), (3, "duplicate"), (4, "duplicate")}
        assert _db_state(db) == before

        valid = _upload(client, headers, schedule_id, [
            "26-CSV-001,참석,24,N,'=메모", "26-CSV-002,무단불참,,N,연락 두절",
        ])
        assert valid.status_code == 200, valid.text
        assert valid.json()["issues"] == []
        rows = {row["military_number"]: row for row in valid.json()["draft"]}
        assert rows["26-CSV-001"]["training_hours"] == 24
        assert rows["26-CSV-001"]["notes"] == "=메모"
        assert rows["26-CSV-001"]["expected_version"] == first_record.version
        assert rows["26-CSV-002"]["training_hours"] == 0
        assert _db_state(db) == before
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_preview_accepts_cp949_and_rejects_oversize_and_wrong_header() -> None:
    db, client, headers, schedule_id, *_ = _setup()
    try:
        cp949 = f"{HEADER}\n26-CSV-002,무단불참,0,N,사유 확인\n".encode("cp949")
        decoded = _upload(client, headers, schedule_id, cp949)
        assert decoded.status_code == 200, decoded.text
        assert decoded.json()["draft"][0]["notes"] == "사유 확인"

        oversize = _upload(client, headers, schedule_id, b"x" * (1024 * 1024 + 1))
        assert oversize.status_code == 413

        wrong = _upload(client, headers, schedule_id, "군번,결과\n26-CSV-002,참석\n".encode("utf-8"))
        assert wrong.status_code == 422
        assert "인정시간" in wrong.json()["detail"]
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_template_import_and_save_require_a_logged_in_scheduler() -> None:
    db, client, _, schedule_id, first_record, _ = _setup()
    try:
        before = _db_state(db)
        assert client.get(f"/reservists/training-schedules/{schedule_id}/results-template.csv").status_code == 401
        assert _upload(client, {}, schedule_id, ["26-CSV-002,참석,8,N,"]).status_code == 401
        save = client.post("/reservists/training-results/bulk-confirm", json={
            "idempotency_key": "anonymous-save-0001", "entries": [{
                "education_id": first_record.id, "expected_version": first_record.version,
                "attendance_status": "참석", "training_hours": 8,
            }],
        })
        assert save.status_code == 401
        db.expire_all()
        assert _db_state(db) == before
    finally:
        app.dependency_overrides.clear()
        db.close()


def test_stale_save_is_rejected_and_valid_save_is_atomic_and_audited_per_person() -> None:
    db, client, headers, _, first_record, second_record = _setup()
    try:
        first_id, second_id = first_record.id, second_record.id
        second_record.version = 2  # someone else saved after the page loaded
        db.commit()
        before = _db_state(db)

        def entries(second_version: int) -> list[dict]:
            return [
                {"education_id": first_id, "expected_version": 1, "attendance_status": "참석",
                 "training_hours": 24, "notes": "CSV", "input_source": "csv"},
                {"education_id": second_id, "expected_version": second_version,
                 "attendance_status": "무단불참", "training_hours": 0, "input_source": "manual"},
            ]

        stale = client.post("/reservists/training-results/bulk-confirm", headers=headers, json={
            "idempotency_key": "csv-import-stale-0001", "source_kind": "manual", "entries": entries(1),
        })
        assert stale.status_code == 409, stale.text
        assert _db_state(db) == before

        saved = client.post("/reservists/training-results/bulk-confirm", headers=headers, json={
            "idempotency_key": "csv-import-save-0001", "source_kind": "manual", "entries": entries(2),
        })
        assert saved.status_code == 200, saved.text
        db.expire_all()
        assert db.get(Education, first_id).training_hours == 24
        assert db.get(Education, second_id).attendance_status == "무단불참"
        audits = {
            audit.record_id: audit for audit in db.scalars(select(AuditLog).where(
                AuditLog.action == "training_result.bulk_confirm",
            )).all()
        }
        assert set(audits) == {first_id, second_id}
        first_before = json.loads(audits[first_id].before_data)
        first_after = json.loads(audits[first_id].after_data)
        assert first_before["attendance_status"] == "scheduled"
        assert (first_after["attendance_status"], first_after["training_hours"], first_after["notes"]) == (
            "참석", 24, "CSV",
        )
        assert first_after["input_source"] == "csv"
        assert json.loads(audits[second_id].after_data)["input_source"] == "manual"
    finally:
        app.dependency_overrides.clear()
        db.close()
