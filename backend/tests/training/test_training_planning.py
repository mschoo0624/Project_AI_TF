"""Planning reuses canonical training rules and never persists projected history."""

import csv
import io
import json
from datetime import date, datetime

import pytest
from sqlalchemy import event, select, text

from backend.tests.support.database import make_session
from backend.tests.support.training_api import authenticated_client
from user.app.database import Base
from user.app.main import app
from user.app.models import Education, Person
from user.app.models.audit_log import AuditLog
from user.app.models.training_recalculation import TrainingCarryover
from user.app.models.user import User
from user.app.services import training_planning as planning
from user.app.services.training import KOREA, all_training_progress, training_plan
from user.app.services.training_recalculation import recalculate_person

AS_OF = datetime(2026, 12, 15, 12, tzinfo=KOREA)


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(planning, "planning_now", lambda: AS_OF)
    session = make_session()
    try:
        yield session
    finally:
        app.dependency_overrides.clear()
        engine = session.get_bind()
        session.close()
        engine.dispose()


def _person(db, year=1, hours=8, *, key="SYNTHETIC", rank="병장", designation="동원미지정"):
    person = Person(
        military_number=key, name="합성 인원", branch="육군", rank=rank,
        service_year=year, discharge_date=date(2026 - year, 1, 1),
        mobilization_status=designation, status="active", is_test_data=True,
    )
    db.add(person)
    for service_year in range(1, year + 1):
        components = training_plan(service_year, designation, person.branch, rank)
        remaining = hours if service_year == year else sum(int(c["hours"]) for c in components)
        if year >= 8 and service_year == 6:
            remaining -= 4
        for component in components:
            counted = min(int(component["hours"]), remaining)
            remaining -= counted
            db.add(Education(
                person_id=key, education_year=service_year,
                training_year=2026 - year + service_year,
                training_type=str(component["name"]), training_hours=counted,
                attendance_status="참석" if counted else "연기",
                source_kind="manual",
            ))
        if remaining > 0 and components:
            db.add(Education(
                person_id=key, education_year=service_year, training_year=2026,
                training_type=str(components[0]["name"]), training_hours=remaining,
                attendance_status="참석", source_kind="manual",
            ))
    db.flush()
    recalculate_person(db, key, today=AS_OF.date(), reconcile_assignments=False)
    db.commit()
    return person


def _snapshot(db):
    db.expire_all()
    return {
        table.name: sorted(
            (tuple(row) for row in db.execute(select(table))), key=repr,
        )
        for table in Base.metadata.sorted_tables
        if table.name not in {"audit_log", "auth_session"}
    }


def test_planning_reuses_sources_without_per_person_queries_or_changing_results(db, monkeypatch):
    for index, year in enumerate((1, 4, 6, 8)):
        _person(db, year=year, key=f"BATCH-{index}")
    legacy_calculation = planning.calculate_training_state
    with monkeypatch.context() as legacy:
        legacy.setattr(planning, "calculate_training_state", lambda db, person, today, **kwargs:
                       legacy_calculation(db, person, today))
        expected = planning.training_planning(db)
    statements = []

    def record_select(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    before = _snapshot(db)
    db.execute(text("PRAGMA query_only=ON"))
    event.listen(db.get_bind(), "before_cursor_execute", record_select)
    try:
        actual = planning.training_planning(db)
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", record_select)
        db.execute(text("PRAGMA query_only=OFF"))
    assert actual == expected
    assert len(statements) <= 12
    assert _snapshot(db) == before

    # New requests must read current records rather than a retained cache.
    record = db.scalar(select(Education).where(Education.person_id == "BATCH-0"))
    record.training_hours = 16
    db.commit()
    assert planning.training_planning(db).people != actual.people


def test_planning_subset_matches_full_report_and_empty_selection_stays_empty(db):
    for key in ("SELECTED", "UNRELATED"):
        _person(db, year=4, key=key)
    full = planning.training_planning(db)
    subset = planning.training_planning(db, person_ids={"SELECTED", "UNKNOWN"})
    single = planning.training_planning(db, person_id="SELECTED")
    assert subset == single
    assert subset.people == [row for row in full.people if row.military_number == "SELECTED"]
    assert subset.discrepancies == [row for row in full.discrepancies if row.military_number == "SELECTED"]
    assert planning.training_planning(db, person_ids=set()).people == []
    assert planning.training_planning(db, person_id="SELECTED", person_ids={"UNRELATED"}).people == []


def test_assignment_display_calculates_only_targets_and_existing_roster(db, monkeypatch):
    from user.app.models import TrainingSchedule, TrainingSession
    from user.app.services.training_results import assignment_selection_data

    for key in ("TARGET", "ASSIGNED", "UNRELATED"):
        _person(db, key=key)
    schedule = TrainingSchedule(
        title="합성 후보 범위", training_type="동원훈련Ⅱ형", training_round=1, service_year=1,
        sessions=[TrainingSession(day_number=1, session_date=date(2027, 1, 11), credited_hours=8)],
    )
    db.add(schedule)
    db.flush()
    db.add(Education(
        person_id="ASSIGNED", education_year=1, training_year=2027,
        training_type="동원훈련Ⅱ형", training_hours=0, attendance_status="scheduled",
        schedule_id=schedule.id,
    ))
    db.commit()
    calculated = set()
    original = planning.calculate_training_state

    def calculate(db, person, *args, **kwargs):
        calculated.add(person.military_number)
        return original(db, person, *args, **kwargs)

    monkeypatch.setattr(planning, "calculate_training_state", calculate)
    report = assignment_selection_data(db, schedule.id, [
        {"military_number": "TARGET", "training_round": 1, "assignment_error": None},
    ])
    assert calculated == {"TARGET", "ASSIGNED"}
    assert {row["military_number"] for row in report["people"]} == calculated
    assert report["counts"] == {"all": 2, "assignable": 1, "assigned": 1, "unavailable": 0}


@pytest.mark.parametrize("year,rank,designation,carryover,obligation", [
    (4, "병장", "동원지정", 20, 20),
    (4, "중사", "동원지정", 20, 28),
    (6, "병장", "동원미지정", 12, 0),
    (8, "병장", "동원미지정", 4, 0),
])
def test_projection_matches_persisted_training_service_at_year_boundary(
    db, year, rank, designation, carryover, obligation,
):
    person = _person(db, year, rank=rank, designation=designation)
    before = _snapshot(db)
    db.execute(text("PRAGMA query_only=ON"))
    try:
        report = planning.training_planning(db)
    finally:
        db.execute(text("PRAGMA query_only=OFF"))
    row = report.people[0]
    assert row.current_service_year == year
    assert row.target_service_year == year + 1
    assert row.projected_carryover_hours == carryover
    assert row.target_obligation_hours == obligation
    assert row.target_total_required_hours == obligation + carryover
    assert row.flags.expiry_policy_review is (year == 8)
    assert row.flags.carryover_expiring is None
    assert report.discrepancies == []
    assert not db.new and not db.dirty and not db.deleted
    assert _snapshot(db) == before

    # A separate, rolled-back write path is the golden oracle, not the planner.
    savepoint = db.begin_nested()
    person.service_year = year + 1
    db.flush()
    golden = recalculate_person(
        db, person.military_number, today=date(2027, 1, 1), reconcile_assignments=False,
    )
    db.flush()
    progress = all_training_progress(db, person)[year + 1]
    assert row.projected_carryover_hours == sum(item["remaining_hours"] for item in golden["carryovers"])
    assert row.target_obligation_hours == progress["target_hours"]
    assert row.projected_carryover_hours == progress["carryover_hours"]
    savepoint.rollback()
    assert _snapshot(db) == before


@pytest.mark.parametrize("hours,state,remaining,excess,label", [
    (8, "remaining", 24, 0, "잔여 24시간"),
    (32, "completed", 0, 0, "완료"),
    (40, "excess", 0, 8, "초과 8시간"),
])
def test_annual_hours_states_and_backend_labels(db, hours, state, remaining, excess, label):
    _person(db, hours=hours)
    row = planning.training_planning(db).people[0]
    assert row.current_hours.required_hours == 32
    assert row.current_hours.recognized_hours == hours
    assert row.current_hours.remaining_hours == remaining
    assert row.current_hours.excess_hours == excess
    assert row.hours_state == state
    assert row.hours_label == label


def test_existing_carryover_is_separate_from_annual_hours_and_discrepancies_are_not_fixed(db):
    person = _person(db, year=8)
    untouched = _person(db, key="UNTOUCHED", hours=32)
    debt = db.scalar(select(TrainingCarryover).where(TrainingCarryover.person_id == person.military_number))
    debt.remaining_hours = 3
    db.commit()
    before = _snapshot(db)
    report = planning.training_planning(db)
    row = next(row for row in report.people if row.military_number == person.military_number)
    assert row.current_hours.required_hours == 0
    assert row.current_hours.recognized_hours == 0
    assert row.current_hours.remaining_hours == 0
    assert row.current_hours.carried_hours == 4
    assert row.projected_carryover_hours == 4
    assert row.hours_state == "needs_review"
    assert row.flags.stored_vs_projected_mismatch
    assert [item.military_number for item in report.discrepancies] == [person.military_number]
    difference = report.discrepancies[0].differences[0]
    assert (difference.stored_hours, difference.projected_hours) == (3, 4)
    assert next(row for row in report.people if row.military_number == untouched.military_number).hours_state == "completed"
    assert _snapshot(db) == before


def test_hours_already_used_for_old_debt_are_not_annual_excess_or_deducted_twice(db):
    person = _person(db, year=2, hours=40)
    previous = db.scalar(select(Education).where(Education.education_year == 1))
    previous.training_hours = 0
    previous.attendance_status = "연기"
    recalculate_person(db, person.military_number, today=AS_OF.date(), reconcile_assignments=False)
    db.commit()
    before = _snapshot(db)
    row = planning.training_planning(db).people[0]
    assert row.current_hours.required_hours == 32
    assert row.current_hours.recognized_hours == 32
    assert row.current_hours.remaining_hours == 0
    assert row.current_hours.excess_hours == 0
    assert row.current_hours.carried_hours == 24
    assert row.projected_carryover_hours == 24
    assert not row.flags.stored_vs_projected_mismatch
    assert _snapshot(db) == before


def test_imported_carryover_and_policy_credits_use_the_canonical_engine(db):
    from user.app.models.training_recalculation import TrainingStatusPolicy

    person = _person(db)
    record = db.scalar(select(Education))
    record.attendance_status = "approved_credit"
    record.training_hours = 4
    db.add_all([
        TrainingStatusPolicy(
            status_key="approved_credit", counts_hours=False, credits_hours=True,
            advances_round=False, confirmed_absence=False, enabled=True,
        ),
        TrainingCarryover(
            person_id=person.military_number, origin_year=0, training_type="동원훈련Ⅱ형",
            origin_round=1, current_round=1, original_hours=6, imported_hours=6,
            remaining_hours=6, status="open", reason_code="transfer_import",
        ),
    ])
    db.flush()
    recalculate_person(db, person.military_number, today=AS_OF.date(), reconcile_assignments=False)
    db.commit()
    before = _snapshot(db)
    row = planning.training_planning(db).people[0]
    assert row.current_hours.recognized_hours == 4
    assert row.current_hours.remaining_hours == 28
    assert row.current_hours.carried_hours == 6
    assert row.projected_carryover_hours == 34
    assert not row.flags.stored_vs_projected_mismatch
    assert _snapshot(db) == before


def test_missing_and_upcoming_results_require_review_without_synthesizing_absences(db):
    person = _person(db)
    db.add_all([
        Education(
            person_id=person.military_number, education_year=1, training_year=2026,
            training_type="동원훈련Ⅱ형", training_hours=0, attendance_status="scheduled",
            scheduled_date=day,
        )
        for day in (date(2026, 12, 1), date(2026, 12, 25))
    ])
    db.commit()
    before = _snapshot(db)
    row = planning.training_planning(db).people[0]
    assert row.flags.missing_results and row.flags.unfinished_sessions
    assert row.hours_state == "needs_review" and row.hours_label == "확인 필요"
    assert row.current_hours.remaining_hours == 24
    assert _snapshot(db) == before


def test_year_date_mismatch_and_missing_designation_are_explicit_review_states(db):
    person = _person(db)
    person.service_year = 0
    person.mobilization_status = None
    db.commit()
    before = _snapshot(db)
    row = planning.training_planning(db).people[0]
    assert row.current_service_year == 1 and row.stored_service_year == 0
    assert row.hours_state == "needs_review"
    assert "service_year_mismatch" in row.review_reasons
    assert "missing_designated_status" in row.review_reasons
    assert _snapshot(db) == before


def test_future_year_uses_existing_annual_designation_and_missing_date_fallback(db):
    from user.app.models.annual_status import AnnualStatus

    person = _person(db, year=4, designation="동원지정")
    person.discharge_date = None
    db.add(AnnualStatus(
        person_id=person.military_number, service_year=5, mobilization_status="학생예비군",
        semester_completed=True,
    ))
    db.commit()
    before = _snapshot(db)
    row = planning.training_planning(db).people[0]
    assert row.target_mobilization_status == "학생예비군"
    assert row.target_obligation_hours == 8
    assert row.current_service_year == 4 and row.target_service_year == 5
    assert _snapshot(db) == before


def test_authenticated_api_defaults_next_year_and_never_writes_training_or_history(db):
    _person(db)
    client, headers = authenticated_client(db, User(
        username="planning-viewer", password_hash="not-used", role="viewer",
    ))
    before = _snapshot(db)
    audit_before = list(db.scalars(select(AuditLog.id)))
    response = client.get("/reservists/training-planning", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["current_year"] == 2026 and payload["target_year"] == 2027
    assert payload["as_of"] == AS_OF.isoformat()
    assert payload["people"][0]["as_of"] == payload["as_of"]
    assert _snapshot(db) == before
    assert list(db.scalars(select(AuditLog.id))) == audit_before
    for query in ("?target_year=2026", "?target_year=2025", "?target_year=10000", "?target_year=bad"):
        assert client.get("/reservists/training-planning" + query, headers=headers).status_code == 422
    assert client.get("/reservists/training-planning").status_code == 401
    assert client.get("/reservists/training-planning", headers={"Authorization": "Bearer invalid"}).status_code == 401


def test_csv_exports_only_selected_view_neutralizes_cells_and_logs_without_history_writes(db):
    person = _person(db, hours=32)
    person.name = "=formula"
    _person(db, key="+PARTIAL")
    db.commit()
    client, headers = authenticated_client(db, User(
        username="planning-exporter", password_hash="not-used", role="scheduler",
    ))
    before = _snapshot(db)
    response = client.get("/reservists/training-planning/export.csv?view=carryover", headers=headers)
    assert response.status_code == 200, response.text
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 1 and rows[0]["군번"] == "'+PARTIAL"
    assert rows[0]["올해 잔여시간"] == "24"
    assert rows[0]["조회 기준시각"] == AS_OF.isoformat()
    response = client.get("/reservists/training-planning/export.csv", headers=headers)
    assert "'=formula" in response.content.decode("utf-8-sig")
    audits = list(db.scalars(select(AuditLog).where(AuditLog.action == "training_planning.export")))
    assert len(audits) == 2
    assert audits[0].actor_label == "planning-exporter"
    assert json.loads(audits[0].after_data) == {
        "target_year": 2027, "view": "carryover", "as_of": AS_OF.isoformat(), "row_count": 1,
    }
    assert _snapshot(db) == before
    assert client.get("/reservists/training-planning/export.csv").status_code == 401
    assert client.get("/reservists/training-planning/export.csv?view=invalid", headers=headers).status_code == 422


def test_empty_report_and_export_are_valid_and_permissions_reject_unknown_roles(db):
    client, headers = authenticated_client(db, User(
        username="planning-denied", password_hash="not-used", role="unsupported",
    ))
    assert planning.training_planning(db).people == []
    assert len(planning.planning_csv(planning.training_planning(db)).decode("utf-8-sig").splitlines()) == 1
    for path in ("/reservists/training-planning", "/reservists/training-planning/export.csv"):
        assert client.get(path, headers=headers).status_code == 403
