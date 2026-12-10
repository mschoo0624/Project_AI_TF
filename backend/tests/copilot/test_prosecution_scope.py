"""Complaint tools use authenticated unit context; all records are synthetic."""
from datetime import date
import json
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app import models
from user.app.copilot import exports, prosecution
from user.app.copilot import router as copilot_router
from user.app.database import get_db
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.prosecution_document import ProsecutionDocument
from user.app.models.user import User
from user.app.schemas.prosecution_document import DraftCreate
from user.app.services import prosecution_defaults, prosecution_documents
from user.app.services.auth import get_current_user


@pytest.fixture
def environment(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    models.Person.metadata.create_all(engine)
    with engine.begin() as connection:
        prosecution_defaults.seed_unit_settings(connection)
    with Session(engine) as db:
        db.add(Person(military_number='test-001', name='가상대상자', branch='육군', rank='병장',
                      service_year=1, mobilization_status='동원지정'))
        db.flush()
        db.add(Education(person_id='test-001', education_year=1, training_year=2020,
                         scheduled_date=date(2020, 1, 1), training_type='동원훈련Ⅰ형', training_round=1,
                         attendance_status='무단불참', confirmed_by='가상 확인자'))
        db.commit()
        for code, name in [('1234', '내부대 문서'), ('9999', '타부대 문서')]:
            prosecution_documents.create_document(db, DraftCreate(
                id=uuid4(), mode='manual', fields={'name': name, 'military_number': code},
            ), '가상 작성자', unit_code=code)
    app = FastAPI()
    app.include_router(copilot_router.router)
    actor = User(id=1, username='test-actor', unit_code='1234', role='scheduler', is_active=True)

    def dependency():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = dependency
    app.dependency_overrides[get_current_user] = lambda: actor
    with TestClient(app) as client:
        yield client, engine, actor
    engine.dispose()


def route_tool(monkeypatch, name, args):
    monkeypatch.setattr(copilot_router, 'route', lambda _message: (name, args))


def test_chat_complaint_list_and_export_use_authenticated_unit(environment, monkeypatch):
    client, _, _ = environment
    route_tool(monkeypatch, 'list_prosecution_documents', prosecution.ProsecutionDocumentsArgs())
    result = client.post('/copilot/chat', json={'message': '저장된 고발장 목록'}).json()
    assert '내부대 문서' in result['message'] and '타부대 문서' not in result['message']
    assert '(1234)' in result['message']  # Manual documents use their entered military number.
    route_tool(monkeypatch, 'export_list', exports.ExportArgs(subject='prosecution_documents'))
    response = client.post('/copilot/chat', json={'message': '고발장 현황 엑셀'})
    assert response.status_code == 200, response.text
    token = response.json()['download']['url'].rsplit('/', 1)[-1]
    content = exports.lookup(token)[1].decode('utf-8-sig')
    assert '내부대 문서' in content and '타부대 문서' not in content
    assert '1234' in content


def test_chat_proposal_and_approval_save_unit_defaults_without_inventing_missing_receipt(environment, monkeypatch):
    client, engine, _ = environment
    args = prosecution.ProsecutionPersonArgs(military_number='test-001')
    route_tool(monkeypatch, 'show_prosecution_basis', args)
    assert client.post('/copilot/chat', json={'message': '고발장 작성 근거'}).status_code == 200
    route_tool(monkeypatch, 'propose_prosecution_draft', args)
    response = client.post('/copilot/chat', json={'message': '고발장 초안 작성'})
    assert response.status_code == 200, response.text
    assert response.json()['proposal']['kind'] == 'draft_prosecution'
    response = client.post('/copilot/apply', json={'kind': 'draft_prosecution', 'person_ids': ['test-001']})
    assert response.status_code == 200, response.text
    with Session(engine) as db:
        row = db.scalars(select(ProsecutionDocument).where(ProsecutionDocument.person_id == 'test-001')).one()
        fields = json.loads(row.fields_json)
        assert row.unit_code == '1234' and fields['commander'] == '김민준'
        assert 'notice_received' not in fields and fields['repeat_source'] == 'suggested'
        assert '수령하였음' not in fields['reason']


@pytest.mark.parametrize('tool,args', [
    ('list_prosecution_documents', prosecution.ProsecutionDocumentsArgs()),
    ('show_prosecution_basis', prosecution.ProsecutionPersonArgs(military_number='test-001')),
    ('propose_prosecution_draft', prosecution.ProsecutionPersonArgs(military_number='test-001')),
    ('export_list', exports.ExportArgs(subject='prosecution_documents')),
])
@pytest.mark.parametrize('registered,code,status', [(False, '1234', 401), (True, '', 422)])
def test_complaint_tools_reject_missing_authenticated_unit(environment, monkeypatch, tool, args, registered, code, status):
    client, _, actor = environment
    actor.id = 1 if registered else None
    actor.unit_code = code
    route_tool(monkeypatch, tool, args)
    response = client.post('/copilot/chat', json={'message': '고발장 조회'})
    assert response.status_code == status, response.text


@pytest.mark.parametrize('tool,args', [
    (prosecution.list_prosecution_documents, prosecution.ProsecutionDocumentsArgs()),
    (prosecution.show_prosecution_basis, prosecution.ProsecutionPersonArgs()),
    (prosecution.propose_prosecution_draft, prosecution.ProsecutionPersonArgs()),
    (exports.export_list, exports.ExportArgs(subject='prosecution_documents')),
])
def test_direct_tool_calls_without_actor_raise_unauthorized(environment, tool, args):
    _, engine, _ = environment
    with Session(engine) as db, pytest.raises(HTTPException) as error:
        tool(db, args)
    assert error.value.status_code == 401
