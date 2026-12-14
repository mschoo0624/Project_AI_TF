"""Original complaint attachments persist only in synthetic temporary SQLite."""
import json
from urllib.parse import unquote
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from user.app import models
from user.app.api import prosecution_attachments as api
from user.app.database import get_db
from user.app.models.prosecution_attachment import ProsecutionAttachment
from user.app.models.prosecution_document import ProsecutionDocument
from user.app.services import prosecution_attachments as service
from user.app.services.auth import get_current_user


@pytest.fixture
def environment(tmp_path):
    path = tmp_path / 'attachments.sqlite3'
    engine = create_engine(f'sqlite:///{path}', connect_args={'check_same_thread': False})
    models.Person.metadata.create_all(engine)
    identifiers = [str(uuid4()) for _ in range(3)]
    with Session(engine) as db:
        db.add(models.Person(military_number='synthetic-001', name='가상인원', branch='육군', rank='병장'))
        db.flush()
        for identifier, unit in zip(identifiers, ['1234', '1234', '9999']):
            db.add(ProsecutionDocument(
                id=identifier, person_id='synthetic-001', unit_code=unit,
                fields_json='{}', training_snapshot_json='[]', creation_hash='synthetic',
                version=1, created_at='2026-01-01', updated_at='2026-01-01',
                created_by='test-user', updated_by='test-user',
            ))
        db.commit()
    app = FastAPI()
    app.include_router(api.router)

    def database():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: models.User(
        id=1, username='test-user', unit_code='1234', is_active=True,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, engine, path, identifiers
    engine.dispose()


def save(client, identifier, files=(), *, version=1, keep_ids=(), kinds=None):
    return client.put(f'/prosecution-documents/{identifier}/attachments', data={
        'version': str(version), 'keep_ids': json.dumps(list(keep_ids)),
        'kinds': json.dumps(kinds if kinds is not None else ['manual'] * len(files)),
    }, files=[('files', item) for item in files])


def listed(client, identifier):
    return client.get(f'/prosecution-documents/{identifier}/attachments')


def download(client, identifier, attachment_id):
    return client.get(f'/prosecution-documents/{identifier}/attachments/{attachment_id}')


def test_multiple_original_files_persist_reopen_and_download_individually(environment):
    client, _, path, identifiers = environment
    identifier = identifiers[0]
    files = [('예비군 편성카드.pdf', b'%PDF-synthetic-original', 'application/pdf'),
             ('증거 사진.png', b'original-image-bytes', 'image/png'),
             ('확인서.hwp', b'original-hwp-bytes', 'application/x-hwp')]
    response = save(client, identifier, files, kinds=['formation_card', 'manual', 'manual'])
    assert response.status_code == 200, response.text
    assert response.json()['version'] == 2
    attachments = response.json()['attachments']
    assert [item['filename'] for item in attachments] == [item[0] for item in files]
    assert listed(client, identifier).json() == attachments
    for metadata, (name, content, content_type) in zip(attachments, files):
        response = download(client, identifier, metadata['id'])
        assert response.status_code == 200
        assert response.content == content
        assert response.headers['content-type'] == content_type
        assert response.headers['cache-control'] == 'no-store'
        assert response.headers['x-content-type-options'] == 'nosniff'
        assert response.headers['content-disposition'].startswith('attachment;')
        assert unquote(response.headers['content-disposition'].split("filename*=UTF-8''")[1]) == name
        assert metadata['size'] == len(content)
    reopened = create_engine(f'sqlite:///{path}')
    with Session(reopened) as db:
        for metadata, (_, content, _) in zip(attachments, files):
            assert db.get(ProsecutionAttachment, metadata['id']).content == content
        assert db.get(ProsecutionDocument, identifier).version == 2
        assert db.get(models.Person, 'synthetic-001').name == '가상인원'
    reopened.dispose()


def test_retain_remove_append_and_clear_are_saved_with_document_version(environment):
    client, engine, _, identifiers = environment
    identifier = identifiers[0]
    first = save(client, identifier, [('first.txt', b'first', 'text/plain'),
                                      ('second.txt', b'second', 'text/plain')]).json()
    retained = first['attachments'][1]['id']
    removed = first['attachments'][0]['id']
    second = save(client, identifier, [('third.zip', b'archive', 'application/zip')],
                  version=2, keep_ids=[retained])
    assert second.status_code == 200, second.text
    assert second.json()['version'] == 3
    assert [item['filename'] for item in second.json()['attachments']] == ['second.txt', 'third.zip']
    assert second.json()['attachments'][0]['id'] == retained
    assert download(client, identifier, removed).status_code == 404
    assert save(client, identifier, version=3).json() == {'attachments': [], 'version': 4}
    assert listed(client, identifier).json() == []
    with Session(engine) as db:
        assert list(db.scalars(select(ProsecutionAttachment))) == []
        assert db.get(ProsecutionDocument, identifier).version == 4


def test_stale_edit_cannot_replace_saved_files_or_change_version(environment):
    client, engine, _, identifiers = environment
    identifier = identifiers[0]
    first = save(client, identifier, [('kept.txt', b'keep', 'text/plain')]).json()
    rejected = save(client, identifier, [('stale.txt', b'stale', 'text/plain')], version=1)
    assert rejected.status_code == 409
    assert listed(client, identifier).json() == first['attachments']
    with Session(engine) as db:
        assert db.get(ProsecutionDocument, identifier).version == 2


def test_failed_batch_rolls_back_deletion_insertion_and_document_version(environment):
    client, engine, _, identifiers = environment
    identifier = identifiers[0]
    first = save(client, identifier, [('kept.txt', b'keep', 'text/plain')]).json()

    def reject_insert(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith('INSERT INTO prosecution_attachment'):
            raise RuntimeError('Synthetic write failure')

    event.listen(engine, 'before_cursor_execute', reject_insert)
    try:
        assert save(client, identifier, [('new.txt', b'new', 'text/plain')], version=2).status_code == 500
    finally:
        event.remove(engine, 'before_cursor_execute', reject_insert)
    assert listed(client, identifier).json() == first['attachments']
    assert download(client, identifier, first['attachments'][0]['id']).content == b'keep'
    with Session(engine) as db:
        assert db.get(ProsecutionDocument, identifier).version == 2


def test_attachment_ids_cannot_be_reused_for_another_document(environment):
    client, _, _, identifiers = environment
    attachment = save(client, identifiers[0], [('evidence.txt', b'evidence', 'text/plain')]).json()['attachments'][0]
    assert download(client, identifiers[1], attachment['id']).status_code == 404
    assert save(client, identifiers[1], keep_ids=[attachment['id']]).status_code == 422
    assert listed(client, identifiers[1]).json() == []
    assert download(client, identifiers[0], attachment['id']).content == b'evidence'


@pytest.mark.parametrize(('actor_id', 'unit_code', 'expected'), [(None, '1234', 401), (1, None, 422), (1, '9999', 404)])
def test_list_save_and_download_use_existing_login_and_unit_boundary(environment, actor_id, unit_code, expected):
    client, _, _, identifiers = environment
    identifier = identifiers[0]
    attachment = save(client, identifier, [('evidence.txt', b'evidence', 'text/plain')]).json()['attachments'][0]
    client.app.dependency_overrides[get_current_user] = lambda: models.User(
        id=actor_id, username='different-user', unit_code=unit_code, is_active=True,
    )
    assert listed(client, identifier).status_code == expected
    assert download(client, identifier, attachment['id']).status_code == expected
    assert save(client, identifier, version=2).status_code == expected


def test_same_unit_account_can_reopen_attachments(environment):
    client, _, _, identifiers = environment
    first = save(client, identifiers[0], [('evidence.txt', b'evidence', 'text/plain')]).json()
    client.app.dependency_overrides[get_current_user] = lambda: models.User(
        id=2, username='same-unit-user', unit_code='1234', is_active=True,
    )
    assert listed(client, identifiers[0]).json() == first['attachments']


def test_file_and_total_limits_include_retained_files_and_do_not_partially_save(environment, monkeypatch):
    client, engine, _, identifiers = environment
    identifier = identifiers[0]
    monkeypatch.setattr(service, 'MAX_ATTACHMENT_BYTES', 6)
    monkeypatch.setattr(service, 'MAX_TOTAL_ATTACHMENT_BYTES', 10)
    first = save(client, identifier, [('first.bin', b'123456', 'application/octet-stream')]).json()
    retained = first['attachments'][0]['id']
    assert save(client, identifier, [('large.bin', b'1234567', 'application/octet-stream')], version=2).status_code == 413
    assert save(client, identifier, [('sum.bin', b'12345', 'application/octet-stream')], version=2, keep_ids=[retained]).status_code == 413
    assert save(client, identifier, [('empty.bin', b'', 'application/octet-stream')], version=2).status_code == 422
    assert listed(client, identifier).json() == first['attachments']
    with Session(engine) as db:
        assert db.get(ProsecutionDocument, identifier).version == 2
    assert save(client, identifier, [('exact.bin', b'1234', 'application/octet-stream')], version=2,
                keep_ids=[retained]).status_code == 200


def test_count_limit_includes_retained_files(environment, monkeypatch):
    client, _, _, identifiers = environment
    identifier = identifiers[0]
    monkeypatch.setattr(service, 'MAX_ATTACHMENT_COUNT', 2)
    first = save(client, identifier, [('first.bin', b'1', 'application/octet-stream')]).json()
    second_files = [('second.bin', b'2', 'application/octet-stream'), ('third.bin', b'3', 'application/octet-stream')]
    assert save(client, identifier, second_files, version=2, keep_ids=[first['attachments'][0]['id']]).status_code == 413
    assert listed(client, identifier).json() == first['attachments']


@pytest.mark.parametrize('extra', [
    {'keep_ids': '{}'}, {'keep_ids': '[1]'}, {'keep_ids': '["not-a-uuid"]'},
    {'kinds': 'broken-json'}, {'kinds': '["unknown"]'}, {'kinds': '["manual"]'},
    {'version': '0'},
])
def test_invalid_form_metadata_never_mutates_document(environment, extra):
    client, engine, _, identifiers = environment
    response = client.put(f'/prosecution-documents/{identifiers[0]}/attachments',
                          data={'version': '1', 'keep_ids': '[]', 'kinds': '[]', **extra})
    assert response.status_code == 422, response.text
    with Session(engine) as db:
        assert db.get(ProsecutionDocument, identifiers[0]).version == 1
        assert list(db.scalars(select(ProsecutionAttachment))) == []


def test_repeated_retained_id_is_rejected(environment):
    client, _, _, identifiers = environment
    first = save(client, identifiers[0], [('evidence.txt', b'evidence', 'text/plain')]).json()
    attachment_id = first['attachments'][0]['id']
    assert save(client, identifiers[0], version=2, keep_ids=[attachment_id, attachment_id]).status_code == 422


def test_untrusted_name_and_active_content_remain_download_only(environment):
    client, _, _, identifiers = environment
    response = save(client, identifiers[0], [('..\\folder/증거:자료.html', b'<script>throw 1</script>', 'text/html')])
    attachment = response.json()['attachments'][0]
    assert attachment['filename'] == '증거_자료.html'
    downloaded = download(client, identifiers[0], attachment['id'])
    assert downloaded.content == b'<script>throw 1</script>'
    assert downloaded.headers['content-disposition'].startswith('attachment;')
    assert downloaded.headers['x-content-type-options'] == 'nosniff'
    assert service.safe_content_type('text/html\r\nInjected: yes') == 'application/octet-stream'
    assert service.safe_filename('../...') == '첨부자료'
    assert service.safe_filename('긴' * 220 + '.pdf').endswith('.pdf')
    assert len(service.safe_filename('긴' * 220 + '.pdf')) == 200


def test_attachment_listing_does_not_select_file_contents(environment):
    client, engine, _, identifiers = environment
    save(client, identifiers[0], [('evidence.txt', b'evidence', 'text/plain')])
    statements = []

    def record(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', record)
    try:
        assert listed(client, identifiers[0]).status_code == 200
    finally:
        event.remove(engine, 'before_cursor_execute', record)
    assert any('prosecution_attachment' in statement for statement in statements)
    assert all('prosecution_attachment.content ' not in statement for statement in statements)
