from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from user.app import models
from user.app.api.travel import router
from user.app.database import get_db
from user.app.models.assignment import Assignment
from user.app.models.audit_log import AuditLog
from user.app.models.education import Education
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.models.travel import TravelDecision
from user.app.models.travel_record import TravelRecord
from user.app.models.user import User
from user.app.services import travel, travel_tasks
from user.app.services.auth import issue_session, require_approver, require_authenticated_approver, require_scheduler
from user.app.worklog.middleware import WorkLogMiddleware
from user.app.worklog.router import router as worklog_router


def make_client(monkeypatch, people, role='scheduler', real_auth=False):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    models.Person.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions() as db:
        db.add_all(people)
        db.commit()
    app = FastAPI()
    app.include_router(router)
    app.include_router(worklog_router)
    app.add_middleware(WorkLogMiddleware, session_factory=sessions)

    def database():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = database
    overridden = (require_scheduler,) if real_auth else (require_scheduler, require_approver, require_authenticated_approver)
    for dependency in overridden:
        app.dependency_overrides[dependency] = lambda: User(username='담당자', password_hash='', role=role,
                                                            is_active=True, unit_code='', position='')
    recalculated = []
    real = travel.recalculate_person
    for module in (travel, travel_tasks):
        monkeypatch.setattr(module, 'recalculate_person',
                            lambda db, person_id, *args, **kwargs: recalculated.append((person_id, args[1])) or real(db, person_id, *args, **kwargs))
    return TestClient(app), sessions, recalculated


def person(number, status='active', name='가상인원'):
    return Person(military_number=number, name=name, branch='육군', rank='병장', service_year=2,
                  position='소총수', status=status, mobilization_status='동원지정')


def trip(number, name='가상인원', **extra):
    return {'military_number': number, 'name': name, 'country': '미국', 'departure_date': '2026-03-01',
            'expected_return_date': '2026-12-01', **extra}


def long_trip(number, **extra):
    # 오늘까지 400일째 국외 → 365일 보류 대상
    start = travel_tasks.today_korea() - timedelta(days=399)
    return trip(number, departure_date=start.isoformat(), expected_return_date=None, **extra)


def confirm(client, task_type):
    tasks = client.get('/travel-records/overview').json()['tasks']
    task = next(item for item in tasks if item['type'] == task_type)
    response = client.post('/travel-records/tasks/confirm', json={'key': task['key'], 'signature': task['signature']})
    assert response.status_code == 200, response.text


def test_dates_and_confirmations_flow_into_person_status_audit_and_worklog(monkeypatch):
    client, sessions, recalculated = make_client(monkeypatch, [person('t-1', status='on_leave')])
    with client:
        created = client.post('/travel-records', json=long_trip('t-1'))
        assert created.status_code == 201, created.text
        record = created.json()
        assert record['status'] == '출국자' and record['person_status'] == 'overseas'

        confirm(client, 'hold')
        held = client.get('/travel-records').json()[0]
        assert held['status'] == '보류자' and held['person_status'] == '보류'

        # 귀국일을 입력해도 보류해소를 확정하기 전까지는 보류 상태입니다.
        returned = {**long_trip('t-1'), 'actual_return_date': travel_tasks.today_korea().isoformat()}
        updated = client.put(f"/travel-records/{record['id']}", json=returned)
        assert updated.status_code == 200, updated.text
        assert updated.json()['person_status'] == '보류'
        confirm(client, 'release')
        final = client.get('/travel-records').json()[0]
        assert final['status'] == '귀국자' and final['person_status'] == 'on_leave'

        events = client.get('/worklogs/today').json()['events']
        assert [event['category'] for event in events] == ['travel'] * 4
        assert events[0]['people'][0]['name'] == '가상인원'

    with sessions() as db:
        assert db.scalars(select(Postponement)).all() == []  # 결재 대기 신청은 만들지 않습니다.
        audits = db.scalars(select(AuditLog).where(AuditLog.table_name == 'travel_record').order_by(AuditLog.id)).all()
        assert [row.action for row in audits] == ['travel.create', 'travel.confirm', 'travel.update', 'travel.confirm']
        assert audits[-1].entity_key == 't-1' and '"person_status": "on_leave"' in audits[-1].after_data
    assert len(recalculated) == 4 and all(number == 't-1' for number, _ in recalculated)


def test_return_keeps_existing_hold_status_and_manual_changes(monkeypatch):
    client, sessions, _ = make_client(monkeypatch, [person('t-2', status='보류'), person('t-3')])
    with sessions() as db:
        db.add(Postponement(person_id='t-2', type='hold', reason='기존 보류', category='policy.x',
                            status='approved', training_year=2))
        db.commit()
    today = travel_tasks.today_korea().isoformat()
    with client:
        first = client.post('/travel-records', json=trip('t-2')).json()
        assert first['person_status'] == 'overseas'
        back = client.put(f"/travel-records/{first['id']}", json=trip('t-2', actual_return_date=today)).json()
        assert back['status'] == '귀국자' and back['person_status'] == '보류'

        second = client.post('/travel-records', json=trip('t-3')).json()
        with sessions() as db:
            db.get(Person, 't-3').status = 'inactive'
            db.commit()
        back = client.put(f"/travel-records/{second['id']}", json=trip('t-3', actual_return_date=today)).json()
        assert back['person_status'] == 'inactive'
    with sessions() as db:
        assert [(row.status, row.reason) for row in db.scalars(select(Postponement))] == [('approved', '기존 보류')]


def test_delete_restores_status_and_confirm_replaces_pending_request(monkeypatch):
    client, sessions, _ = make_client(monkeypatch, [person('t-5')])
    with client:
        record = client.post('/travel-records', json=trip('t-5')).json()
        assert client.delete(f"/travel-records/{record['id']}").status_code == 200
        record = client.post('/travel-records', json=long_trip('t-5')).json()
        with sessions() as db:
            assert db.get(Person, 't-5').status == 'overseas'
            # 이전 방식(상태 선택)에서 남은 결재 대기 신청
            pending = Postponement(person_id='t-5', type='hold', reason='국외 체류', category='국외체류', status='pending')
            db.add(pending)
            db.flush()
            db.get(TravelRecord, record['id']).hold_postponement_id = pending.id
            db.commit()
        confirm(client, 'hold')
        assert client.delete(f"/travel-records/{record['id']}").status_code == 409
    with sessions() as db:
        assert [row.status for row in db.scalars(select(Postponement))] == ['revoked']
        assert db.get(Person, 't-5').status == '보류'


def test_rejects_viewer_mismatch_and_second_open_trip_without_changes(monkeypatch):
    client, sessions, _ = make_client(monkeypatch, [person('t-4')], role='viewer')
    with client:
        assert client.post('/travel-records', json=trip('t-4')).status_code == 403
    client, sessions, _ = make_client(monkeypatch, [person('t-4')])
    with client:
        assert client.post('/travel-records', json=trip('t-4', name='다른사람')).status_code == 422
        assert client.post('/travel-records', json=trip('missing')).status_code == 404
        assert client.post('/travel-records', json=trip('t-4')).status_code == 201
        assert client.post('/travel-records', json=trip('t-4')).status_code == 409
    with sessions() as db:
        assert len(db.scalars(select(TravelRecord)).all()) == 1
        assert db.get(Person, 't-4').status == 'overseas'


def _returned_trip_with_training(sessions, number):
    """올해 끝난 짧은 체류와 그 기간의 예정 훈련 → 백엔드가 '연기' 처리할 일로 분류합니다."""
    today = travel_tasks.today_korea()
    start, end, training = today - timedelta(days=3), today - timedelta(days=1), today - timedelta(days=2)
    if start.year != today.year:
        pytest.skip('연초에는 올해 안의 지난 체류 기간을 만들 수 없습니다.')
    with sessions() as db:
        db.add(Education(person_id=number, education_year=2, training_year=training.year, scheduled_date=training,
                         training_type='기본훈련', training_round=1, attendance_status='scheduled'))
        db.commit()
    return trip(number, departure_date=start.isoformat(), expected_return_date=None,
                actual_return_date=end.isoformat())


def _place_in_squad(sessions, number):
    with sessions() as db:
        squad = Squad(name='1분대')
        db.add(squad)
        db.flush()
        company = OrganizationNode(kind='company', name='1중대')
        db.add(company)
        db.flush()
        db.add(OrganizationNode(kind='squad', name='1분대', parent_id=company.id, squad_id=squad.id))
        db.get(Person, number).squad_id = squad.id
        db.add(Assignment(person_id=number, squad_id=squad.id, assigned_date=date.today(), status='assigned'))
        db.commit()
        return squad.id


def test_task_groups_follow_backend_classification(monkeypatch):
    client, sessions, _ = make_client(monkeypatch, [person('h-1', name='보류인'), person('d-1', name='연기인')])
    with client:
        assert client.post('/travel-records', json=long_trip('h-1', name='보류인')).status_code == 201
        created = client.post('/travel-records', json=_returned_trip_with_training(sessions, 'd-1') | {'name': '연기인'})
        assert created.status_code == 201, created.text
        tasks = client.get('/travel-records/overview').json()['tasks']
    groups = {(task['name'], task['type'], task['group']) for task in tasks}
    assert ('보류인', 'hold', 'hold') in groups
    assert ('연기인', 'defer', 'defer') in groups
    hold = next(task for task in tasks if task['type'] == 'hold')
    assert hold['reason'].startswith('국외 체류 ') and f"기준 {travel_tasks.rules.HOLD_MIN_DAYS}일" in hold['reason']
    assert all(task['group'] == travel_tasks.TASK_GROUPS.get(task['type'], 'other') for task in tasks)


def test_preview_reports_squad_release_without_writing_and_confirm_releases(monkeypatch):
    client, sessions, _ = make_client(monkeypatch, [person('d-2')])
    squad_id = _place_in_squad(sessions, 'd-2')
    with client:
        assert client.post('/travel-records', json=_returned_trip_with_training(sessions, 'd-2')).status_code == 201
        with sessions() as db:
            assert db.get(Person, 'd-2').squad_id == squad_id
            audit_count = len(db.scalars(select(AuditLog)).all())
        task = next(item for item in client.get('/travel-records/overview').json()['tasks'] if item['type'] == 'defer')
        assert task['squad_id'] == squad_id and task['squad_label'] == '1중대 > 1분대'

        preview = client.post('/travel-records/tasks/preview', json={'key': task['key'], 'signature': task['signature']})
        assert preview.status_code == 200, preview.text
        body = preview.json()
        assert body['will_release'] is True and body['squad_label'] == '1중대 > 1분대'
        assert '연기' in body['release_reason']
        with sessions() as db:  # 미리보기는 아무것도 저장하지 않습니다.
            assert db.get(Person, 'd-2').squad_id == squad_id
            assert db.scalars(select(TravelDecision)).all() == []
            assert db.scalars(select(Postponement)).all() == []
            assert len(db.scalars(select(AuditLog)).all()) == audit_count

        stale = client.post('/travel-records/tasks/preview', json={'key': task['key'], 'signature': 'old'})
        assert stale.status_code == 409
        confirm(client, 'defer')
    with sessions() as db:
        assert db.get(Person, 'd-2').squad_id is None
        actions = [row.action for row in db.scalars(select(AuditLog).order_by(AuditLog.id))]
        assert 'travel.confirm' in actions and 'assignment.release_ineligible' in actions
        assert [row.type for row in db.scalars(select(Postponement))] == ['delay']


def test_confirm_requires_an_authenticated_approver(monkeypatch):
    client, sessions, _ = make_client(monkeypatch, [person('h-2')], real_auth=True)
    with sessions() as db:
        tokens = {}
        for role in ('scheduler', 'approver'):
            user = User(username=f'dev-{role}', password_hash='', role=role, is_active=True, unit_code='', position='')
            db.add(user)
            db.flush()
            tokens[role] = {'Authorization': f'Bearer {issue_session(db, user)[0]}'}
        db.commit()
    with client:
        assert client.post('/travel-records', json=long_trip('h-2')).status_code == 201
        task = next(item for item in client.get('/travel-records/overview').json()['tasks'] if item['type'] == 'hold')
        payload = {'key': task['key'], 'signature': task['signature']}
        for path in ('/travel-records/tasks/preview', '/travel-records/tasks/confirm'):
            assert client.post(path, json=payload).status_code == 401
            assert client.post(path, json=payload, headers=tokens['scheduler']).status_code == 403
        with sessions() as db:
            assert db.scalars(select(TravelDecision)).all() == []
        assert client.post('/travel-records/tasks/preview', json=payload, headers=tokens['approver']).status_code == 200
        assert client.post('/travel-records/tasks/confirm', json=payload, headers=tokens['approver']).status_code == 200
        decision = client.get('/travel-records/people/h-2').json()['decisions'][0]
        assert client.post(f"/travel-records/decisions/{decision['id']}/cancel", json={'note': '오류'},
                           headers=tokens['scheduler']).status_code == 403
    with sessions() as db:
        audit = db.scalars(select(AuditLog).where(AuditLog.action == 'travel.confirm')).one()
        assert audit.actor_label == 'dev-approver' and audit.user_id is not None
        assert db.scalars(select(TravelDecision)).one().decided_by == 'dev-approver'
