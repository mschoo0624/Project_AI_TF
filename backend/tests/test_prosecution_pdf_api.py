"""Original-form PDF endpoints use only synthetic in-memory records."""
import json
from uuid import uuid4

import pymupdf
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app import models
from user.app.api import prosecution_documents as api
from user.app.database import Base, get_db
from user.app.models.prosecution_document import ProsecutionDocument
from user.app.services.auth import get_current_user
from user.app.worklog.events import match_operation


@pytest.fixture
def pdf_api():
    engine = create_engine('sqlite://', poolclass=StaticPool,
                           connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    identifier = str(uuid4())
    fields = {
        'number': '2025-05호', 'commander': '이전대표자',
        'complainant_address': '기존 부대 주소',
        'office_phone': '062-111-2222', 'mobile_phone': '010-1111-2222',
        'name': '가상대상자', 'military_number': 'test-001',
    }
    with Session(engine) as db:
        db.add(models.Person(military_number='test-001', name='가상대상자',
                             branch='육군', rank='병장', service_year=3))
        db.add(ProsecutionDocument(
            id=identifier, person_id='test-001', fields_json=json.dumps(fields),
            training_snapshot_json='[]', creation_hash='fixture', version=1,
            created_at='2025-12-01T00:00:00+00:00', updated_at='2025-12-01T00:00:00+00:00',
            created_by='test', updated_by='test',
        ))
        db.commit()
    app = FastAPI()
    app.include_router(api.router)

    def get_test_db():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = get_test_db
    app.dependency_overrides[get_current_user] = lambda: models.User(
        id=1, username='tester', unit_code='1234', is_active=True,
    )
    with TestClient(app) as client:
        yield client, engine, identifier, fields
    engine.dispose()


def pdf_text(response):
    assert response.status_code == 200, response.text
    assert response.headers['content-type'] == 'application/pdf'
    assert response.headers['cache-control'] == 'no-store'
    assert response.content.startswith(b'%PDF-')
    with pymupdf.open(stream=response.content, filetype='pdf') as document:
        return ''.join(page.get_text() for page in document)


def test_preview_renders_without_saving_or_consuming_number(pdf_api):
    client, engine, _, fields = pdf_api
    assert match_operation('POST', '/prosecution-documents/preview') is None
    for _ in range(2):
        text = pdf_text(client.post('/prosecution-documents/preview', json={'fields': fields}))
        assert '2025-05호' in text and '가상대상자' in text
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(ProsecutionDocument)) == 1
        counter = Base.metadata.tables['prosecution_document_counter']
        assert db.scalar(select(func.count()).select_from(counter)) == 0


def test_saved_pdf_uses_saved_snapshot_and_does_not_update_document(pdf_api):
    client, _, identifier, fields = pdf_api
    before = client.get(f'/prosecution-documents/{identifier}').json()
    response = client.get(f'/prosecution-documents/{identifier}/pdf')
    text = pdf_text(response)
    assert fields['number'] in text
    assert fields['commander'] in text
    assert fields['office_phone'] in text and fields['mobile_phone'] in text
    assert "filename*=UTF-8''" in response.headers['content-disposition']
    assert client.get(f'/prosecution-documents/{identifier}').json() == before


@pytest.mark.parametrize('saved', [False, True])
def test_multi_page_pdf_preserves_content_and_does_not_change_saved_records(pdf_api, saved):
    client, engine, identifier, fields = pdf_api
    fields = {**fields, 'reason': 'START' + '뿔' * 5986 + 'MIDDLEEND'}
    if saved:
        with Session(engine) as db:
            record = db.get(ProsecutionDocument, identifier)
            record.fields_json = json.dumps(fields, ensure_ascii=False)
            db.commit()
    before = client.get(f'/prosecution-documents/{identifier}').json()
    response = (client.get(f'/prosecution-documents/{identifier}/pdf') if saved else
                client.post('/prosecution-documents/preview', json={'fields': fields}))
    text = pdf_text(response)
    assert text.count('뿔') == 5986
    assert 'START' in text and 'MIDDLEEND' in ''.join(text.split())
    with pymupdf.open(stream=response.content, filetype='pdf') as document:
        assert len(document) > 1
        assert all(tuple(page.rect) == (0, 0, 595, 841) for page in document)
    assert client.get(f'/prosecution-documents/{identifier}').json() == before
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(ProsecutionDocument)) == 1
        counter = Base.metadata.tables['prosecution_document_counter']
        assert db.scalar(select(func.count()).select_from(counter)) == 0


def test_pdf_route_validates_input_and_missing_document(pdf_api):
    client, _, _, _ = pdf_api
    assert client.post('/prosecution-documents/preview', json={'fields': {'unknown': 'value'}}).status_code == 422
    assert client.get(f'/prosecution-documents/{uuid4()}/pdf').status_code == 404
    assert client.get('/prosecution-documents/not-a-uuid/pdf').status_code == 422


def test_pdf_fit_error_is_reported_without_storing_data(pdf_api, monkeypatch):
    client, engine, _, fields = pdf_api

    def cannot_fit(_fields):
        raise HTTPException(422, '범죄사실요약이 원본 양식의 칸을 넘습니다.')

    monkeypatch.setattr(api, 'render_document', cannot_fit)
    response = client.post('/prosecution-documents/preview', json={'fields': fields})
    assert response.status_code == 422
    assert '범죄사실요약' in response.json()['detail']
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(ProsecutionDocument)) == 1
