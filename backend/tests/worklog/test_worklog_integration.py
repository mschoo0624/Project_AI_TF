"""Actual business API -> daily record -> archived PDF, using isolated databases."""
from datetime import date, datetime, timedelta
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymupdf
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from user.app import models
from user.app.api.reservists import persons_router
from user.app.database import get_db
from user.app.services.auth import get_current_user
from user.app.worklog.middleware import WorkLogMiddleware
from user.app.worklog import repository
from user.app.worklog.router import router


def test_person_change_is_visible_and_confirmation_preserves_prior_pdf(tmp_path, monkeypatch):
    monkeypatch.setenv('WORKLOG_DB_PATH', str(tmp_path / 'journal.sqlite3'))
    monkeypatch.setattr(repository, 'now', lambda: datetime(2026, 12, 8, 14, 30, tzinfo=repository.KST))
    engine = create_engine(f"sqlite:///{tmp_path / 'business.sqlite3'}", connect_args={'check_same_thread': False})
    models.Person.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions() as db:
        db.add(models.Person(military_number='worklog-test', name='가상인원', branch='육군', rank='병장',
                             service_year=5, position='소총수', status='active', mobilization_status='해당없음'))
        db.commit()
    app = FastAPI()
    app.include_router(persons_router)
    app.include_router(router)
    app.add_middleware(WorkLogMiddleware, session_factory=sessions)

    def database():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: models.User(
        username='worklog-approver', role='approver', is_active=True, unit_code='1234', position='동대장',
    )
    try:
        with TestClient(app) as client:
            assert client.get('/worklogs/today').json()['events'] == []
            result = client.patch('/persons/worklog-test', json={'unit': '검증용 부대'})
            assert result.status_code == 200, result.text
            detail = client.get('/worklogs/today').json()
            assert len(detail['events']) == 1
            assert detail['events'][0]['people'][0]['name'] == '가상인원'
            assert detail['events'][0]['people'][0]['unit'] == '검증용 부대'
            day = detail['date']
            confirmed = client.post(f'/worklogs/{day}/confirm', json={
                'notes': '확인 완료', 'expected_event_id': detail['last_event_id'], 'expected_version': detail['version'],
            })
            assert confirmed.status_code == 200, confirmed.text
            first_pdf = client.get(f'/worklogs/{day}/revisions/1/pdf').content
            with pymupdf.open(stream=first_pdf, filetype='pdf') as document:
                assert len(document) == 1
                text = ''.join(page.get_text() for page in document)
                assert '인원 관리 1건' in text and '확인 완료' in text
                assert '세부 처리 내역' not in text
            # A rejected request, a read and an unchanged write must not create work.
            assert client.patch('/persons/missing', json={'unit': '실패'}).status_code == 404
            assert client.get('/persons/worklog-test').status_code == 200
            assert client.patch('/persons/worklog-test', json={'unit': '검증용 부대'}).status_code == 200
            assert len(client.get('/worklogs/today').json()['events']) == 1
            assert client.patch('/persons/worklog-test', json={'unit': '다음 부대'}).status_code == 200
            newer = client.get('/worklogs/today').json()
            assert newer['has_unconfirmed_changes'] and len(newer['events']) == 2
            assert client.post(f'/worklogs/{day}/confirm', json={
                'notes': '', 'expected_event_id': detail['last_event_id'], 'expected_version': detail['version'],
            }).status_code == 409
            saved = client.post(f'/worklogs/{day}/confirm', json={
                'notes': '추가 확인', 'expected_event_id': newer['last_event_id'], 'expected_version': newer['version'],
            }).json()
            assert saved['revisions'][0]['revision'] == 2
            assert client.get(f'/worklogs/{day}/revisions/1/pdf').content == first_pdf
            snapshot = client.get(f'/worklogs/{day}/revisions/2').json()
            assert snapshot['digital'] == saved['digital']
            approved = client.post(f'/worklogs/{day}/approve', json={
                'expected_version': saved['version'], 'expected_event_id': saved['last_event_id'],
            })
            assert approved.status_code == 200, approved.text
            closed = approved.json()
            closed_pdf = client.get(f'/worklogs/{day}/revisions/2/pdf').content
            assert closed['status'] == 'approved'
            assert closed['permissions'] == {'can_edit': False, 'can_approve': False}
            assert client.post(f'/worklogs/{day}/confirm', json={
                'notes': '잠금 후 변경 시도', 'digital': closed['digital'],
                'expected_version': closed['version'], 'expected_event_id': closed['last_event_id'],
            }).status_code == 409

            # A completed business action still succeeds after closing the report.
            assert client.patch('/persons/worklog-test', json={'unit': '결재 후 변경'}).status_code == 200
            same_day = client.get(f'/worklogs/{day}').json()
            assert same_day['digital'] == closed['digital']
            assert same_day['events'] == closed['events']
            assert client.get(f'/worklogs/{day}/revisions/2/pdf').content == closed_pdf
            tomorrow = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
            carried = client.get(f'/worklogs/{tomorrow}').json()
            assert len(carried['events']) == 1
            assert carried['events'][0]['occurred_at'].startswith(day)
            assert carried['events'][0]['date'] == tomorrow
            assert day in json.dumps(carried['digital'], ensure_ascii=False)
            assert carried['population_captured_at'] is None
            future_saved = client.post(f'/worklogs/{tomorrow}/confirm', json={
                'notes': '', 'digital': carried['digital'],
                'expected_version': carried['version'], 'expected_event_id': carried['last_event_id'],
            })
            assert future_saved.status_code == 200, future_saved.text
            with pymupdf.open(stream=client.get(f'/worklogs/{tomorrow}/revisions/1/pdf').content, filetype='pdf') as document:
                assert len(document) == 1
                assert f'이월 업무 발생일: {day}' in document[0].get_text()
    finally:
        engine.dispose()
