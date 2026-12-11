"""Build-time preparation and packaged startup cannot silently rewrite DB structure."""

import asyncio
from contextlib import closing
import sqlite3

import pytest
from sqlalchemy import create_engine

from classifier_agent import submissions
from user.app.database_setup import (
    SCHEMA_VERSION, prepare_database, prepare_worklog_archive, validate_database,
)
from user.app.worklog import repository


@pytest.fixture
def prepared(tmp_path):
    path = tmp_path / 'business.sqlite3'
    with closing(sqlite3.connect(path)):
        pass
    prepare_database(path, seed_examples=False)
    return path


def test_preparation_includes_all_stores_without_creating_daily_records(prepared):
    with closing(sqlite3.connect(prepared)) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert db.execute('SELECT count(*) FROM submissions').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM worklog_day').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM person').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM training_status_policy').fetchone()[0] > 0


def test_validation_repeatedly_preserves_prepared_database_bytes(prepared):
    before = prepared.read_bytes()
    engine = create_engine(f'sqlite:///{prepared}')
    try:
        validate_database(engine)
        validate_database(engine)
    finally:
        engine.dispose()
    assert prepared.read_bytes() == before


@pytest.mark.parametrize('damage', ['version', 'column', 'policy'])
def test_validation_rejects_incompatible_data_without_repair(prepared, damage):
    with sqlite3.connect(prepared) as db:
        if damage == 'version':
            db.execute(f'PRAGMA user_version = {SCHEMA_VERSION + 1}')
        elif damage == 'column':
            db.execute('ALTER TABLE person DROP COLUMN response_time')
        else:
            db.execute("DELETE FROM training_status_policy WHERE status_key = 'completed'")
    before = prepared.read_bytes()
    engine = create_engine(f'sqlite:///{prepared}')
    try:
        with pytest.raises(RuntimeError):
            validate_database(engine)
    finally:
        engine.dispose()
    assert prepared.read_bytes() == before


def test_missing_prepared_databases_are_never_created(tmp_path, monkeypatch):
    monkeypatch.setenv('DB_STARTUP_MODE', 'validate')
    path = tmp_path / 'missing.sqlite3'
    engine = create_engine(f'sqlite:///{path}')
    try:
        with pytest.raises(RuntimeError, match='준비된 DB가 없습니다'):
            validate_database(engine)
    finally:
        engine.dispose()
    for store, variable in ((repository, 'WORKLOG_DB_PATH'), (submissions, 'CLASSIFIER_DB_PATH')):
        monkeypatch.setenv(variable, str(path))
        with pytest.raises(RuntimeError, match='준비된 DB를 열 수 없습니다'):
            if store is repository:
                store.get_day('2026-12-11')
            else:
                store.list_all()
    assert not path.exists()


def test_prepared_stores_allow_business_writes_without_ddl(prepared, monkeypatch):
    monkeypatch.setenv('DB_STARTUP_MODE', 'validate')
    monkeypatch.setenv('WORKLOG_DB_PATH', str(prepared))
    monkeypatch.setenv('CLASSIFIER_DB_PATH', str(prepared))
    statements = []
    for module in (repository, submissions):
        open_store = module.open_store

        def traced(path, *, timeout, original=open_store):
            db = original(path, timeout=timeout)
            db.set_trace_callback(statements.append)
            return db

        monkeypatch.setattr(module, 'open_store', traced)
    submissions.save({'id': 'new', 'filename': 'submitted.pdf'})
    assert submissions.get('new')['filename'] == 'submitted.pdf'
    event = repository.append_event(category='review', action='save', summary='업무 처리',
                                    actor='담당자', people=[], details={})
    assert repository.get_day(event['date'])['events'][0]['summary'] == '업무 처리'
    assert not any(sql.lstrip().upper().startswith(('CREATE ', 'ALTER ', 'DROP ')) for sql in statements)


def test_existing_unversioned_complete_archive_is_read_without_mutation(tmp_path, monkeypatch):
    path = tmp_path / 'old-archive.sqlite3'
    prepare_worklog_archive(path)
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA user_version = 0')
        db.execute("INSERT INTO worklog_day(date, created_at, notes) VALUES ('2026-12-10', 'saved', '보존')")
    before = path.read_bytes()
    monkeypatch.setenv('DB_STARTUP_MODE', 'validate')
    monkeypatch.setenv('WORKLOG_DB_PATH', str(path))
    assert repository.get_day('2026-12-10')['notes'] == '보존'
    assert path.read_bytes() == before


def test_incomplete_existing_archive_is_not_upgraded(tmp_path, monkeypatch):
    path = tmp_path / 'old-archive.sqlite3'
    prepare_worklog_archive(path)
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE worklog_day DROP COLUMN population_captured_at')
        db.execute('PRAGMA user_version = 0')
    before = path.read_bytes()
    monkeypatch.setenv('DB_STARTUP_MODE', 'validate')
    monkeypatch.setenv('WORKLOG_DB_PATH', str(path))
    with pytest.raises(RuntimeError, match='population_captured_at'):
        repository.get_day('2026-12-11')
    assert path.read_bytes() == before


@pytest.mark.parametrize('mode', [None, 'initialize', 'validate', 'invalid'])
def test_server_default_initializes_but_exe_only_validates(monkeypatch, mode):
    from user.app import main

    if mode is None:
        monkeypatch.delenv('DB_STARTUP_MODE', raising=False)
    else:
        monkeypatch.setenv('DB_STARTUP_MODE', mode)
    monkeypatch.delenv('DB_REPAIR_LEGACY_DATA', raising=False)
    calls = []
    monkeypatch.setattr(main, 'init_db', lambda **kw: calls.append(('init', kw)))
    monkeypatch.setattr(main, 'seed_initial_examples', lambda bind: calls.append(('seed', None)))
    monkeypatch.setattr(main, 'validate_database', lambda bind: calls.append(('validate', None)))
    for name in ('ensure_today', 'start_analysis_service', 'stop_analysis_service',
                 'initialize_prediction_cache', 'initialize_attendance_cache', '_reconcile_due_training_records'):
        monkeypatch.setattr(main, name, lambda: None)
    monkeypatch.setattr(main.rag_server, 'start_loading', lambda: None)
    monkeypatch.setattr(main.copilot_llm, 'warm_up', lambda: None)

    async def launch():
        await main.startup()
        await main.shutdown()

    if mode == 'invalid':
        with pytest.raises(RuntimeError, match='DB_STARTUP_MODE'):
            asyncio.run(launch())
        assert calls == []
    else:
        asyncio.run(launch())
        assert calls == ([('validate', None)] if mode == 'validate'
                         else [('init', {'repair_legacy_data': True}), ('seed', None)])
