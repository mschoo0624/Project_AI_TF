"""Local demo migration preserves source evidence, relationships and unrelated data."""

from datetime import date
import json
from pathlib import Path
import sqlite3

import pytest

import align_demo_personnel as migration


OLD = 'DEMO-HONG-ILLNESS'
NEW = '20-DEMO1001'
TODAY = date(2026, 12, 21)


@pytest.fixture
def store(tmp_path):
    path = tmp_path / 'demo.sqlite3'
    with sqlite3.connect(path) as db:
        db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE person(military_number TEXT PRIMARY KEY,name TEXT,branch TEXT,rank TEXT,
                service_year INTEGER,discharge_date TEXT,is_test_data INTEGER,position TEXT);
            CREATE TABLE training_schedule(id INTEGER PRIMARY KEY,title TEXT);
            CREATE TABLE education(id INTEGER PRIMARY KEY,person_id TEXT REFERENCES person(military_number),
                schedule_id INTEGER REFERENCES training_schedule(id));
            CREATE TABLE training_session(id INTEGER PRIMARY KEY,
                schedule_id INTEGER REFERENCES training_schedule(id) ON DELETE CASCADE);
            CREATE TABLE annual_status(person_id TEXT REFERENCES person(military_number), service_year INTEGER,
                PRIMARY KEY(person_id,service_year));
            CREATE TABLE postponement(id INTEGER PRIMARY KEY,person_id TEXT REFERENCES person(military_number),
                classifier_submission_id TEXT, education_record_id INTEGER REFERENCES education(id));
            CREATE TABLE travel_record(id INTEGER PRIMARY KEY,person_id TEXT REFERENCES person(military_number));
            CREATE TABLE travel_decision(id INTEGER PRIMARY KEY,record_id INTEGER REFERENCES travel_record(id));
            CREATE TABLE travel_link(id INTEGER PRIMARY KEY,decision_id INTEGER REFERENCES travel_decision(id),
                postponement_id INTEGER REFERENCES postponement(id));
            CREATE TABLE travel_log(id INTEGER PRIMARY KEY,person_id TEXT);
            CREATE TABLE submissions(id TEXT PRIMARY KEY,payload TEXT);
            CREATE TABLE prosecution_document(id TEXT PRIMARY KEY,person_id TEXT REFERENCES person(military_number),
                fields_json TEXT,training_snapshot_json TEXT);
            CREATE TABLE prosecution_attachment(id TEXT PRIMARY KEY,
                document_id TEXT REFERENCES prosecution_document(id) ON DELETE CASCADE,content BLOB);
            CREATE TABLE audit_log(id INTEGER PRIMARY KEY,entity_key TEXT,detail TEXT);
            CREATE TABLE worklog_event(id INTEGER PRIMARY KEY,people_json TEXT);
        ''')
        db.executemany('INSERT INTO person VALUES (?,?,\'\',NULL,NULL,NULL,1,?)', [
            (OLD, '홍길동', '담당자 입력 직책'), ('TEST-0076', '가상연기반려1', None),
            ('TEST-0106', '가상국외보류1', None), ('KEEP', '다른 가상 인원', '유지'),
        ])
        db.executemany('INSERT INTO training_schedule VALUES (?,?)', [(1, '공유'), (2, '삭제대상 전용')])
        db.executemany('INSERT INTO training_session VALUES (?,?)', [(1, 1), (2, 2)])
        db.executemany('INSERT INTO education VALUES (?,?,?)', [(1, OLD, 1), (2, 'TEST-0076', 1),
                                                              (3, 'TEST-0106', 2), (4, 'KEEP', 1)])
        db.execute('INSERT INTO annual_status VALUES (?,1)', (OLD,))
        db.executemany('INSERT INTO postponement VALUES (?,?,?,?)', [(1, OLD, 'pending', 1),
                                                                   (2, 'TEST-0076', 'retired', 2)])
        db.execute('INSERT INTO travel_record VALUES (1,\'TEST-0106\')')
        db.execute('INSERT INTO travel_decision VALUES (1,1)')
        db.execute('INSERT INTO travel_link VALUES (1,1,2)')
        db.execute('INSERT INTO travel_log VALUES (1,\'TEST-0106\')')
        item = {'military_number': OLD, 'status': 'pending', 'review_revision': 4,
                'context': {'applicant_service_number': {'value': OLD, 'source': 'person:' + OLD}},
                'extraction': {'fields': {'literal': {'value': OLD, 'evidence': [{'quote': OLD}]}}},
                'review_checks': {'identity': True}, 'note': '사용자 메모',
                'decision_history': [{'review_checks': {'identity': True}, 'reason': '기존 처리 내용'}]}
        for identifier, number, status in [('pending', OLD, 'pending'), ('approved', OLD, 'approved'),
                                            ('retired', 'TEST-0076', 'pending')]:
            db.execute('INSERT INTO submissions VALUES (?,?)', (identifier, json.dumps(
                {**item, 'military_number': number, 'status': status}, ensure_ascii=False)))
        for identifier, number in [('retained', OLD), ('removed', 'TEST-0106')]:
            db.execute('INSERT INTO prosecution_document VALUES (?,?,?,?)', (
                identifier, number, json.dumps({'military_number': number, 'body': '저장된 본문'}),
                json.dumps({'person_id': number, 'hours': 8})))
            db.execute('INSERT INTO prosecution_attachment VALUES (?,?,?)', (identifier, identifier, b'original bytes'))
        db.execute('INSERT INTO audit_log VALUES (1,?,?)', (OLD, 'person:' + OLD))
        db.execute('INSERT INTO audit_log VALUES (2,\'TEST-0076\',\'원래 감사기록\')')
        db.execute('INSERT INTO worklog_event VALUES (1,?)', (json.dumps(['TEST-0076', 'KEEP']),))
    return path


def snapshot(path):
    with sqlite3.connect(path) as db:
        return tuple(db.iterdump())


def test_local_migration_preserves_links_evidence_history_and_shared_schedule(store):
    original = snapshot(store)
    report = migration.run(store, apply=True, today=TODAY)
    assert snapshot(Path(report['backup'])) == original
    assert report['renamed'] == {OLD: NEW} and report['deleted_people'] == 2
    assert report['cleared_pending_checks'] == 1
    with sqlite3.connect(store) as db:
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        assert db.execute('SELECT military_number FROM person ORDER BY military_number').fetchall() == [(NEW,), ('KEEP',)]
        assert db.execute('SELECT branch,rank,discharge_date,service_year,position FROM person WHERE military_number=?',
                          (NEW,)).fetchone() == ('육군', '병장', '2022-01-01', 4, '담당자 입력 직책')
        assert db.execute('SELECT person_id FROM annual_status').fetchone()[0] == NEW
        assert db.execute('SELECT id FROM training_schedule').fetchall() == [(1,)]
        assert db.execute('SELECT id FROM training_session').fetchall() == [(1,)]
        for table in ('travel_record', 'travel_decision', 'travel_link', 'travel_log'):
            assert db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] == 0
        records = {key: json.loads(value) for key, value in db.execute('SELECT * FROM submissions')}
        assert set(records) == {'pending', 'approved'}
        for record in records.values():
            assert record['military_number'] == NEW and record['context']['applicant_service_number']['value'] == NEW
            assert record['extraction']['fields']['literal']['value'] == OLD
            assert record['extraction']['fields']['literal']['evidence'][0]['quote'] == OLD
            assert record['decision_history'] == [{'review_checks': {'identity': True}, 'reason': '기존 처리 내용'}]
            assert record['note'] == '사용자 메모' and record['review_revision'] == 5
        assert records['pending']['review_checks'] == {}
        assert records['approved']['review_checks'] == {'identity': True}
        doc = db.execute('SELECT person_id,fields_json,training_snapshot_json FROM prosecution_document').fetchone()
        assert doc[0] == NEW and json.loads(doc[1]) == {'military_number': NEW, 'body': '저장된 본문'}
        assert json.loads(doc[2]) == {'person_id': NEW, 'hours': 8}
        assert db.execute('SELECT content FROM prosecution_attachment').fetchall() == [(b'original bytes',)]
        assert db.execute('SELECT entity_key,detail FROM audit_log ORDER BY id').fetchall() == [
            (NEW, 'person:' + NEW), ('TEST-0076', '원래 감사기록')]
        assert json.loads(db.execute('SELECT people_json FROM worklog_event').fetchone()[0]) == ['TEST-0076', 'KEEP']
    after = snapshot(store)
    assert migration.run(store, apply=True, today=TODAY)['renamed'] == {}
    assert snapshot(store) == after


def test_dry_run_does_not_change_original_database(store):
    before = snapshot(store)
    assert migration.run(store, apply=False, today=TODAY)['deleted_people'] == 2
    assert snapshot(store) == before
    assert not (store.parent / 'db_backups').exists()


@pytest.mark.parametrize('failure', ['number_collision', 'wrong_marker', 'operator_profile', 'cross_person', 'late_write'])
def test_unsafe_or_failed_migration_rolls_back_every_row(store, failure):
    with sqlite3.connect(store) as db:
        if failure == 'number_collision':
            db.execute('INSERT INTO person SELECT ?,name,branch,rank,service_year,discharge_date,is_test_data,position '
                       'FROM person WHERE military_number=\'KEEP\'', (NEW,))
        elif failure == 'wrong_marker':
            db.execute('UPDATE person SET is_test_data=0 WHERE military_number=\'TEST-0076\'')
        elif failure == 'operator_profile':
            db.execute('UPDATE person SET rank=\'중사\' WHERE military_number=?', (OLD,))
        elif failure == 'cross_person':
            db.execute("UPDATE postponement SET person_id='KEEP' WHERE id=2")
        else:
            db.execute("CREATE TRIGGER fail_update BEFORE UPDATE ON submissions BEGIN SELECT RAISE(ABORT,'stop'); END")
    before = snapshot(store)
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        migration.run(store, apply=True, today=TODAY)
    assert snapshot(store) == before


def test_identifier_substrings_are_not_rewritten():
    assert migration._replace_reference(OLD + '-other', {OLD: NEW}) == OLD + '-other'
    assert migration._replace_reference('person:' + OLD, {OLD: NEW}) == 'person:' + NEW
    assert migration._replace_reference({OLD: ['person:' + OLD]}, {OLD: NEW}) == {NEW: ['person:' + NEW]}
    with pytest.raises(ValueError, match='JSON'):
        migration._replace_reference({OLD: 1, NEW: 2}, {OLD: NEW})
