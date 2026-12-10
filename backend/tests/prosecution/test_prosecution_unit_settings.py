"""Unit-owned complaint settings use synthetic accounts and isolated databases."""
from datetime import date
import json
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import Session

from user.app import database, models
from user.app.api.prosecution_documents import router as document_router
from user.app.api.reservists import router as reservist_router
from user.app.database import Base, get_db
from user.app.models.prosecution_document import ProsecutionDocument, ProsecutionUnitSettings
from user.app.models.user import User
from user.app.services import prosecution_defaults
from user.app.services.auth import issue_session
from user.app.services.prosecution_draft import draft_sources


INITIAL_FIELDS = {
    'commander': '김민준', 'complainant_address': '전남광주 북구 설죽로 447',
    'office_phone': '062-1231-2312', 'mobile_phone': '010-1231-2312',
    'police': '광주북부경찰서',
}
OTHER_FIELDS = {
    'commander': '가상대표자', 'complainant_address': '다른 동대 주소',
    'office_phone': '02-111-2222', 'mobile_phone': '010-9999-8888',
    'police': '가상경찰서',
}


@pytest.fixture
def unit_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(prosecution_defaults, 'korea_today', lambda: date(2026, 12, 1))
    engine = create_engine(f'sqlite:///{tmp_path / "unit-settings.sqlite3"}',
                           connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        prosecution_defaults.seed_unit_settings(connection)
    tokens = {}
    with Session(engine) as db:
        db.add(ProsecutionUnitSettings(unit_code='9999', **OTHER_FIELDS))
        for username, unit_code, position in (
            ('commander-a', '1234', '동대장'), ('staff-a', '1234', '상근예비역'),
            ('commander-b', '9999', '동대장'), ('unconfigured', '7777', '동대장'),
            ('unitless', '', '동대장'),
        ):
            actor = User(username=username, password_hash='synthetic-unused',
                         role='approver' if position == '동대장' else 'scheduler',
                         unit_code=unit_code, position=position, is_active=True)
            db.add(actor)
            db.flush()
            tokens[username], _ = issue_session(db, actor)
        person = models.Person(military_number='test-unit-001', name='가상대상자',
                               branch='육군', rank='병장', service_year=3,
                               mobilization_status='동원미지정')
        db.add(person)
        db.flush()
        db.add_all([models.Education(
            person_id=person.military_number, education_year=3, training_year=2020,
            scheduled_date=date(2020, month, 1), training_type='동원훈련Ⅱ형',
            training_round=month, attendance_status='무단불참', confirmed_by='test-reviewer',
        ) for month in (1, 2, 3)])
        db.commit()
        source = draft_sources(db, person, unit_code='1234')
        payload = {
            'id': str(uuid4()), 'person_id': person.military_number,
            'training_record_ids': [item['id'] for item in source['records']],
            'training_snapshot': source['records'],
            'fields': {'military_number': person.military_number, 'name': person.name,
                       'reason': '', **{key: '임의 입력' for key in INITIAL_FIELDS}},
        }
    app = FastAPI()
    app.include_router(document_router)
    app.include_router(reservist_router)
    def database():
        with Session(engine) as db:
            yield db
    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        yield client, engine, tokens, payload
    engine.dispose()


def headers(tokens, username):
    return {'Authorization': f'Bearer {tokens[username]}'}


def common_fields(fields):
    return {key: fields[key] for key in INITIAL_FIELDS}


def test_seed_is_bound_to_unit_and_never_overwrites_existing_settings(unit_environment):
    _, engine, _, _ = unit_environment
    assert 'commander_user_id' not in ProsecutionUnitSettings.__table__.columns
    with Session(engine) as db:
        assert prosecution_defaults.unit_fields(db, '1234') == INITIAL_FIELDS
        row = db.get(ProsecutionUnitSettings, '1234')
        row.commander = '변경된 부대장'
        row.police = '변경된 경찰서'
        db.commit()
    for _ in range(2):
        with engine.begin() as connection:
            prosecution_defaults.seed_unit_settings(connection)
    with Session(engine) as db:
        assert prosecution_defaults.unit_fields(db, '1234') == {
            **INITIAL_FIELDS, 'commander': '변경된 부대장', 'police': '변경된 경찰서',
        }
        assert prosecution_defaults.unit_fields(db, '9999') == OTHER_FIELDS
        assert db.scalar(select(func.count()).select_from(ProsecutionUnitSettings)) == 2


def test_accounts_in_same_unit_share_settings_and_other_unit_is_isolated(unit_environment):
    client, _, tokens, payload = unit_environment
    path = f'/reservists/{payload["person_id"]}/prosecution-draft'
    for username, expected in (
        ('commander-a', INITIAL_FIELDS), ('staff-a', INITIAL_FIELDS), ('commander-b', OTHER_FIELDS),
    ):
        response = client.get(path, headers=headers(tokens, username))
        assert response.status_code == 200, response.text
        assert common_fields(response.json()['document_defaults']) == expected
        assert response.json()['document_defaults']['number'] == '2026-01호'


def test_unconfigured_unit_has_blank_fields_without_borrowing_other_units(unit_environment):
    client, engine, tokens, payload = unit_environment
    empty = dict.fromkeys(INITIAL_FIELDS, '')
    with Session(engine) as db:
        for unit_code in (None, '', '7777'):
            assert prosecution_defaults.unit_fields(db, unit_code) == empty
    source = client.get(f'/reservists/{payload["person_id"]}/prosecution-draft',
                        headers=headers(tokens, 'unconfigured'))
    assert source.status_code == 200
    assert common_fields(source.json()['document_defaults']) == empty
    saved = client.post('/prosecution-documents', json=payload,
                        headers=headers(tokens, 'unconfigured'))
    assert saved.status_code == 201, saved.text
    assert common_fields(saved.json()['fields']) == empty
    with Session(engine) as db:
        assert db.get(ProsecutionUnitSettings, '7777') is None
        assert db.get(ProsecutionDocument, saved.json()['id']).unit_code == '7777'


def test_creation_and_update_use_document_unit_and_preserve_shared_annual_sequence(unit_environment):
    client, engine, tokens, payload = unit_environment
    first = client.post('/prosecution-documents', json=payload,
                        headers=headers(tokens, 'staff-a'))
    assert first.status_code == 201, first.text
    first = first.json()
    assert common_fields(first['fields']) == INITIAL_FIELDS
    assert first['fields']['number'] == '2026-01호'
    with Session(engine) as db:
        row = db.get(ProsecutionDocument, first['id'])
        assert row.unit_code == '1234' and row.created_by == 'staff-a'
        settings = db.get(ProsecutionUnitSettings, '1234')
        settings.commander = '새 부대장'
        settings.police = '새 관할경찰서'
        db.commit()
    edit_payload = {
        'version': first['version'],
        'fields': {**first['fields'], **OTHER_FIELDS, 'reason': '검토 내용 수정'},
    }
    # Other units cannot read or overwrite this document's stored context.
    assert client.get(f'/prosecution-documents/{first["id"]}',
                      headers=headers(tokens, 'commander-b')).status_code == 404
    assert client.get(f'/prosecution-documents/{first["id"]}/pdf',
                      headers=headers(tokens, 'commander-b')).status_code == 404
    assert client.get('/prosecution-documents', headers=headers(tokens, 'commander-b')).json() == []
    assert client.put(f'/prosecution-documents/{first["id"]}', json=edit_payload,
                      headers=headers(tokens, 'commander-b')).status_code == 404
    updated = client.put(f'/prosecution-documents/{first["id"]}', json=edit_payload,
                         headers=headers(tokens, 'commander-a'))
    assert updated.status_code == 200, updated.text
    assert common_fields(updated.json()['fields']) == {
        **INITIAL_FIELDS, 'commander': '새 부대장', 'police': '새 관할경찰서',
    }
    assert updated.json()['fields']['number'] == '2026-01호'
    assert updated.json()['fields']['reason'] == '검토 내용 수정'
    with Session(engine) as db:
        row = db.get(ProsecutionDocument, first['id'])
        assert row.unit_code == '1234' and row.updated_by == 'commander-a'
    second = client.post('/prosecution-documents', json={**payload, 'id': str(uuid4())},
                         headers=headers(tokens, 'commander-b'))
    assert second.status_code == 201, second.text
    assert common_fields(second.json()['fields']) == OTHER_FIELDS
    assert second.json()['fields']['number'] == '2026-02호'


def test_legacy_document_without_unit_retains_common_snapshot_when_edited(unit_environment):
    client, engine, tokens, payload = unit_environment
    response = client.post('/prosecution-documents', json=payload,
                           headers=headers(tokens, 'commander-a'))
    assert response.status_code == 201
    saved = response.json()
    legacy_fields = {**saved['fields'], **{key: '이전 저장값' for key in INITIAL_FIELDS}}
    with Session(engine) as db:
        row = db.get(ProsecutionDocument, saved['id'])
        row.unit_code = None
        row.fields_json = json.dumps(legacy_fields, ensure_ascii=False)
        db.commit()
    edited = client.put(f'/prosecution-documents/{saved["id"]}', json={
        'version': saved['version'],
        'fields': {**saved['fields'], **OTHER_FIELDS, 'reason': '기존 문서 수정'},
    }, headers=headers(tokens, 'commander-b'))
    assert edited.status_code == 200, edited.text
    assert common_fields(edited.json()['fields']) == common_fields(legacy_fields)
    assert edited.json()['fields']['number'] == legacy_fields['number']
    assert edited.json()['fields']['reason'] == '기존 문서 수정'
    with Session(engine) as db:
        assert db.get(ProsecutionDocument, saved['id']).unit_code is None


@pytest.mark.parametrize('authorization,expected_status', [
    (None, 401), ('invalid', 401), ('unitless', 422),
])
def test_complaint_routes_require_authenticated_account_with_unit(
        unit_environment, authorization, expected_status):
    client, _, tokens, payload = unit_environment
    auth_headers = {} if authorization is None else {
        'Authorization': 'Bearer invalid' if authorization == 'invalid' else f'Bearer {tokens[authorization]}',
    }
    source = client.get(f'/reservists/{payload["person_id"]}/prosecution-draft', headers=auth_headers)
    saved = client.post('/prosecution-documents', json=payload, headers=auth_headers)
    preview = client.post('/prosecution-documents/preview', json={'fields': payload['fields']}, headers=auth_headers)
    listing = client.get('/prosecution-documents', headers=auth_headers)
    assert source.status_code == saved.status_code == preview.status_code == listing.status_code == expected_status


def test_startup_adds_unit_column_and_seeds_once_without_rewriting_legacy_document(tmp_path, monkeypatch):
    engine = create_engine(f'sqlite:///{tmp_path / "legacy-startup.sqlite3"}')
    monkeypatch.setattr(database, 'engine', engine)
    identifier = str(uuid4())
    original_fields = json.dumps({
        'number': '2025-03호', 'commander': '기존 부대장',
        'complainant_address': '기존 주소', 'police': '기존 관할경찰서',
    }, ensure_ascii=False)
    try:
        # The old schema has no unit context. Startup must add a nullable column
        # without inventing an association for existing saved documents.
        with engine.begin() as connection:
            connection.execute(text('''
                CREATE TABLE prosecution_document (
                    id VARCHAR(36) PRIMARY KEY,
                    person_id VARCHAR(50) NOT NULL,
                    fields_json TEXT NOT NULL,
                    training_snapshot_json TEXT NOT NULL,
                    creation_hash VARCHAR(64) NOT NULL,
                    version INTEGER NOT NULL,
                    created_at VARCHAR(40) NOT NULL,
                    updated_at VARCHAR(40) NOT NULL,
                    created_by VARCHAR(100) NOT NULL,
                    updated_by VARCHAR(100) NOT NULL
                )
            '''))
            connection.execute(text('''
                INSERT INTO prosecution_document
                    (id, person_id, fields_json, training_snapshot_json, creation_hash,
                     version, created_at, updated_at, created_by, updated_by)
                VALUES (:id, 'synthetic-legacy', :fields, '[]', 'legacy-hash', 3,
                        '2025-12-01T00:00:00+00:00', '2025-12-02T00:00:00+00:00',
                        'legacy-author', 'legacy-editor')
            '''), {'id': identifier, 'fields': original_fields})
        assert 'unit_code' not in {column['name'] for column in inspect(engine).get_columns('prosecution_document')}
        database.init_db()
        columns = {column['name']: column for column in inspect(engine).get_columns('prosecution_document')}
        assert columns['unit_code']['nullable'] is True
        with Session(engine) as db:
            assert prosecution_defaults.unit_fields(db, '1234') == INITIAL_FIELDS
            assert db.scalar(select(func.count()).select_from(ProsecutionUnitSettings)) == 1
            settings = db.get(ProsecutionUnitSettings, '1234')
            settings.police = '사용자가 변경한 경찰서'
            db.commit()
        database.init_db()
        with Session(engine) as db:
            row = db.get(ProsecutionDocument, identifier)
            assert row.unit_code is None
            assert row.fields_json == original_fields
            assert row.training_snapshot_json == '[]'
            assert row.creation_hash == 'legacy-hash' and row.version == 3
            assert row.created_by == 'legacy-author' and row.updated_by == 'legacy-editor'
            assert row.updated_at == '2025-12-02T00:00:00+00:00'
            assert db.scalar(select(func.count()).select_from(ProsecutionDocument)) == 1
            assert db.scalar(select(func.count()).select_from(ProsecutionUnitSettings)) == 1
            assert db.get(ProsecutionUnitSettings, '1234').police == '사용자가 변경한 경찰서'
    finally:
        engine.dispose()
