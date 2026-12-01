from datetime import date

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
from user.app.services import travel
from user.app.services.auth import require_scheduler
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
    app.dependency_overrides[require_scheduler] = lambda: User(username='담당자', password_hash='', role=role,
                                                               is_active=True, unit_code='', position='')
    recalculated = []
    real = travel.recalculate_person
    monkeypatch.setattr(travel, 'recalculate_person',
                        lambda db, person_id, *args, **kwargs: recalculated.append((person_id, args[1])) or real(db, person_id, *args, **kwargs))
    return TestClient(app), sessions, recalculated


def person(number, status='active', name='가상인원'):
    return Person(military_number=number, name=name, branch='육군', rank='병장', service_year=2,
                  position='소총수', status=status, mobilization_status='동원지정')


def trip(number, name='가상인원', **extra):
    return {'military_number': number, 'name': name, 'country': '미국', 'departure_date': '2026-03-01',
            'expected_return_date': '2026-12-01', **extra}


def test_status_changes_flow_into_person_hold_request_audit_and_worklog(monkeypatch):
    client, sessions, recalculated = make_client(monkeypatch, [person('t-1', status='on_leave')])
    with client:
        created = client.post('/travel-records', json=trip('t-1'))
        assert created.status_code == 201, created.text
        record = created.json()
        assert record['status'] == '출국자' and record['person_status'] == 'overseas'

        held = client.patch(f"/travel-records/{record['id']}/status", json={'status': '보류자'}).json()
        assert held['person_status'] == '보류' and held['hold_postponement_id'] is not None
        # Going back and forth must not stack duplicate hold requests.
        client.patch(f"/travel-records/{record['id']}/status", json={'status': '출국자'})
        client.patch(f"/travel-records/{record['id']}/status", json={'status': '보류자'})

        returned = client.patch(f"/travel-records/{record['id']}/status", json={'status': '귀국자'}).json()
        assert returned['person_status'] == 'on_leave'
        assert returned['actual_return_date'] is not None

        events = client.get('/worklogs/today').json()['events']
        assert [event['category'] for event in events] == ['travel'] * 5
        assert events[0]['people'][0]['name'] == '가상인원'

    with sessions() as db:
        requests = db.scalars(select(Postponement)).all()
        assert [(row.type, row.status, row.category, row.start_date) for row in requests] == [
            ('hold', 'pending', travel.HOLD_CATEGORY, date(2026, 3, 1))]
        audits = db.scalars(select(AuditLog).where(AuditLog.table_name == 'travel_record').order_by(AuditLog.id)).all()
        assert [row.action for row in audits] == ['travel.create'] + ['travel.status'] * 4
        assert audits[-1].entity_key == 't-1' and '"person_status": "on_leave"' in audits[-1].after_data
    assert len(recalculated) == 5 and all(number == 't-1' for number, _ in recalculated)


def test_return_restores_existing_approved_hold_and_keeps_manual_changes(monkeypatch):
    client, sessions, _ = make_client(monkeypatch, [person('t-2', status='보류'), person('t-3')])
    with sessions() as db:
        db.add(Postponement(person_id='t-2', type='hold', reason='기존 보류', category='policy.x',
                            status='approved', training_year=2))
        db.commit()
    with client:
        first = client.post('/travel-records', json=trip('t-2')).json()
        held = client.patch(f"/travel-records/{first['id']}/status", json={'status': '보류자'}).json()
        assert held['hold_postponement_id'] is None  # existing approved hold already covers it
        assert client.patch(f"/travel-records/{first['id']}/status", json={'status': '귀국자'}).json()['person_status'] == '보류'

        second = client.post('/travel-records', json=trip('t-3')).json()
        with sessions() as db:
            db.get(Person, 't-3').status = 'inactive'
            db.commit()
        assert client.patch(f"/travel-records/{second['id']}/status", json={'status': '귀국자'}).json()['person_status'] == 'inactive'
    with sessions() as db:
        assert [(row.status, row.reason) for row in db.scalars(select(Postponement))] == [('approved', '기존 보류')]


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
