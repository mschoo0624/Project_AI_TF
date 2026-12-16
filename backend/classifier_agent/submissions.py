"""Durable submission storage for the Qwen service, kept in the shared business database."""
from datetime import date, datetime, timedelta, timezone
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3

from user.app.database_setup import mark_prepared, open_store, startup_mode, validate_tables


SCHEMA = 'CREATE TABLE IF NOT EXISTS submissions (id TEXT PRIMARY KEY, payload TEXT NOT NULL);'


def initialize_schema(db) -> None:
    db.execute(SCHEMA)
    mark_prepared(db)


def validate_schema(db) -> None:
    validate_tables(db, {'submissions': {'id', 'payload'}})


SUMMARY_KEYS = (
    'id', 'filename', 'military_number', 'applicant_name', 'application_type',
    'reason_category', 'status', 'note', 'confirmation_requested', 'created_at', 'received_on',
    'decided_at', 'approved_at', 'revoked_at', 'analysis_state', 'analysis_error',
    'analysis_completed_at', 'reanalysis', 'review_revision',
)
SUMMARY_FIELDS = {'document_title': 'document_title', 'issued_on': 'issued_on',
                  'document_number': 'document_number', 'occupation': 'job_title'}


def received_on(item: dict) -> str | None:
    """Use the application receipt date. Older uploads only recorded a UTC timestamp."""
    value = item.get('received_on')
    try:
        if value is not None:
            return value if date.fromisoformat(value).isoformat() == value else None
        uploaded = datetime.fromisoformat(item['created_at'].replace('Z', '+00:00'))
        if uploaded.tzinfo is None:
            uploaded = uploaded.replace(tzinfo=timezone.utc)
        return uploaded.astimezone(timezone(timedelta(hours=9))).date().isoformat()
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return None


def validate_receipt(value: str | None, created_at: str) -> str:
    uploaded = received_on({'created_at': created_at})
    if not uploaded:
        raise ValueError('업로드 일시를 확인하세요.')
    if value is None:
        return uploaded
    if not received_on({'received_on': value}):
        raise ValueError('신청 접수일을 YYYY-MM-DD 형식의 유효한 날짜로 입력하세요.')
    if value > uploaded:
        raise ValueError('신청 접수일은 업로드 날짜보다 늦을 수 없습니다.')
    return value


def root():
    """Folder for the original PDFs; rows live in the business database."""
    path = Path(os.getenv('CLASSIFIER_DATA_DIR', str(Path(__file__).parent/'data')))
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    override = os.getenv('CLASSIFIER_DB_PATH')
    if override:
        return Path(override)
    from user.app.database import main_db_path
    return main_db_path()


@contextmanager
def connect():
    db = open_store(db_path(), timeout=15)
    try:
        with db:
            if startup_mode() == 'validate':
                validate_schema(db)
            else:
                initialize_schema(db)
            yield db
    finally:
        db.close()


def save(item):
    with connect() as db:
        db.execute('INSERT INTO submissions VALUES (?, ?)', (item['id'], json.dumps(item, ensure_ascii=False)))
    return item


def list_all():
    with connect() as db:
        return [json.loads(row[0]) for row in db.execute('SELECT payload FROM submissions ORDER BY rowid DESC')]


def get(id):
    with connect() as db:
        return get_in_transaction(db, id)


def analysis_state(id):
    """Read cancellation state without decoding the stored PDF and model response."""
    with connect() as db:
        row = db.execute(
            "SELECT json_extract(payload, '$.analysis_state'), json_extract(payload, '$.analysis_run') "
            'FROM submissions WHERE id=?', (id,),
        ).fetchone()
    if row is None:
        raise KeyError(id)
    return row[0] or 'completed', row[1]


def unfinished_ids():
    with connect() as db:
        return [row[0] for row in db.execute(
            "SELECT id FROM submissions WHERE json_extract(payload, '$.analysis_state') "
            "IN ('queued', 'analyzing') ORDER BY rowid DESC"
        )]


def get_in_transaction(connection, id):
    """Read using the caller's transaction without creating or committing a schema."""
    try:
        row = connection.execute('SELECT payload FROM submissions WHERE id=?', (id,)).fetchone()
    except sqlite3.OperationalError as exc:
        if 'no such table: submissions' in str(exc):
            raise KeyError(id) from exc
        raise
    if row is None: raise KeyError(id)
    from .decision_history import enrich_legacy
    return enrich_legacy(json.loads(row[0]), connection)


def update(id, mutate):
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        return update_in_transaction(db, id, mutate)


def update_in_transaction(connection, id, mutate):
    """Mutate a row within an existing transaction; never BEGIN or COMMIT here."""
    item = get_in_transaction(connection, id)
    mutate(item)
    connection.execute('UPDATE submissions SET payload=? WHERE id=?', (json.dumps(item, ensure_ascii=False), id))
    return item


def list_summaries():
    paths = [f'$.{key}' for key in SUMMARY_KEYS]
    for field in SUMMARY_FIELDS.values():
        paths.extend((f'$.extraction.fields.{field}.status', f'$.extraction.fields.{field}.value'))
    # SQLite projects only list metadata; Python does not deserialize full PDF/model payloads.
    query = f"SELECT json_extract(payload, {','.join('?' for _ in paths)}) FROM submissions WHERE COALESCE(json_extract(payload, '$.archived'), 0)=0 ORDER BY rowid DESC"
    with connect() as db:
        result = []
        for row in db.execute(query, paths):
            values = json.loads(row[0])
            item = dict(zip(SUMMARY_KEYS, values))
            item['received_on'] = received_on(item)
            for index, name in enumerate(SUMMARY_FIELDS):
                status, value = values[len(SUMMARY_KEYS)+index*2:len(SUMMARY_KEYS)+index*2+2]
                item[name] = value if status == 'observed' else None
            item['analysis_state'] = item['analysis_state'] or 'completed'
            item['review_revision'] = item['review_revision'] or 0
            item['confirmation_requested'] = bool(item['confirmation_requested'])
            item['reanalysis'] = bool(item['reanalysis'])
            result.append(item)
        return result


def now(): return datetime.now(timezone.utc).isoformat()
