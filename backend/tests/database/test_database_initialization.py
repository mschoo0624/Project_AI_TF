"""Prepared databases retain business data while receiving required schema upgrades."""
from datetime import date

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from user.app import database, models  # noqa: F401
from user.app.models.assignment import Assignment
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.models.training_schedule import TrainingSchedule


@pytest.fixture
def engine(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'initialization.sqlite3'}")
    database.Base.metadata.create_all(engine)
    monkeypatch.setattr(database, 'engine', engine)
    yield engine
    engine.dispose()


def prepare_business_data(engine, hierarchy):
    with Session(engine) as db:
        db.add_all(Squad(id=n, name=f'{n}분대') for n in range(1, 21))
        db.flush()
        db.add_all([
            Person(military_number='TEST-0001', name='빈정보', branch='육군', rank='병장',
                   service_year=None, position=None, squad_id=1),
            Person(military_number='custom-person', name='유지정보', branch='해군', rank='하사',
                   service_year=4, position='사용자 직책', squad_id=1),
        ])
        db.flush()
        for number in ('TEST-0001', 'custom-person'):
            db.add(Assignment(person_id=number, squad_id=1, assigned_date=date(2026, 1, 2)))
        if hierarchy != 'empty':
            root = OrganizationNode(kind='root', name='편제' if hierarchy == 'legacy' else '사용자 동대',
                                    planned_strength=77)
            db.add(root)
            db.flush()
            for n in range(1, 21):
                db.add(OrganizationNode(kind='squad', name=f'{n}분대', parent_id=root.id,
                                        squad_id=n, planned_strength=None))
        db.commit()
    with engine.begin() as connection:
        # Older audit tables allowed absent timestamps.
        connection.execute(text('ALTER TABLE audit_log DROP COLUMN created_at'))
        connection.execute(text('ALTER TABLE audit_log ADD COLUMN created_at DATETIME'))
        connection.execute(text("INSERT INTO audit_log (action, actor_label, created_at) VALUES ('keep', 'tester', NULL)"))


def rows(engine, table):
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(f'SELECT * FROM {table} ORDER BY 1'))]


@pytest.mark.parametrize('hierarchy', ['legacy', 'empty', 'custom'])
def test_prepared_mode_preserves_personnel_assignments_hierarchy_and_audit(engine, hierarchy):
    prepare_business_data(engine, hierarchy)
    tables = ('person', 'assignment', 'organization_node', 'squad', 'audit_log', 'prosecution_unit_settings')
    before = {table: rows(engine, table) for table in tables}

    database.init_db(repair_legacy_data=False)

    assert {table: rows(engine, table) for table in tables} == before
    with engine.connect() as connection:
        assert connection.execute(text('PRAGMA foreign_key_check')).fetchall() == []
    all_tables = inspect(engine).get_table_names()
    first = {table: rows(engine, table) for table in all_tables}
    database.init_db(repair_legacy_data=False)
    assert {table: rows(engine, table) for table in all_tables} == first


def test_default_mode_keeps_legacy_repairs_and_initial_unit_settings(engine):
    prepare_business_data(engine, 'legacy')

    database.init_db()

    with Session(engine) as db:
        empty = db.get(Person, 'TEST-0001')
        custom = db.get(Person, 'custom-person')
        assert (empty.service_year, empty.position, empty.squad_id) == (1, '보충', None)
        assert (custom.service_year, custom.position, custom.squad_id) == (4, '사용자 직책', None)
    with engine.connect() as connection:
        assert connection.execute(text('SELECT count(*) FROM assignment')).scalar_one() == 0
        assert connection.execute(text('SELECT count(*) FROM squad')).scalar_one() == 12
        assert connection.execute(text("SELECT name FROM organization_node WHERE kind='root'")).scalar_one() == '온빛누리동대'
        assert connection.execute(text("SELECT commander FROM prosecution_unit_settings WHERE unit_code='1234'")).scalar_one() == '김민준'
        assert connection.execute(text('SELECT created_at FROM audit_log')).scalar_one() is not None


@pytest.mark.parametrize('repair', [True, False])
def test_default_unit_rename_keeps_assignments_and_only_updates_matching_names(engine, repair):
    prepare_business_data(engine, 'custom')
    with Session(engine) as db:
        root = db.query(OrganizationNode).filter_by(kind='root').one()
        root.name = '삼각동대'
        db.get(Person, 'TEST-0001').unit = '삼각동대'
        db.get(Person, 'custom-person').unit = '기타동대'
        for place in ('삼각동대 및 관할 작계지역', '삼각동대 인근 별도 장소'):
            db.add(TrainingSchedule(title='작계', location=place, training_type='작계훈련',
                                    training_round=1, service_year=5))
        db.commit()
        root_id = root.id
    assignments = rows(engine, 'assignment')

    for _ in range(2):
        database.init_db(repair_legacy_data=repair)
        with Session(engine) as db:
            assert db.get(OrganizationNode, root_id).name == '온빛누리동대'
            assert db.get(Person, 'TEST-0001').unit == '온빛누리동대'
            assert db.get(Person, 'custom-person').unit == '기타동대'
            assert db.scalars(text('SELECT location FROM training_schedule ORDER BY id')).all() == [
                '온빛누리동대 및 관할 작계지역', '삼각동대 인근 별도 장소',
            ]
        assert rows(engine, 'assignment') == assignments


def test_prepared_mode_migrates_missing_columns_and_legacy_test_marker(engine):
    prepare_business_data(engine, 'custom')
    fields = ('callup_unit', 'assembly_time', 'response_time', 'address', 'is_test_data')
    with engine.begin() as connection:
        for field in fields:
            connection.execute(text(f'ALTER TABLE person DROP COLUMN {field}'))
        columns = ', '.join(column['name'] for column in inspect(connection).get_columns('person'))
        before = connection.execute(text(f'SELECT {columns} FROM person ORDER BY military_number')).fetchall()

    database.init_db(repair_legacy_data=False)

    with engine.connect() as connection:
        assert connection.execute(text(f'SELECT {columns} FROM person ORDER BY military_number')).fetchall() == before
        assert set(fields) <= {column['name'] for column in inspect(connection).get_columns('person')}
        assert connection.execute(text('SELECT military_number, is_test_data FROM person ORDER BY military_number')).fetchall() == [
            ('TEST-0001', 1), ('custom-person', 0),
        ]
        assert connection.execute(text('SELECT callup_unit, assembly_time, response_time, address FROM person')).fetchall() == [
            (None, None, None, None), (None, None, None, None),
        ]


def test_prepared_mode_adds_required_policies_without_overwriting_existing_values(engine):
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO training_status_policy
                (status_key, counts_hours, credits_hours, advances_round, confirmed_absence, enabled, prosecution_kind)
            VALUES ('completed', 0, 1, 0, 0, 0, 'custom')
        """))

    database.init_db(repair_legacy_data=False)

    with engine.connect() as connection:
        assert connection.execute(text("SELECT counts_hours, credits_hours, enabled, prosecution_kind FROM training_status_policy WHERE status_key='completed'")).one() == (0, 1, 0, 'custom')
        assert connection.execute(text("SELECT confirmed_absence, advances_round FROM training_status_policy WHERE status_key='무단불참'")).one() == (1, 1)
        assert connection.execute(text('SELECT count(*) FROM prosecution_unit_settings')).scalar_one() == 0
        assert connection.execute(text('SELECT count(*) FROM organization_node')).scalar_one() == 0


def test_developer_restart_preserves_unknown_fixture_fields(engine):
    with Session(engine) as db:
        db.add(Person(military_number='DEMO-UNKNOWN', name='예시', is_test_data=True,
                      service_year=None, position=None))
        db.commit()
    database.init_db()
    database.init_db()
    with Session(engine) as db:
        example = db.get(Person, 'DEMO-UNKNOWN')
        assert example.service_year is None and example.position is None
