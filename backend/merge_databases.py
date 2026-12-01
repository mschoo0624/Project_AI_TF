"""One-time merge of the old separate SQLite files into the main business DB.

Sources: worklogs.sqlite3, classifier_agent/data/submissions.sqlite3 and
unit_schedules.db (부대 일정). Missing files are skipped.

Run from backend/ with the API server stopped:
    python merge_databases.py

The main DB and every source are backed up to db_backups/<timestamp>/ first. Rows are copied
with their original keys; re-running is safe (already-copied rows are skipped)
and the transaction is rolled back if any source row differs in the target.
The old files are left untouched; delete them once you have checked the result.
"""

from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from classifier_agent.submissions import SCHEMA as SUBMISSIONS_SCHEMA
from user.app.database import init_db, main_db_path
from user.app.worklog.repository import SCHEMA as WORKLOG_SCHEMA

BACKEND = Path(__file__).resolve().parent
TABLES = {
    'worklog': ('worklog_day', 'worklog_event', 'worklog_revision'),
    'submissions': ('submissions',),
    'unit': ('unit_schedule',),
}


def backup(paths: list[Path], folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=False)
    for path in paths:
        if not path.exists():
            continue
        target = folder / path.name
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as source, \
                closing(sqlite3.connect(target)) as copy:
            source.backup(copy)
            if copy.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError(f'Backup failed integrity check: {target}')
        print(f'backup  {path} -> {target}')


def copy_tables(db: sqlite3.Connection, alias: str, tables: tuple[str, ...]) -> None:
    if alias == 'worklog' and db.execute(f'PRAGMA {alias}.table_info("worklog_day")').fetchall():
        # The server auto-creates an empty row for today; let the source row win.
        db.execute(f'''DELETE FROM main.worklog_day WHERE date IN (SELECT date FROM {alias}.worklog_day)
            AND date NOT IN (SELECT date FROM main.worklog_event)
            AND date NOT IN (SELECT date FROM main.worklog_revision)''')
    for table in tables:
        columns = [row[1] for row in db.execute(f'PRAGMA {alias}.table_info("{table}")')]
        if not columns:
            print(f'skip    {alias}.{table} (missing)')
            continue
        names = ', '.join(f'"{column}"' for column in columns)
        before = db.execute(f'SELECT COUNT(*) FROM main."{table}"').fetchone()[0]
        db.execute(f'INSERT OR IGNORE INTO main."{table}" ({names}) SELECT {names} FROM {alias}."{table}"')
        missing = db.execute(f'SELECT COUNT(*) FROM (SELECT {names} FROM {alias}."{table}" '
                             f'EXCEPT SELECT {names} FROM main."{table}")').fetchone()[0]
        if missing:
            raise RuntimeError(f'{missing} rows of {table} conflict with existing rows in the main DB')
        source = db.execute(f'SELECT COUNT(*) FROM {alias}."{table}"').fetchone()[0]
        after = db.execute(f'SELECT COUNT(*) FROM main."{table}"').fetchone()[0]
        print(f'copied  {table}: source {source}, main {before} -> {after}')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--worklog', type=Path, default=BACKEND / 'worklogs.sqlite3')
    parser.add_argument('--submissions', type=Path, default=BACKEND / 'classifier_agent/data/submissions.sqlite3')
    parser.add_argument('--unit', type=Path, default=BACKEND / 'unit_schedules.db')
    args = parser.parse_args()
    target = main_db_path()
    sources = {'worklog': args.worklog, 'submissions': args.submissions, 'unit': args.unit}
    backup([target, *sources.values()], BACKEND / 'db_backups' / datetime.now().strftime('%Y%m%d-%H%M%S-%f'))

    init_db()
    with closing(sqlite3.connect(target.resolve().as_uri(), uri=True, timeout=30)) as db:
        db.isolation_level = None
        db.executescript(WORKLOG_SCHEMA + SUBMISSIONS_SCHEMA)
        for alias, path in sources.items():
            if path.exists():
                db.execute('ATTACH DATABASE ? AS ' + alias, (path.resolve().as_uri() + '?mode=ro',))
        db.execute('BEGIN IMMEDIATE')
        try:
            for alias, path in sources.items():
                if path.exists():
                    copy_tables(db, alias, TABLES[alias])
                else:
                    print(f'skip    {path} (not found)')
            for table in (name for names in TABLES.values() for name in names):
                if db.execute(f'PRAGMA main.foreign_key_check("{table}")').fetchall():
                    raise RuntimeError(f'Foreign key check failed for {table} after merge')
            db.execute('COMMIT')
        except Exception:
            db.execute('ROLLBACK')
            raise
    print(f'done    merged into {target}')


if __name__ == '__main__':
    main()
