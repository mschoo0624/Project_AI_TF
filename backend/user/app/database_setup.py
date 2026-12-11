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


def seed_initial_examples(bind, *, classifier_data_dir: Path | None = None) -> dict:
    from user.app.seeds.demo_postponement import seed_demo_illness_application
    from user.app.seeds.demo_training_calendar import prepare_demo_training_calendar

    prepare_demo_training_calendar(bind)
    return seed_demo_illness_application(bind, pdf_dir=classifier_data_dir)


def prepare_database(path: Path, *, repair_legacy_data: bool = False,
                     seed_examples: bool = True, classifier_data_dir: Path | None = None) -> None:
    from user.app.database import init_db

    path = Path(path).resolve(strict=True)
    bind = create_engine('sqlite:///' + path.as_posix())
    try:
        init_db(bind=bind, repair_legacy_data=repair_legacy_data)
        if seed_examples:
            seed_initial_examples(bind, classifier_data_dir=classifier_data_dir)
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
    parser.add_argument('--worklog-template', required=True, type=Path)
    parser.add_argument('--classifier-data-dir', required=True, type=Path)
    parser.add_argument('--repair-legacy-data', choices=('0', '1'), default='0')
    args = parser.parse_args()
    prepare_database(args.db, repair_legacy_data=args.repair_legacy_data == '1',
                     classifier_data_dir=args.classifier_data_dir)
    prepare_worklog_archive(args.worklog_template)


if __name__ == '__main__':
    main()
