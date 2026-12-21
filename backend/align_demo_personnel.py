"""Back up and locally correct identified demo people without resetting the DB."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime
import json
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

from user.app.seeds.demo_personnel import APPLICATION_PEOPLE, RETIRED_PERSON_NAMES, profile


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def schema(db):
    return {
        row[0]: [column[1] for column in db.execute(f'PRAGMA table_info({quote(row[0])})')]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
    }


def _replace_reference(value, mapping):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            renamed = _replace_reference(key, mapping)
            if renamed in result:
                raise ValueError('JSON 군번 키가 충돌하여 변경을 중단합니다.')
            result[renamed] = item if key == 'extraction' else _replace_reference(item, mapping)
        return result
    if isinstance(value, list):
        return [_replace_reference(item, mapping) for item in value]
    if isinstance(value, str):
        for old, new in mapping.items():
            value = re.sub(r'(?<![A-Za-z0-9_-])' + re.escape(old) + r'(?![A-Za-z0-9_-])', new, value)
    return value


def _delete_dependents(db, tables, person_ids):
    """Follow actual FK dependencies; retain historical worklogs and audit records."""
    rows = {table: {row['_rowid']: dict(row) for row in db.execute(
        f'SELECT rowid AS _rowid, * FROM {quote(table)}')} for table in tables}
    removed = {table: set() for table in tables}
    removed['person'] = {key for key, row in rows['person'].items() if row['military_number'] in person_ids}
    for table, field in (('travel_log', 'person_id'), ('transfer_intake', 'military_number')):
        if table in tables:
            removed[table] = {key for key, row in rows[table].items() if row[field] in person_ids}
    submission_ids = {row['classifier_submission_id'] for row in rows.get('postponement', {}).values()
                      if row['person_id'] in person_ids and row.get('classifier_submission_id')}
    for key, row in rows.get('submissions', {}).items():
        item = json.loads(row['payload'])
        if item.get('military_number') in person_ids or row['id'] in submission_ids:
            removed['submissions'].add(key)
    foreign_keys = {table: list(db.execute(f'PRAGMA foreign_key_list({quote(table)})')) for table in tables}

    def expand():
        changed = True
        while changed:
            changed = False
            for table, keys in foreign_keys.items():
                for fk in keys:
                    parent, source, target = fk['table'], fk['from'], fk['to']
                    values = {rows[parent][key][target] for key in removed.get(parent, ())}
                    dependents = {key for key, row in rows[table].items() if row[source] in values}
                    if dependents - removed[table]:
                        removed[table].update(dependents)
                        changed = True

    expand()
    schedules = {rows['education'][key]['schedule_id'] for key in removed.get('education', ())
                 if rows['education'][key].get('schedule_id') is not None}
    retained_schedules = {row['schedule_id'] for key, row in rows.get('education', {}).items()
                          if key not in removed['education']}
    for key, row in rows.get('training_schedule', {}).items():
        if row['id'] in schedules - retained_schedules:
            removed['training_schedule'].add(key)
    expand()
    for table, keys in removed.items():
        if 'person_id' in tables[table] and any(
                rows[table][key]['person_id'] not in (None, *person_ids) for key in keys):
            raise ValueError('삭제 대상 자료가 다른 인원과 연결되어 있어 정리를 중단합니다.')
    counts = {}
    for table, keys in removed.items():
        if keys:
            db.executemany(f'DELETE FROM {quote(table)} WHERE rowid=?', [(key,) for key in keys])
            counts[table] = len(keys)
    return counts


def align(db: sqlite3.Connection, *, today: date) -> dict:
    """Caller supplies one transaction with deferred FK checks, including rollback."""
    db.row_factory = sqlite3.Row
    tables = schema(db)
    if db.execute('PRAGMA foreign_key_check').fetchall():
        raise ValueError('기존 DB의 참조 무결성을 먼저 확인하세요.')
    people = {row['military_number']: dict(row) for row in db.execute('SELECT * FROM person')}
    mapping = {}
    for old, new, name, _, _ in APPLICATION_PEOPLE:
        if old not in people:
            continue
        original = people[old]
        if original['name'] != name or not original['is_test_data'] or new in people:
            raise ValueError('예시 인원 표식 또는 변경할 군번 충돌을 확인하세요.')
        defaults = profile(new, today)
        # Keep an operator's populated personnel facts. Conflicting facts need review.
        for field, value in defaults.items():
            expected = value.isoformat() if isinstance(value, date) else value
            if original[field] not in (None, '', expected):
                raise ValueError(f'{old}: 기존 {field} 값을 덮어쓰지 않습니다.')
        mapping[old] = new
    deleted = {number for number, name in RETIRED_PERSON_NAMES.items() if number in people}
    if any(people[number]['name'] != RETIRED_PERSON_NAMES[number] or not people[number]['is_test_data']
           for number in deleted):
        raise ValueError('삭제 대상이 폐기된 가상 시나리오와 일치하지 않습니다.')
    counts = _delete_dependents(db, tables, deleted) if deleted else {}

    # Identifier references also live in untyped JSON snapshots and audit entity keys.
    # Replace only the exact, unique legacy tokens; PDF extraction facts remain intact.
    reference_changes = 0
    for table, columns in tables.items():
        for column in columns:
            if not mapping:
                continue
            candidates = db.execute(
                f'SELECT rowid,{quote(column)} FROM {quote(table)} '
                f'WHERE typeof({quote(column)})=\'text\' AND (' +
                ' OR '.join(f'instr({quote(column)},?)>0' for _ in mapping) + ')', tuple(mapping)).fetchall()
            for key, original in candidates:
                try:
                    parsed = json.loads(original)
                    encoded_json = True
                except (ValueError, TypeError):
                    parsed = original
                    encoded_json = False
                updated = _replace_reference(parsed, mapping)
                if updated != parsed:
                    encoded = json.dumps(updated, ensure_ascii=False) if encoded_json else updated
                    db.execute(f'UPDATE {quote(table)} SET {quote(column)}=? WHERE rowid=?', (encoded, key))
                    reference_changes += 1
    for new in mapping.values():
        defaults = profile(new, today)
        db.execute('UPDATE person SET branch=?,rank=?,discharge_date=?,service_year=? WHERE military_number=?',
                   (defaults['branch'], defaults['rank'], defaults['discharge_date'].isoformat(),
                    defaults['service_year'], new))
    cleared = 0
    for row in db.execute('SELECT id,payload FROM submissions').fetchall() if 'submissions' in tables else ():
        item = json.loads(row['payload'])
        changed = item.get('military_number') in mapping.values()
        if item.get('status') == 'pending' and item.get('review_checks'):
            item['review_checks'] = {}
            cleared += 1
            changed = True
        if changed:
            item['review_revision'] = int(item.get('review_revision') or 0) + 1
            db.execute('UPDATE submissions SET payload=? WHERE id=?',
                       (json.dumps(item, ensure_ascii=False), row['id']))
    if db.execute('PRAGMA foreign_key_check').fetchall() or db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
        raise ValueError('예시 정리 후 DB 무결성 검사에 실패했습니다.')
    return {'renamed': mapping, 'deleted_people': len(deleted), 'deleted_rows': counts,
            'updated_reference_cells': reference_changes, 'cleared_pending_checks': cleared}


def transact(db, *, today):
    db.execute('PRAGMA foreign_keys=ON')
    try:
        db.execute('BEGIN IMMEDIATE')
        db.execute('PRAGMA defer_foreign_keys=ON')
        result = align(db, today=today)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def run(path: Path, *, apply: bool, today: date) -> dict:
    path = path.resolve(strict=True)
    backup = None
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as source:
        if apply:
            backup = path.parent / 'db_backups' / datetime.now(ZoneInfo('Asia/Seoul')).strftime(
                '%Y%m%d-%H%M%S-%f-demo-personnel') / path.name
            backup.parent.mkdir(parents=True)
            with closing(sqlite3.connect(backup)) as copy:
                source.backup(copy)
                if copy.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise ValueError('DB 백업 무결성 검사에 실패했습니다.')
        else:
            with closing(sqlite3.connect(':memory:')) as copy:
                source.backup(copy)
                return transact(copy, today=today)
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True)) as destination:
        result = transact(destination, today=today)
    return {**result, 'backup': str(backup)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    report = run(args.db, apply=args.apply, today=datetime.now(ZoneInfo('Asia/Seoul')).date())
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
