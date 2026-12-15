from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3

from sqlalchemy.engine import Connection

from .digital import build_digital, merge_digital, validate_content
from user.app.database_setup import SCHEMA_VERSION, mark_prepared, open_store, startup_mode, validate_tables


KST = timezone(timedelta(hours=9))
SCHEMA = '''
    CREATE TABLE IF NOT EXISTS worklog_day (
        date TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        notes TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS worklog_event (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT NOT NULL REFERENCES worklog_day(date),
        occurred_at TEXT NOT NULL,
        category TEXT NOT NULL,
        action TEXT NOT NULL,
        summary TEXT NOT NULL,
        actor TEXT NOT NULL,
        people_json TEXT NOT NULL,
        details_json TEXT NOT NULL,
        dedupe_key TEXT UNIQUE
    );
    CREATE INDEX IF NOT EXISTS worklog_event_date ON worklog_event(date, id);
    CREATE TABLE IF NOT EXISTS worklog_revision (
        date TEXT NOT NULL REFERENCES worklog_day(date),
        revision INTEGER NOT NULL,
        confirmed_at TEXT NOT NULL,
        confirmed_by TEXT NOT NULL,
        event_count INTEGER NOT NULL,
        last_event_id INTEGER NOT NULL,
        snapshot_json TEXT NOT NULL,
        pdf BLOB NOT NULL,
        PRIMARY KEY(date, revision)
    );
'''
DAY_COLUMNS = {
    'version': 'INTEGER NOT NULL DEFAULT 0',
    'saved_version': 'INTEGER NOT NULL DEFAULT 0',
    'digital_json': 'TEXT',
    'baseline_json': 'TEXT',
    'population_json': 'TEXT',
    'population_captured_at': 'TEXT',
    'approved_revision': 'INTEGER',
    'approved_at': 'TEXT',
    'approved_by': 'TEXT',
}
REQUIRED_COLUMNS = {
    'worklog_day': {'date', 'created_at', 'notes', *DAY_COLUMNS},
    'worklog_event': {'id', 'date', 'occurred_at', 'category', 'action', 'summary',
                      'actor', 'people_json', 'details_json', 'dedupe_key'},
    'worklog_revision': {'date', 'revision', 'confirmed_at', 'confirmed_by',
                        'event_count', 'last_event_id', 'snapshot_json', 'pdf'},
}


def initialize_schema(db) -> None:
    """Prepare storage structure without creating a daily record or changing history."""
    db.executescript(SCHEMA)
    columns = {row[1] for row in db.execute('PRAGMA table_info(worklog_day)')}
    if not set(DAY_COLUMNS) <= columns:
        db.execute('BEGIN IMMEDIATE')
        columns = {row[1] for row in db.execute('PRAGMA table_info(worklog_day)')}
        for name, declaration in DAY_COLUMNS.items():
            if name not in columns:
                db.execute(f'ALTER TABLE worklog_day ADD COLUMN {name} {declaration}')
        db.commit()
    mark_prepared(db)


def validate_schema(db) -> None:
    # Archives created before version stamps are reusable when already complete.
    if db.execute('PRAGMA user_version').fetchone()[0] not in {0, SCHEMA_VERSION}:
        raise RuntimeError('업무일지 DB 구조 버전이 실행 파일과 맞지 않습니다.')
    validate_tables(db, REQUIRED_COLUMNS, check_version=False)
    indexes = {row[1] for row in db.execute('PRAGMA index_list(worklog_event)')}
    if 'worklog_event_date' not in indexes:
        raise RuntimeError('업무일지 DB 구조 준비가 필요합니다: worklog_event_date')


def db_path() -> Path:
    override = os.environ.get('WORKLOG_DB_PATH')
    if override:
        return Path(override)
    from user.app.database import main_db_path
    return main_db_path()


class ChangedWorkLog(Exception):
    pass


class LockedWorkLog(ChangedWorkLog):
    pass


def now() -> datetime:
    return datetime.now(KST)


def today() -> str:
    return now().date().isoformat()


def _timestamp(value: datetime | str | None = None) -> str:
    value = datetime.fromisoformat(value) if isinstance(value, str) else value or now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(KST).isoformat()


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True)


def _decoded(value: str | None):
    return json.loads(value) if value is not None else None


@contextmanager
def _connection():
    path = db_path()
    db = open_store(path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys = ON')
        if startup_mode() == 'validate':
            validate_schema(db)
        else:
            initialize_schema(db)
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _ensure_day(db: sqlite3.Connection, day: str) -> None:
    date.fromisoformat(day)
    db.execute('INSERT OR IGNORE INTO worklog_day(date, created_at) VALUES (?, ?)', (day, _timestamp()))


def initialize() -> None:
    with _connection() as db:
        _ensure_day(db, today())


def _event(row: sqlite3.Row) -> dict:
    result = dict(row)
    result['people'] = json.loads(result.pop('people_json'))
    result['details'] = json.loads(result.pop('details_json'))
    result.pop('dedupe_key')
    return result


@contextmanager
def _read_worklog(business: Connection):
    """Share the request's DB unless a separate desktop archive is configured."""
    override = os.environ.get('WORKLOG_DB_PATH')
    source = business.engine.url.database
    if not override or (source and Path(override).resolve() == Path(source).resolve()):
        yield business.connection.driver_connection
        return
    path = Path(override)
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        yield db


def recorded_transfers(business: Connection, day: date) -> tuple[set[str], set[str]]:
    """Direct roster transfers and explicit departures, by actual Korean occurrence day."""
    incoming, outgoing = set(), set()
    with _read_worklog(business) as db:
        if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='worklog_event'").fetchone():
            return incoming, outgoing
        # A post-approval event is filed under a later day, retaining its original timestamp.
        rows = db.execute('''
            SELECT category, people_json, details_json FROM worklog_event
            WHERE date >= :day AND substr(occurred_at, 1, 10) = :day
              AND (action = 'personnel.create' OR (category = 'transfer_out' AND action = 'transfer_out.confirm'))
        ''', {'day': day.isoformat()})
        for category, people, details in rows:
            if category == 'transfer_out':
                target = outgoing
            elif any(item.get('항목') == '등록 구분' and item.get('이후') == '예비군 전입'
                     for item in json.loads(details).get('변경 항목', [])):
                target = incoming
            else:
                continue
            target.update(person['military_number'] for person in json.loads(people)
                          if person.get('military_number'))
    return incoming, outgoing


def append_event(*, category: str, action: str, summary: str, actor: str,
                 people: list[dict], details: dict, occurred_at: datetime | str | None = None,
                 dedupe_key: str | None = None) -> dict:
    stamp = _timestamp(occurred_at)
    day = stamp[:10]
    with _connection() as db:
        db.execute('BEGIN IMMEDIATE')
        if dedupe_key:
            previous = db.execute('SELECT * FROM worklog_event WHERE dedupe_key = ?', (dedupe_key,)).fetchone()
            if previous:
                return _event(previous)
        while True:
            _ensure_day(db, day)
            row = db.execute('SELECT approved_revision FROM worklog_day WHERE date = ?', (day,)).fetchone()
            if row['approved_revision'] is None:
                break
            day = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        # A closed report never changes. Carry only its report date; the actual
        # occurrence timestamp and original person snapshot remain intact.
        cursor = db.execute('''
            INSERT INTO worklog_event
                (date, occurred_at, category, action, summary, actor, people_json, details_json, dedupe_key)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (day, stamp, category, action, summary, actor, _json(people), _json(details), dedupe_key))
        return _event(db.execute('SELECT * FROM worklog_event WHERE id = ?', (cursor.lastrowid,)).fetchone())


def _auto(row: sqlite3.Row, events: list[dict]) -> dict:
    return build_digital(row['date'], events, _decoded(row['population_json']))


def _snapshot(detail: dict, notes: str, digital: dict) -> dict:
    return {'date': detail['date'], 'events': detail['events'], 'notes': notes,
            'digital': digital, 'population_captured_at': detail['population_captured_at']}


def _detail(db: sqlite3.Connection, day: str) -> dict | None:
    row = db.execute('SELECT * FROM worklog_day WHERE date = ?', (day,)).fetchone()
    if row is None:
        return None
    revisions = [dict(item) for item in db.execute('''
        SELECT revision, confirmed_at, confirmed_by, event_count, last_event_id
        FROM worklog_revision WHERE date = ? ORDER BY revision DESC
    ''', (day,))]
    result = {'date': day, 'version': row['version'], 'revisions': revisions,
              'status': 'approved' if row['approved_revision'] is not None else 'draft',
              'approved_revision': row['approved_revision'], 'approved_at': row['approved_at'],
              'approved_by': row['approved_by'], 'population_captured_at': row['population_captured_at']}
    if row['approved_revision'] is not None:
        closed = db.execute('SELECT snapshot_json, last_event_id FROM worklog_revision WHERE date = ? AND revision = ?',
                            (day, row['approved_revision'])).fetchone()
        if closed is None:
            raise RuntimeError('결재된 업무일지의 저장본을 찾을 수 없습니다.')
        snapshot = json.loads(closed['snapshot_json'])
        return {**result, **snapshot, 'digital': snapshot.get('digital'),
                'last_event_id': closed['last_event_id'], 'has_unconfirmed_changes': False}
    events = [_event(item) for item in db.execute('SELECT * FROM worklog_event WHERE date = ? ORDER BY id', (day,))]
    digital = merge_digital(_decoded(row['digital_json']), _decoded(row['baseline_json']), _auto(row, events))
    result.update({'events': events, 'notes': row['notes'], 'digital': digital,
                   'last_event_id': events[-1]['id'] if events else 0})
    latest = db.execute('SELECT snapshot_json FROM worklog_revision WHERE date = ? ORDER BY revision DESC LIMIT 1', (day,)).fetchone()
    result['has_unconfirmed_changes'] = latest is None or json.loads(latest['snapshot_json']) != _snapshot(result, row['notes'], digital)
    return result


def ensure_today() -> str:
    day = today()
    with _connection() as db:
        _ensure_day(db, day)
    return day


def needs_population(day: str) -> bool:
    if day != today():
        return False
    with _connection() as db:
        return db.execute('SELECT 1 FROM worklog_day WHERE date = ? AND approved_revision IS NULL',
                          (day,)).fetchone() is not None


def get_day(day: str) -> dict | None:
    with _connection() as db:
        return _detail(db, day)


def _counted_categories(previous: dict | None, current: dict) -> dict:
    """A category observed today stays as a verified zero after its last member leaves.

    Removing an automatic row would be indistinguishable from an intentional
    deletion after saving. Keep its identity until the day's report is closed.
    """
    result = dict(current)
    for section, fields in (('resource_status', ('branch', 'rank')), ('unavailable', ('branch', 'status'))):
        rows = {tuple(row[field] for field in fields): dict(row) for row in current.get(section, [])}
        for row in (previous or {}).get(section, []):
            key = tuple(row[field] for field in fields)
            if key not in rows:
                rows[key] = {field: row[field] for field in fields} | {'count': 0}
        result[section] = [rows[key] for key in sorted(rows)]
    return result


def sync_population(day: str, population: dict) -> None:
    """Snapshot current counts only for the open current date, never for history."""
    with _connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT approved_revision, population_json FROM worklog_day WHERE date = ?', (day,)).fetchone()
        if row is None:
            return
        if day == today() and row['approved_revision'] is None:
            encoded = _json(_counted_categories(_decoded(row['population_json']), population))
            if row['population_json'] != encoded:
                db.execute('''UPDATE worklog_day SET population_json = ?, population_captured_at = ?,
                              version = version + 1 WHERE date = ?''', (encoded, _timestamp(), day))


def list_days() -> list[dict]:
    with _connection() as db:
        _ensure_day(db, today())
        rows = db.execute('''
            SELECT d.date, d.version, d.saved_version, d.digital_json IS NOT NULL AS has_digital,
                d.approved_revision, d.approved_at, d.approved_by,
                COUNT(e.id) AS event_count, COALESCE(MAX(e.id), 0) AS last_event_id,
                COALESCE(r.revision, 0) AS revision, r.confirmed_at, r.last_event_id AS confirmed_event_id
            FROM worklog_day d
            LEFT JOIN worklog_revision r ON r.date=d.date AND r.revision=(
                SELECT MAX(revision) FROM worklog_revision WHERE date=d.date
            )
            LEFT JOIN worklog_event e ON e.date=d.date
            GROUP BY d.date ORDER BY d.date DESC
        ''')
        result = []
        for row in rows:
            item = dict(row)
            approved = row['approved_revision'] is not None
            item['status'] = 'approved' if approved else 'draft'
            item['has_unconfirmed_changes'] = not approved and (
                not row['has_digital'] or row['saved_version'] != row['version']
                or row['confirmed_event_id'] != row['last_event_id'])
            for key in ('saved_version', 'has_digital', 'confirmed_event_id'):
                item.pop(key)
            result.append(item)
        return result


def _check_expected(detail: dict, expected_event_id: int, expected_version: int | None) -> None:
    if expected_version is not None and detail['version'] != expected_version:
        raise ChangedWorkLog('다른 화면이나 자동 자료에서 업무일지가 변경되었습니다. 새로고침한 뒤 다시 확인하세요.')
    if detail['last_event_id'] != expected_event_id:
        raise ChangedWorkLog('새 업무가 추가되었습니다. 목록을 새로고침한 뒤 다시 확인하세요.')


def preview(day: str, *, notes: str, expected_event_id: int,
            digital: dict | None = None, expected_version: int | None = None) -> bytes:
    from .pdf import render_pdf

    detail = get_day(day)
    if detail is None:
        raise KeyError(day)
    _check_expected(detail, expected_event_id, expected_version)
    content = digital if digital is not None else detail['digital']
    if content is not None:
        content = validate_content(content)
    if detail['status'] == 'approved':
        if notes != detail['notes'] or content != detail['digital']:
            raise LockedWorkLog('결재 완료된 업무일지는 수정할 수 없습니다.')
        return get_pdf(day, detail['approved_revision'])
    return render_pdf(_snapshot(detail, notes, content), revision=0, confirmed_by='', preview=True)


def _baseline(previous: dict | None, current: dict) -> dict:
    """Keep disappeared source IDs so a deleted auto row cannot return later."""
    if not previous:
        return current
    old = {section['key']: section for section in previous['sections']}
    return {**current, 'sections': [{**section, 'rows': [*section['rows'], *[
        row for row in old.get(section['key'], {}).get('rows', [])
        if row['id'] not in {item['id'] for item in section['rows']}
    ]]} for section in current['sections']]}


def confirm(day: str, *, notes: str, expected_event_id: int, actor: str,
            digital: dict | None = None, expected_version: int | None = None) -> dict:
    from .pdf import render_pdf

    with _connection() as db:
        db.execute('BEGIN IMMEDIATE')
        detail = _detail(db, day)
        if detail is None:
            raise KeyError(day)
        if detail['status'] == 'approved':
            raise LockedWorkLog('결재 완료된 업무일지는 수정할 수 없습니다.')
        _check_expected(detail, expected_event_id, expected_version)
        content = validate_content(digital if digital is not None else detail['digital'])
        snapshot = _snapshot(detail, notes, content)
        latest = db.execute('SELECT revision, snapshot_json FROM worklog_revision WHERE date = ? ORDER BY revision DESC LIMIT 1', (day,)).fetchone()
        if latest is not None and json.loads(latest['snapshot_json']) == snapshot:
            return detail
        revision = latest['revision'] + 1 if latest else 1
        confirmed_at = _timestamp()
        pdf = render_pdf(snapshot, revision=revision, confirmed_by=actor)
        db.execute('''INSERT INTO worklog_revision
            (date, revision, confirmed_at, confirmed_by, event_count, last_event_id, snapshot_json, pdf)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
            (day, revision, confirmed_at, actor, len(detail['events']), expected_event_id, _json(snapshot), pdf))
        row = db.execute('SELECT * FROM worklog_day WHERE date = ?', (day,)).fetchone()
        baseline = _baseline(_decoded(row['baseline_json']), _auto(row, detail['events']))
        db.execute('''UPDATE worklog_day SET notes = ?, digital_json = ?, baseline_json = ?,
                      version = version + 1, saved_version = version + 1 WHERE date = ?''',
                   (notes, _json(content), _json(baseline), day))
        return _detail(db, day)


def approve(day: str, *, expected_event_id: int, expected_version: int, actor: str) -> dict:
    with _connection() as db:
        db.execute('BEGIN IMMEDIATE')
        detail = _detail(db, day)
        if detail is None:
            raise KeyError(day)
        _check_expected(detail, expected_event_id, expected_version)
        if detail['status'] == 'approved':
            return detail
        if day > today():
            raise ChangedWorkLog('미래 날짜의 업무일지는 해당 날짜가 된 뒤 결재하세요.')
        if not detail['revisions'] or detail['has_unconfirmed_changes']:
            raise ChangedWorkLog('최신 디지털 기록과 PDF를 먼저 저장한 뒤 결재하세요.')
        revision = detail['revisions'][0]['revision']
        db.execute('''UPDATE worklog_day SET approved_revision = ?, approved_at = ?, approved_by = ?,
                      version = version + 1 WHERE date = ?''', (revision, _timestamp(), actor, day))
        return _detail(db, day)


def get_revision(day: str, revision: int) -> dict | None:
    with _connection() as db:
        row = db.execute('''SELECT r.snapshot_json, r.confirmed_at, r.confirmed_by, r.event_count, r.last_event_id,
                                   d.approved_revision, d.approved_at, d.approved_by
                            FROM worklog_revision r JOIN worklog_day d ON d.date=r.date
                            WHERE r.date = ? AND r.revision = ?''', (day, revision)).fetchone()
        if row is None:
            return None
        snapshot = json.loads(row['snapshot_json'])
        return {**snapshot, 'digital': snapshot.get('digital'), 'revision': revision,
                'confirmed_at': row['confirmed_at'], 'confirmed_by': row['confirmed_by'],
                'event_count': row['event_count'], 'last_event_id': row['last_event_id'],
                'status': 'approved' if row['approved_revision'] == revision else 'draft',
                'approved_at': row['approved_at'] if row['approved_revision'] == revision else None,
                'approved_by': row['approved_by'] if row['approved_revision'] == revision else None}


def get_pdf(day: str, revision: int) -> bytes | None:
    with _connection() as db:
        row = db.execute('SELECT pdf FROM worklog_revision WHERE date = ? AND revision = ?', (day, revision)).fetchone()
        return bytes(row['pdf']) if row else None
