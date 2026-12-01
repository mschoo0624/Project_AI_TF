from datetime import date, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from user.app import models
from user.app.api.travel import router
from user.app.database import get_db
from user.app.models.audit_log import AuditLog
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.travel_record import TravelRecord
from user.app.models.user import User
from user.app.services import travel, travel_tasks
from user.app.services.auth import require_approver, require_scheduler
from user.app.worklog.middleware import WorkLogMiddleware
from user.app.worklog.router import router as worklog_router


def make_client(monkeypatch, people, role='scheduler'):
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
    for dependency in (require_scheduler, require_approver):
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
