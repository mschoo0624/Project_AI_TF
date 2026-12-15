"""Prepare deployment databases explicitly; packaged apps only validate them."""

from __future__ import annotations

import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3

from sqlalchemy import create_engine


SCHEMA_VERSION = 1


def startup_mode() -> str:
    mode = os.getenv('DB_STARTUP_MODE', 'initialize')
    if mode not in {'initialize', 'validate'}:
        raise RuntimeError('DB_STARTUP_MODE must be initialize or validate')
    return mode


def open_store(path: Path, *, timeout: int) -> sqlite3.Connection:
    """Prepared mode must not silently create an empty SQLite file."""
    if startup_mode() == 'validate':
        try:
            return sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True, timeout=timeout)
        except sqlite3.OperationalError as error:
            raise RuntimeError(f'준비된 DB를 열 수 없습니다: {path}. 빌드 파일을 확인하세요.') from error
    path.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(path, timeout=timeout)


def mark_prepared(db) -> None:
    db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')


def validate_tables(db, expected: dict[str, set[str]], *, check_version: bool = True) -> None:
    if check_version and db.execute('PRAGMA user_version').fetchone()[0] != SCHEMA_VERSION:
        raise RuntimeError('DB 구조 버전이 실행 파일과 맞지 않습니다. DB 준비 후 다시 빌드하세요.')
    for table, columns in expected.items():
        actual = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
        missing = columns - actual
        if missing:
            raise RuntimeError(f'DB 준비가 필요합니다: {table} ({", ".join(sorted(missing))}). 다시 빌드하세요.')


def prepare_shared_tables(bind) -> None:
    from classifier_agent import submissions
    from user.app.worklog import repository

    with closing(bind.raw_connection()) as db:
        repository.initialize_schema(db)
        submissions.initialize_schema(db)
        mark_prepared(db)
        db.commit()


def validate_database(bind) -> None:
    from user.app import database, models  # noqa: F401
    from classifier_agent import submissions
    from user.app.worklog import repository
    from user.app.services.training_recalculation import DEFAULT_STATUS_POLICIES

    if bind.url.get_backend_name() != 'sqlite':
        raise RuntimeError('Prepared databases must use SQLite')
    filename = bind.url.database
    if filename and filename != ':memory:' and not Path(filename).is_file():
        raise RuntimeError(f'준비된 DB가 없습니다: {filename}. 빌드 파일을 확인하세요.')
    with closing(bind.raw_connection()) as db:
        validate_tables(db, {table.name: set(table.columns.keys())
                             for table in database.Base.metadata.sorted_tables})
        repository.validate_schema(db)
        submissions.validate_schema(db)
        policies = {row[0] for row in db.execute('SELECT status_key FROM training_status_policy')}
        if not set(DEFAULT_STATUS_POLICIES) <= policies:
            raise RuntimeError('필수 훈련 정책이 없는 DB입니다. DB 준비 후 다시 빌드하세요.')
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeError('DB 무결성 검사에 실패했습니다. 빌드 파일을 확인하세요.')


def seed_debug_accounts(bind) -> None:
    """Initialize an empty local debug account table without importing sessions."""
    from user.app.database import DEFAULT_DB_PATH

    if bind.url.get_backend_name() != 'sqlite' or not bind.url.database:
        return
    if Path(bind.url.database).resolve() != DEFAULT_DB_PATH:
        return
    source = DEFAULT_DB_PATH.with_name('project_ai_tf_demo.db')
    if not source.is_file():
        return

    # Serialize the empty-table check with other workers and first-account setup.
    with closing(bind.raw_connection()) as target:
        target.execute('BEGIN IMMEDIATE')
        if target.execute('SELECT 1 FROM app_user LIMIT 1').fetchone():
            target.rollback()
            return
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as demo:
            columns = 'username, password_hash, role, is_active, unit_code, position, service_number'
            target.executemany(
                f'INSERT INTO app_user ({columns}) VALUES (?, ?, ?, ?, ?, ?, ?)',
                demo.execute(f'SELECT {columns} FROM app_user ORDER BY id'),
            )
        target.commit()


def seed_initial_examples(bind, *, classifier_data_dir: Path | None = None,
                          db_profile: str | None = None) -> dict:
    from user.app.database import DEFAULT_DB_PATH
    from user.app.seeds.demo_training_calendar import prepare_demo_training_calendar

    prepare_demo_training_calendar(bind)
    # A packaged snapshot always has the name business.sqlite3, so only the
    # builder can identify its profile. Direct startup uses the actual DB path.
    if db_profile is None:
        filename = bind.url.database
        if (bind.url.get_backend_name() != 'sqlite' or not filename or filename == ':memory:'
                or Path(filename).resolve() != DEFAULT_DB_PATH.with_name('project_ai_tf_demo.db')):
            return {}
    elif db_profile != 'demo':
        return {}

    from user.app.seeds.demo_postponement import seed_demo_applications
    return seed_demo_applications(bind, pdf_dir=classifier_data_dir)


def _restore_missing_example_pdfs(bind, destination: Path) -> None:
    """Recover only missing originals of previously seeded debug submissions."""
    from user.app.seeds.demo_postponement import BACKEND, EXAMPLES, _ensure_pdf
    from user.app.services.classifier_client import validate_submission_id

    examples = {example.key: example for example in EXAMPLES}
    with closing(bind.raw_connection()) as db:
        rows = db.execute("""
            SELECT id, json_extract(payload, '$.example_seed'), json_extract(payload, '$.extraction.document_id')
            FROM submissions WHERE json_extract(payload, '$.example_seed') IS NOT NULL
        """)
        for submission_id, key, digest in rows:
            if key not in examples:
                continue
            validate_submission_id(submission_id)
            filename = f'{submission_id}.pdf'
            if not (BACKEND / 'classifier_agent/data' / filename).is_file():
                _ensure_pdf(destination / filename, examples[key].source_pdf, digest)


def prepare_database(path: Path, *, repair_legacy_data: bool = False,
                     seed_examples: bool = True, classifier_data_dir: Path | None = None,
                     db_profile: str | None = None) -> None:
    from user.app.database import init_db

    path = Path(path).resolve(strict=True)
    bind = create_engine('sqlite:///' + path.as_posix())
    try:
        init_db(bind=bind, repair_legacy_data=repair_legacy_data)
        if seed_examples:
            seed_initial_examples(bind, classifier_data_dir=classifier_data_dir, db_profile=db_profile)
            if db_profile == 'debug' and classifier_data_dir is not None:
                _restore_missing_example_pdfs(bind, classifier_data_dir)
        validate_database(bind)
    finally:
        bind.dispose()


def prepare_worklog_archive(path: Path) -> None:
    from user.app.worklog import repository

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        repository.initialize_schema(db)
        mark_prepared(db)
        db.commit()
        repository.validate_schema(db)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True, type=Path)
    parser.add_argument('--db-profile', choices=('debug', 'demo'))
    parser.add_argument('--worklog-template', required=True, type=Path)
    parser.add_argument('--classifier-data-dir', required=True, type=Path)
    parser.add_argument('--repair-legacy-data', choices=('0', '1'), default='0')
    args = parser.parse_args()
    prepare_database(args.db, db_profile=args.db_profile, repair_legacy_data=args.repair_legacy_data == '1',
                     classifier_data_dir=args.classifier_data_dir)
    prepare_worklog_archive(args.worklog_template)


if __name__ == '__main__':
    main()
