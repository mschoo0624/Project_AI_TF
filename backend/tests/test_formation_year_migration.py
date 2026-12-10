import sqlite3
from hashlib import sha256

from migrate_formation_year_bands import inspect_database
from user.app.services.formation_year import formation_year_band


def test_year_band_and_read_only_migration_report(tmp_path):
    path = tmp_path / "formation.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE squad (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE person (
                military_number TEXT PRIMARY KEY, name TEXT, rank TEXT, branch TEXT,
                position TEXT, service_year INTEGER, squad_id INTEGER
            );
            INSERT INTO squad VALUES (1, '혼합 분대'), (2, '7년차 분대');
            INSERT INTO person VALUES
                ('A', '1년차', '병장', '육군', '소총수', 1, 1),
                ('B', '5년차', '중사', '육군', '소총수', 5, 1),
                ('C', '6년차', '대위', '육군', '소총수', 6, 1),
                ('D', '7년차', '병장', '육군', '소총수', 7, 2),
                ('E', '9년차', '대위', '육군', '소총수', 9, 2);
        """)
    before = sha256(path.read_bytes()).digest()

    report = inspect_database(path)

    assert [person["military_number"] for person in report["assigned_7_plus"]] == ["D", "E"]
    assert len(report["mixed_band_squads"]) == 1
    assert [person["military_number"] for person in report["mixed_band_squads"][0]["members"]] == ["A", "B", "C"]
    assert {(item["rank"], item["service_year"], item["training_type"], item["hours"])
            for item in report["cadre_training_after_designation"]} == {
        ("중사", 5, "동원훈련Ⅰ형", 28),
        ("대위", 6, "동원훈련Ⅰ형", 28),
    }
    assert sha256(path.read_bytes()).digest() == before
    assert formation_year_band(4, "병장") == "1~4년차"
    assert formation_year_band(5, "중사") == "5~6년차"
    assert formation_year_band(7, "대위") == "7~8년차"
    assert formation_year_band(8, "병장") == "7~8년차"
    assert formation_year_band(9, "대위") is None
    assert formation_year_band(None, "병장") is None
