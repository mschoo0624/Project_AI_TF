"""Manual drafts and their SQLite migration use only synthetic temporary data."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, inspect, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.dml import Delete

from user.app import models
from user.app.api import prosecution_documents as document_api
from user.app.api import prosecution_attachments as attachment_api
from user.app.database import ensure_prosecution_document_schema, get_db
from user.app.models.prosecution_document import ProsecutionDocument, ProsecutionDocumentCounter
from user.app.models.prosecution_attachment import ProsecutionAttachment
from user.app.schemas.prosecution_document import DraftCreate
from user.app.services import prosecution_defaults, prosecution_documents
from user.app.services.auth import get_current_user
from user.app.services.prosecution_draft import repeat_status


def _foreign_keys_on(connection, _):
    connection.execute('PRAGMA foreign_keys=ON')


@pytest.fixture
def manual_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(prosecution_defaults, 'korea_today', lambda: date(2026, 12, 8))
    engine = create_engine(f'sqlite:///{tmp_path / "manual.sqlite3"}', connect_args={'check_same_thread': False})
    event.listen(engine, 'connect', _foreign_keys_on)
    models.Person.metadata.create_all(engine)
    with engine.begin() as connection:
        prosecution_defaults.seed_unit_settings(connection)
    app = FastAPI()
    app.include_router(document_api.router)
    app.include_router(attachment_api.router)

    def dependency():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = dependency
    app.dependency_overrides[get_current_user] = lambda: models.User(
        id=1, username='manual-author', unit_code='1234', role='approver', is_active=True,
    )
    with TestClient(app) as client:
        yield client, engine, app
    engine.dispose()


def manual_payload(**fields):
    return {'id': str(uuid4()), 'mode': 'manual', 'fields': fields}


def test_manual_repeat_decision_does_not_require_registered_identity(manual_environment):
    client, _, _ = manual_environment
    response = client.post('/prosecution-documents', json=manual_payload(
        name='직접 작성', repeat='repeat', repeat_source='manual', repeat_note='담당자 확인 이력',
    ))
    assert response.status_code == 201, response.text
    saved = response.json()
    reopened = client.get('/prosecution-documents/' + saved['id']).json()['fields']
    assert reopened['repeat'] == 'repeat' and reopened['repeat_source'] == 'manual'
    assert reopened['repeat_note'] == '담당자 확인 이력'


def test_manual_document_attachments_and_body_edits_share_versions(manual_environment):
    client, engine, _ = manual_environment
    saved = client.post('/prosecution-documents', json=manual_payload(name='직접 작성')).json()
    path = f'/prosecution-documents/{saved["id"]}'
    response = client.put(path + '/attachments', data={
        'version': saved['version'], 'keep_ids': '[]', 'kinds': '["manual", "manual"]',
    }, files=[('files', ('수령증.png', b'original-receipt', 'image/png')),
              ('files', ('확인서.hwp', b'original-evidence', 'application/x-hwp'))])
    assert response.status_code == 200, response.text
    metadata = response.json()['attachments']
    assert client.get(path).json()['version'] == 2
    stale_edit = {'version': 1, 'fields': {**saved['fields'], 'reason': '수정 내용'}}
    assert client.put(path, json=stale_edit).status_code == 409
    updated = client.put(path, json={**stale_edit, 'version': 2})
    assert updated.status_code == 200, updated.text
    assert updated.json()['version'] == 3
    assert client.get(path + '/attachments').json() == metadata
    for item, content in zip(metadata, [b'original-receipt', b'original-evidence']):
        assert client.get(path + '/attachments/' + item['id']).content == content
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(models.Person)) == 0
        assert db.execute(text('PRAGMA foreign_key_check')).all() == []


@pytest.mark.parametrize('case', ['success', 'stale', 'other_unit', 'failure'])
def test_document_delete_preserves_scope_version_and_atomic_attachments(manual_environment, monkeypatch, case):
    client, engine, app = manual_environment
    saved = client.post('/prosecution-documents', json=manual_payload(name='삭제 검토 문서')).json()
    path = f'/prosecution-documents/{saved["id"]}'
    attached = client.put(path + '/attachments', data={'version': 1, 'keep_ids': '[]', 'kinds': '["manual"]'},
                          files=[('files', ('evidence.txt', b'original evidence', 'text/plain'))]).json()
    attachment_id = attached['attachments'][0]['id']
    if case == 'other_unit':
        app.dependency_overrides[get_current_user] = lambda: models.User(
            id=2, username='other-unit', unit_code='9999', is_active=True,
        )
    if case == 'failure':
        execute = Session.execute
        def interrupted(db, statement, *args, **kwargs):
            if isinstance(statement, Delete) and statement.table.name == 'prosecution_document':
                raise RuntimeError('synthetic parent delete failure')
            return execute(db, statement, *args, **kwargs)
        monkeypatch.setattr(Session, 'execute', interrupted)
        with pytest.raises(RuntimeError, match='synthetic parent delete failure'):
            client.delete(path, params={'version': 2})
    else:
        response = client.delete(path, params={'version': 1 if case == 'stale' else 2})
        assert response.status_code == {'success': 200, 'stale': 409, 'other_unit': 404}[case], response.text
        if case == 'success':
            assert response.json() == {'id': saved['id'], 'version': 2, 'deleted': True}
            assert client.delete(path, params={'version': 2}).status_code == 404
            assert client.get(path).status_code == 404
            assert client.get(path + '/attachments/' + attachment_id).status_code == 404
    with Session(engine) as db:
        row = db.get(ProsecutionDocument, saved['id'])
        attachment = db.get(ProsecutionAttachment, attachment_id)
        if case == 'success':
            assert row is None and attachment is None
        else:
            assert row.version == 2
            assert attachment.content == b'original evidence'
        assert db.get(ProsecutionDocumentCounter, 2026).last_number == 1
        assert db.scalar(select(func.count()).select_from(models.Person)) == 0
    if case == 'success':
        next_document = client.post('/prosecution-documents', json=manual_payload(name='다음 문서')).json()
        assert next_document['fields']['number'] == '2026-02호'


@pytest.mark.parametrize('version', [None, 0, -1])
def test_document_delete_requires_a_positive_version(manual_environment, version):
    client, _, _ = manual_environment
    saved = client.post('/prosecution-documents', json=manual_payload(name='보존 문서')).json()
    path = f'/prosecution-documents/{saved["id"]}'
    assert client.delete(path, params={} if version is None else {'version': version}).status_code == 422
    assert client.get(path).json() == saved


def test_manual_identity_training_and_text_save_reload_update_and_pdf(manual_environment, monkeypatch):
    client, engine, _ = manual_environment
    payload = manual_payload(
        name='직접 작성 대상자', military_number='unregistered-001', rank='하사',
        reserve_unit='직접 작성 부대', period='2026.01.01 ~ 2026.01.03', location='직접 입력 장소',
        law='담당자가 확인한 적용법조', summary='직접 입력한 훈련 종류와 차수',
        reason='직접 작성 사유', evidence='첨부자료 목록', number='임의 번호', commander='변경 시도', repeat='repeat',
    )
    response = client.post('/prosecution-documents', json=payload)
    assert response.status_code == 201, response.text
    saved = response.json()
    assert saved['mode'] == 'manual' and saved['person_id'] is None
    assert saved['training_record_ids'] == saved['training_snapshot'] == []
    assert saved['fields']['number'] == '2026-01호'
    assert saved['fields']['commander'] == '김민준'
    assert saved['fields']['repeat'] == 'first'
    for key, value in payload['fields'].items():
        if key not in prosecution_defaults.SERVER_OWNED_FIELDS:
            assert saved['fields'][key] == value
    assert client.get(f'/prosecution-documents/{saved["id"]}').json() == saved
    listed = client.get('/prosecution-documents').json()[0]
    assert listed['mode'] == 'manual' and listed['person_id'] is None
    assert listed['military_number'] == 'unregistered-001'
    updated = client.put(f'/prosecution-documents/{saved["id"]}', json={
        'version': saved['version'], 'fields': {**saved['fields'], 'name': '정정 이름',
            'military_number': 'unregistered-002', 'rank': '중사', 'period': '정정 훈련기간',
            'number': '위조 번호', 'commander': '위조 대표자'},
    })
    assert updated.status_code == 200, updated.text
    edited = updated.json()
    assert edited['version'] == 2 and edited['person_id'] is None
    assert edited['fields']['military_number'] == 'unregistered-002'
    assert edited['fields']['name'] == '정정 이름' and edited['fields']['period'] == '정정 훈련기간'
    assert edited['fields']['number'] == '2026-01호' and edited['fields']['commander'] == '김민준'
    rendered = []
    monkeypatch.setattr(document_api, 'render_document', lambda fields: rendered.append(fields) or b'%PDF-test')
    assert client.get(f'/prosecution-documents/{saved["id"]}/pdf').content == b'%PDF-test'
    assert rendered == [edited['fields']]
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(models.Person)) == 0
        assert db.scalar(select(func.count()).select_from(models.Education)) == 0
        assert db.get(ProsecutionDocumentCounter, 2026).last_number == 1
        assert db.execute(text('PRAGMA foreign_key_check')).all() == []


def test_manual_defaults_are_read_only_and_blank_identity_has_no_repeat(manual_environment):
    client, engine, _ = manual_environment
    for _ in range(2):
        fields = client.get('/prosecution-documents/defaults').json()['fields']
        assert fields['number'] == '2026-01호' and fields['repeat'] == ''
        assert fields['commander'] == '김민준'
    with Session(engine) as db:
        assert db.get(ProsecutionDocumentCounter, 2026) is None
        assert db.scalar(select(func.count()).select_from(ProsecutionDocument)) == 0
    first = client.post('/prosecution-documents', json=manual_payload(name='군번 미입력')).json()
    second = client.post('/prosecution-documents', json=manual_payload(name='다른 미입력', military_number='  ')).json()
    assert first['fields']['repeat'] == second['fields']['repeat'] == ''
    assert client.get('/prosecution-documents/defaults', params={'military_number': 'new-number'}).json()['fields']['repeat'] == 'first'


def test_manual_repeat_tracks_entered_identity_and_preserves_saved_verdict(manual_environment):
    client, engine, _ = manual_environment
    first = client.post('/prosecution-documents', json=manual_payload(military_number='manual-1')).json()
    assert client.get('/prosecution-documents/defaults', params={'military_number': 'manual-1'}).json()['fields']['repeat'] == 'repeat'
    second = client.post('/prosecution-documents', json=manual_payload(military_number='manual-1')).json()
    assert first['fields']['repeat'] == 'first' and second['fields']['repeat'] == 'repeat'
    unchanged = client.put(f'/prosecution-documents/{first["id"]}', json={
        'version': 1, 'fields': {**first['fields'], 'reason': '사유 정정', 'repeat': 'repeat'},
    }).json()
    assert unchanged['fields']['repeat'] == 'first'
    changed = client.put(f'/prosecution-documents/{first["id"]}', json={
        'version': 2, 'fields': {**unchanged['fields'], 'military_number': 'another-identity'},
    }).json()
    assert changed['fields']['repeat'] == 'first'
    blank = client.put(f'/prosecution-documents/{first["id"]}', json={
        'version': 3, 'fields': {**changed['fields'], 'military_number': ''},
    }).json()
    assert blank['fields']['repeat'] == ''
    linked = ProsecutionDocument(
        id=str(uuid4()), person_id='linked-1', mode='linked', unit_code='5678', fields_json='{}',
        training_snapshot_json='[]', creation_hash='synthetic', version=1,
        created_at='2026-01-01', updated_at='2026-01-01', created_by='test', updated_by='test',
    )
    with Session(engine) as db:
        db.add(models.Person(military_number='linked-1', name='등록인원', branch='육군', rank='병장'))
        db.commit()
        db.add(linked)
        db.commit()
        assert repeat_status(db, 'manual-1') == 'repeat'
    assert client.post('/prosecution-documents', json=manual_payload(military_number='linked-1')).json()['fields']['repeat'] == 'repeat'


def test_manual_retries_conflicts_and_unit_access(manual_environment):
    client, engine, app = manual_environment
    payload = manual_payload(name='직접 작성', military_number='new-1')
    first = client.post('/prosecution-documents', json=payload).json()
    retried = {**payload, 'fields': {**payload['fields'], 'number': '변경된 미리보기', 'repeat': 'repeat', 'commander': '임의 변경'}}
    assert client.post('/prosecution-documents', json=retried).json() == first
    assert client.post('/prosecution-documents', json={**payload, 'fields': {'name': '다른 내용'}}).status_code == 409
    update_payload = {'version': 1, 'fields': {**first['fields'], 'summary': '수정'}}
    assert client.put(f'/prosecution-documents/{first["id"]}', json=update_payload).status_code == 200
    assert client.put(f'/prosecution-documents/{first["id"]}', json=update_payload).status_code == 409
    app.dependency_overrides[get_current_user] = lambda: models.User(
        id=2, username='other', unit_code='5678', role='approver', is_active=True,
    )
    assert client.get('/prosecution-documents').json() == []
    assert client.get(f'/prosecution-documents/{first["id"]}').status_code == 404
    assert client.put(f'/prosecution-documents/{first["id"]}', json=update_payload).status_code == 404
    assert client.post('/prosecution-documents', json=payload).status_code == 409
    assert client.get('/prosecution-documents/defaults').json()['fields']['commander'] == ''
    with Session(engine) as db:
        assert db.get(ProsecutionDocumentCounter, 2026).last_number == 1


@pytest.mark.parametrize('changes', [
    {'mode': 'linked'}, {'mode': 'other'}, {'person_id': 'new-1'},
    {'training_record_ids': [1]}, {'mode': 'linked', 'person_id': 'new-1'},
])
def test_manual_mode_cannot_claim_unvalidated_linked_evidence(manual_environment, changes):
    client, _, _ = manual_environment
    payload = {**manual_payload(name='직접 작성'), **changes}
    assert client.post('/prosecution-documents', json=payload).status_code == 422
    assert client.get('/prosecution-documents').json() == []


def test_concurrent_manual_saves_allocate_distinct_numbers_and_repeat(manual_environment):
    _, engine, _ = manual_environment
    barrier = Barrier(2)

    def save(_):
        with Session(engine) as db:
            payload = DraftCreate.model_validate(manual_payload(military_number='concurrent-new'))
            barrier.wait(timeout=10)
            return prosecution_documents.create_document(db, payload, 'test', unit_code='1234')

    with ThreadPoolExecutor(max_workers=2) as executor:
        saved = list(executor.map(save, range(2)))
    assert {item['fields']['number'] for item in saved} == {'2026-01호', '2026-02호'}
    assert all(item['fields']['repeat'] == ('first' if item['fields']['number'] == '2026-01호' else 'repeat')
               for item in saved)


@pytest.fixture
def legacy_document_engine(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "legacy-manual.sqlite3"}')
    event.listen(engine, 'connect', _foreign_keys_on)
    with engine.begin() as connection:
        connection.execute(text('CREATE TABLE person (military_number VARCHAR(50) PRIMARY KEY)'))
        connection.execute(text("INSERT INTO person VALUES ('synthetic-person')"))
        connection.execute(text('''CREATE TABLE prosecution_document (
            id VARCHAR(36) PRIMARY KEY,
            person_id VARCHAR(50) NOT NULL REFERENCES person(military_number),
            fields_json TEXT NOT NULL, training_snapshot_json TEXT NOT NULL,
            creation_hash VARCHAR(64) NOT NULL, version INTEGER NOT NULL,
            created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL,
            created_by VARCHAR(100) NOT NULL, updated_by VARCHAR(100) NOT NULL,
            custom_column TEXT NOT NULL DEFAULT 'keep custom data')'''))
        connection.execute(text('CREATE INDEX custom_prosecution_index ON prosecution_document(person_id, version)'))
        connection.execute(text('''CREATE TABLE evidence_child (
            id INTEGER PRIMARY KEY, document_id VARCHAR(36) NOT NULL
            REFERENCES prosecution_document(id) ON DELETE CASCADE, payload BLOB NOT NULL)'''))
        ProsecutionAttachment.__table__.create(connection)
        connection.execute(text('CREATE TABLE saved_touches (document_id VARCHAR(36))'))
        connection.execute(text('''CREATE TRIGGER custom_document_trigger AFTER UPDATE ON prosecution_document
            BEGIN INSERT INTO saved_touches VALUES (NEW.id); END'''))
        connection.execute(text('''INSERT INTO prosecution_document (
            id, person_id, fields_json, training_snapshot_json, creation_hash, version,
            created_at, updated_at, created_by, updated_by)
            VALUES ('legacy-id', 'synthetic-person', :fields, :snapshot, 'unchanged-hash',
            4, '2025-01-01', '2025-01-02', 'author', 'editor')'''),
            {'fields': json.dumps({'number': '2025-03호', 'name': '기존 저장 인원'}, ensure_ascii=False),
             'snapshot': '[{"id":7}]'})
        connection.execute(text("INSERT INTO evidence_child VALUES (1, 'legacy-id', :data)"), {'data': b'keep evidence'})
        connection.execute(ProsecutionAttachment.__table__.insert().values(
            id=str(uuid4()), document_id='legacy-id', filename='보존 첨부.pdf', content_type='application/pdf',
            kind='general', size=15, position=0, content=b'original binary',
        ))
    yield engine
    engine.dispose()


def test_migration_preserves_documents_children_indexes_triggers_and_foreign_keys(legacy_document_engine):
    engine = legacy_document_engine
    with engine.connect() as connection:
        before = dict(connection.execute(text('SELECT * FROM prosecution_document')).mappings().one())
    ensure_prosecution_document_schema(engine)
    ensure_prosecution_document_schema(engine)
    columns = {column['name']: column for column in inspect(engine).get_columns('prosecution_document')}
    assert columns['person_id']['nullable'] is True
    assert columns['unit_code']['nullable'] is True and columns['mode']['nullable'] is False
    with engine.begin() as connection:
        after = dict(connection.execute(text('SELECT * FROM prosecution_document')).mappings().one())
        assert after == {**before, 'unit_code': None, 'mode': 'linked'}
        assert connection.execute(text('SELECT payload FROM evidence_child')).scalar_one() == b'keep evidence'
        assert connection.execute(text('SELECT content FROM prosecution_attachment')).scalar_one() == b'original binary'
        assert connection.exec_driver_sql('PRAGMA foreign_keys').scalar_one() == 1
        assert connection.exec_driver_sql('PRAGMA foreign_key_check').all() == []
        assert 'custom_prosecution_index' in {index['name'] for index in inspect(connection).get_indexes('prosecution_document')}
        connection.execute(text("UPDATE prosecution_document SET version=5 WHERE id='legacy-id'"))
        assert connection.execute(text('SELECT document_id FROM saved_touches')).scalar_one() == 'legacy-id'
        connection.execute(text("UPDATE prosecution_document SET person_id=NULL, mode='manual' WHERE id='legacy-id'"))
        with pytest.raises(IntegrityError):
            connection.execute(text("UPDATE prosecution_document SET person_id='missing' WHERE id='legacy-id'"))
        connection.execute(text("DELETE FROM prosecution_document WHERE id='legacy-id'"))
        assert connection.execute(text('SELECT COUNT(*) FROM evidence_child')).scalar_one() == 0
        assert connection.execute(text('SELECT COUNT(*) FROM prosecution_attachment')).scalar_one() == 0


def test_failed_migration_rolls_back_ddl_rows_children_and_restores_fk(legacy_document_engine, monkeypatch):
    engine = legacy_document_engine
    original = Connection.exec_driver_sql

    def fail_before_rename(connection, statement, *args, **kwargs):
        if statement == 'ALTER TABLE prosecution_document_rebuild RENAME TO prosecution_document':
            raise RuntimeError('synthetic interrupted migration')
        return original(connection, statement, *args, **kwargs)

    monkeypatch.setattr(Connection, 'exec_driver_sql', fail_before_rename)
    with pytest.raises(RuntimeError, match='synthetic interrupted migration'):
        ensure_prosecution_document_schema(engine)
    with engine.connect() as connection:
        columns = {column['name']: column for column in inspect(connection).get_columns('prosecution_document')}
        assert columns['person_id']['nullable'] is False and 'mode' not in columns and 'unit_code' not in columns
        assert connection.execute(text('SELECT id FROM prosecution_document')).scalar_one() == 'legacy-id'
        assert connection.execute(text('SELECT payload FROM evidence_child')).scalar_one() == b'keep evidence'
        assert connection.execute(text('SELECT content FROM prosecution_attachment')).scalar_one() == b'original binary'
        assert connection.exec_driver_sql('PRAGMA foreign_keys').scalar_one() == 1
        assert connection.exec_driver_sql('PRAGMA foreign_key_check').all() == []
        assert 'prosecution_document_rebuild' not in inspect(connection).get_table_names()
