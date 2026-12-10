"""Demo calendar updates preserve source facts and can safely be rerun."""

from datetime import date, timedelta
import sqlite3

import pytest

from align_demo_training_dates import align_dates, main
from demo_training_dates import demo_training_sessions


@pytest.fixture
def database():
    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE person (military_number TEXT PRIMARY KEY, name TEXT, branch TEXT,
            rank TEXT, position TEXT, mobilization_status TEXT, unit TEXT);
        CREATE TABLE annual_status (person_id TEXT, service_year INTEGER, mobilization_status TEXT);
        CREATE TABLE training_schedule (id INTEGER PRIMARY KEY, title TEXT, training_type TEXT,
            training_round INTEGER, service_year INTEGER, status TEXT, created_at TEXT,
            updated_at TEXT, version INTEGER, demo_early_save_enabled INTEGER, demo_early_save_used INTEGER);
        CREATE TABLE training_session (id INTEGER PRIMARY KEY,
            schedule_id INTEGER REFERENCES training_schedule(id), day_number INTEGER,
            session_date TEXT, credited_hours INTEGER, UNIQUE(schedule_id, day_number),
            UNIQUE(schedule_id, session_date));
        CREATE TABLE education (id INTEGER PRIMARY KEY, person_id TEXT REFERENCES person(military_number),
            education_year INTEGER, training_year INTEGER, scheduled_date TEXT,
            schedule_id INTEGER REFERENCES training_schedule(id), training_type TEXT,
            training_round INTEGER, attendance_status TEXT, training_hours INTEGER,
            confirmed_at TEXT, source_kind TEXT, notes TEXT, version INTEGER DEFAULT 1);
        CREATE TABLE training_notification (education_id INTEGER PRIMARY KEY REFERENCES education(id),
            status TEXT, issued_at TEXT, delivered_at TEXT, last_attempt_at TEXT, updated_at TEXT);
        CREATE TABLE postponement (id INTEGER PRIMARY KEY, education_record_id INTEGER REFERENCES education(id),
            category TEXT, start_date TEXT, end_date TEXT);
    """)
    yield connection
    connection.close()


def add_record(connection, number, *, kind="동원훈련Ⅱ형", branch="육군", demo=True,
               start="2026-11-18", hours=0, status="무단불참", unit="삼각동대"):
    military_number = f"TEST-{number:04d}" if demo else f"26-{number:08d}"
    connection.execute("INSERT INTO person VALUES (?, ?, ?, '병장', '소총수', '동원미지정', ?)",
                       (military_number, f"가상훈련{number}" if demo else "실제인원", branch, unit))
    connection.execute("""INSERT INTO education
        (id, person_id, education_year, training_year, scheduled_date, training_type,
         training_round, attendance_status, training_hours, confirmed_at, source_kind, notes)
        VALUES (?, ?, 2, ?, ?, ?, 3, ?, ?, ?, 'attendance', ?)
    """, (number, military_number, int(start[:4]), start, kind, status, hours,
          start + " 00:00:00", "가상 테스트 자료" if demo else "실제 기록"))


@pytest.mark.parametrize("kind,branch,total,days,venue", [
    ("동원훈련Ⅰ형", "육군", 28, 3, "홍길동 예비군훈련장"),
    ("동원훈련Ⅱ형", "공군", 28, 3, "도깨비 예비군훈련장"),
    ("동원훈련Ⅱ형", "육군", 32, 4, "가나다 예비군훈련장"),
])
def test_alignment_preserves_facts_and_updates_linked_dates_idempotently(database, kind, branch, total, days, venue):
    for number in (1, 2):
        add_record(database, number, kind=kind, branch=branch)
    add_record(database, 3, demo=False)
    database.execute("INSERT INTO training_notification VALUES (1, 'sent', '2026-10-26 05:30:00',"
                     " '2026-10-30 05:30:00', '2026-10-30 05:30:00', '2026-10-30 05:30:00')")
    database.execute("INSERT INTO training_notification VALUES (2, 'pending', NULL, NULL, NULL, '2026-10-30')")
    database.execute("INSERT INTO postponement VALUES (1, 1, 'policy.test', '2026-11-17', '2026-11-30')")
    database.execute("INSERT INTO postponement VALUES (2, 1, 'travel.hold', '2026-01-01', NULL)")
    untouched = tuple(database.execute("SELECT * FROM education WHERE id=3").fetchone())

    with database:
        report = align_dates(database)
    assert report["created_schedules"] == 1
    assert report["updated_education"] == 2
    records = database.execute("SELECT * FROM education WHERE id IN (1, 2)").fetchall()
    assert records[0]["schedule_id"] == records[1]["schedule_id"]
    assert database.execute("SELECT location FROM training_schedule").fetchone()[0] == venue
    sessions = database.execute("SELECT * FROM training_session ORDER BY day_number").fetchall()
    assert [date.fromisoformat(row["session_date"]).weekday() for row in sessions] == list(range(days))
    assert sum(row["credited_hours"] for row in sessions) == total
    assert records[0]["scheduled_date"] == "2026-11-16"
    assert all(row["confirmed_at"][:10] == sessions[-1]["session_date"] for row in records)
    assert all((row["training_year"], row["attendance_status"], row["training_hours"], row["training_round"])
               == (2026, "무단불참", 0, 3) for row in records)
    assert tuple(database.execute("SELECT * FROM education WHERE id=3").fetchone()) == untouched
    notification = database.execute("SELECT * FROM training_notification WHERE education_id=1").fetchone()
    assert notification["issued_at"] == "2026-10-23 05:30:00"  # shifted Saturday moves to Friday
    assert notification["delivered_at"] == "2026-10-28 05:30:00"
    assert tuple(database.execute("SELECT issued_at, delivered_at FROM training_notification WHERE education_id=2").fetchone()) == (None, None)
    assert tuple(database.execute("SELECT start_date, end_date FROM postponement WHERE id=1").fetchone()) == ("2026-11-15", "2026-11-28")
    assert tuple(database.execute("SELECT start_date, end_date FROM postponement WHERE id=2").fetchone()) == ("2026-01-01", None)
    saved = list(database.iterdump())
    with database:
        assert align_dates(database) == {"checked_education": 2}
    assert list(database.iterdump()) == saved


def test_existing_four_day_28_hour_schedule_is_shortened_once_for_every_linked_person(database):
    for number in (1, 2):
        add_record(database, number, branch="공군")
    database.execute("INSERT INTO training_schedule VALUES (1, '기존 제목', '동원훈련Ⅱ형', 3, 2,"
                     " 'scheduled', '2026-01-01', '2026-01-01', 5, 0, 0)")
    for day, hours in enumerate((8, 8, 8, 4), 1):
        database.execute("INSERT INTO training_session VALUES (?, 1, ?, ?, ?)",
                         (day, day, f"2026-11-{17 + day}", hours))
    database.execute("UPDATE education SET schedule_id=1")
    with database:
        report = align_dates(database)
    assert report["updated_schedules"] == 1
    assert report.get("created_schedules", 0) == 0
    assert tuple(database.execute("SELECT title, version FROM training_schedule").fetchone()) == ("기존 제목", 6)
    assert [tuple(row) for row in database.execute("SELECT session_date, credited_hours FROM training_session ORDER BY day_number")] == [
        ("2026-11-16", 8), ("2026-11-17", 12), ("2026-11-18", 8),
    ]
    saved = list(database.iterdump())
    with database:
        assert align_dates(database) == {"checked_education": 2}
    assert list(database.iterdump()) == saved


def test_schedule_shared_with_non_demo_person_is_rejected_without_changes(database):
    add_record(database, 1)
    add_record(database, 2, demo=False)
    database.execute("INSERT INTO training_schedule VALUES (1, '공유 일정', '동원훈련Ⅱ형', 3, 2,"
                     " 'scheduled', '2026-01-01', '2026-01-01', 1, 0, 0)")
    database.execute("UPDATE education SET schedule_id=1")
    database.commit()
    saved = list(database.iterdump())
    with pytest.raises(ValueError, match="shared with non-demo"):
        with database:
            align_dates(database)
    assert list(database.iterdump()) == saved


def test_old_notification_schema_and_test_flag_are_supported(database):
    add_record(database, 1, demo=False)
    database.execute("ALTER TABLE person ADD COLUMN is_test_data INTEGER DEFAULT 0")
    database.execute("UPDATE person SET is_test_data=1")
    database.execute("ALTER TABLE training_notification DROP COLUMN delivered_at")
    database.execute("INSERT INTO training_notification VALUES (1, 'pending', NULL, NULL, '2026-01-01')")
    with database:
        assert align_dates(database)["updated_education"] == 1
    assert database.execute("SELECT issued_at FROM training_notification").fetchone()[0] is None


@pytest.mark.parametrize("kind", ["기본훈련", "학생예비군"])
def test_single_day_training_uses_friday_and_basic_training_venue(database, kind):
    add_record(database, 1, kind=kind, hours=8, status="이수")
    with database:
        align_dates(database)
    record = database.execute("SELECT * FROM education").fetchone()
    assert record["scheduled_date"] == "2026-11-20"
    assert record["training_hours"] == 8
    assert tuple(database.execute("SELECT session_date, credited_hours FROM training_session").fetchone()) == ("2026-11-20", 8)
    assert database.execute("SELECT location FROM training_schedule").fetchone()[0] == "가나다 예비군훈련장"
    saved = list(database.iterdump())
    with database:
        assert align_dates(database) == {"checked_education": 1}
    assert list(database.iterdump()) == saved


def test_completed_operation_training_keeps_two_half_year_sessions_and_splits_shared_units(database):
    for number, unit in ((1, "삼각동대"), (2, "평창동대"), (3, "평창동대")):
        add_record(database, number, kind="작계훈련(전·후반기)", hours=12, status="이수", unit=unit)
    database.execute("INSERT INTO training_schedule VALUES (1, '공유 작계훈련', '작계훈련(전·후반기)',"
                     " 3, 2, 'scheduled', '2026-01-01', '2026-01-01', 1, 0, 0)")
    database.execute("INSERT INTO training_session VALUES (1, 1, 1, '2026-11-18', 12)")
    database.execute("UPDATE education SET schedule_id=1")
    with database:
        report = align_dates(database)
    assert report["created_schedules"] == 1
    rows = database.execute("SELECT e.id, e.training_hours, e.schedule_id, s.location FROM education e "
                            "JOIN training_schedule s ON s.id=e.schedule_id ORDER BY e.id").fetchall()
    assert rows[0]["schedule_id"] != rows[1]["schedule_id"]
    assert rows[1]["schedule_id"] == rows[2]["schedule_id"]
    assert [row["location"] for row in rows] == ["삼각동대 및 관할 작계지역", "평창동대 및 관할 작계지역", "평창동대 및 관할 작계지역"]
    assert [row["training_hours"] for row in rows] == [12, 12, 12]
    for schedule_id in {row["schedule_id"] for row in rows}:
        assert [tuple(row) for row in database.execute("SELECT session_date, credited_hours FROM training_session "
                                                     "WHERE schedule_id=? ORDER BY day_number", (schedule_id,))] == [
            ("2026-03-09", 6), ("2026-09-14", 6),
        ]
    saved = list(database.iterdump())
    with database:
        assert align_dates(database) == {"checked_education": 3}
    assert list(database.iterdump()) == saved


def test_different_training_kinds_do_not_overlap_at_the_same_venue(database):
    for number, kind, branch in (
        (1, "동원훈련Ⅰ형", "육군"), (2, "동원훈련Ⅱ형", "공군"),
        (3, "동원훈련Ⅱ형", "육군"), (4, "기본훈련", "육군"), (5, "학생예비군", "육군"),
        (6, "작계훈련(전·후반기)", "육군"), (7, "동원훈련Ⅰ형", "육군"),
    ):
        add_record(database, number, kind=kind, branch=branch)
    with database:
        align_dates(database)
    conflicts = database.execute("""
        SELECT s.location, t.session_date,
               count(DISTINCT CASE WHEN s.training_type='학생예비군' THEN '기본훈련'
                              ELSE s.training_type END) AS kinds
        FROM training_schedule s JOIN training_session t ON t.schedule_id=s.id
        GROUP BY s.location, t.session_date HAVING kinds > 1
    """).fetchall()
    assert conflicts == []  # Student-reservist training is a basic-training case.
    first = database.execute("SELECT schedule_id FROM education WHERE id=1").fetchone()[0]
    same_kind = database.execute("SELECT schedule_id FROM education WHERE id=7").fetchone()[0]
    assert first == same_kind  # Sharing by the same kind is permitted.


@pytest.mark.parametrize("conflict", ["person", "venue"])
def test_overlap_verification_rolls_back_the_whole_update(database, monkeypatch, conflict):
    add_record(database, 1, kind="동원훈련Ⅰ형")
    add_record(database, 2, kind="동원훈련Ⅱ형")
    if conflict == "person":
        database.execute("UPDATE education SET person_id='TEST-0001' WHERE id=2")
        message = "person has overlapping"
    else:
        monkeypatch.setattr("align_demo_training_dates.demo_training_location", lambda *args: "같은 훈련장")
        message = "Different demo training kinds"
    database.commit()
    saved = list(database.iterdump())
    with pytest.raises(ValueError, match=message):
        with database:
            database.execute("BEGIN IMMEDIATE")
            align_dates(database)
    assert list(database.iterdump()) == saved


@pytest.mark.parametrize("day,expected", [
    (date(2027, 1, 1), date(2027, 1, 4)),
    (date(2026, 12, 31), date(2026, 12, 28)),
])
def test_calendar_year_boundaries_keep_training_in_its_original_year(day, expected):
    sessions = demo_training_sessions(day, "동원훈련Ⅱ형", 32)
    assert sessions[0][0] == expected
    assert all(value.year == day.year for value, _ in sessions)
    assert [value for value, _ in sessions] == [expected + timedelta(days=index) for index in range(4)]


def test_default_cli_preview_does_not_write_source_database(database, tmp_path, monkeypatch, capsys):
    add_record(database, 1)
    database.commit()
    path = tmp_path / "demo.db"
    with sqlite3.connect(path) as target:
        database.backup(target)
    before = path.read_bytes()
    monkeypatch.setattr("sys.argv", ["align_demo_training_dates.py", "--db", str(path)])
    main()
    assert '"updated_education": 1' in capsys.readouterr().out
    assert path.read_bytes() == before
    assert not (tmp_path / "db_backups").exists()
