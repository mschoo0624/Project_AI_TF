"""Dongdae schedules must never cross unit boundaries."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app import models  # noqa: F401
from user.app.api.unit_schedules import router
from user.app.database import Base, get_db
from user.app.models.user import User
from user.app.services.auth import issue_session
from user.app.unit_database import UnitBase, get_unit_db

NEW = {'date': '2026-12-01', 'title': '월간 회의', 'manager': '담당'}


def _memory_db(base):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    base.metadata.create_all(engine)

    def override():
        with Session(engine) as db:
            yield db

    return engine, override


def _setup():
    engine, override = _memory_db(Base)
    _, unit_override = _memory_db(UnitBase)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = override
    app.dependency_overrides[get_unit_db] = unit_override
    headers = {}
    with Session(engine) as db:
        for name, role, unit in [('chief', 'approver', '310101'), ('clerk', 'scheduler', '310101'),
                                 ('other', 'approver', '310102'), ('audit', 'viewer', '3101'),
                                 ('outside', 'viewer', '9999'), ('nounit', 'approver', '')]:
            user = User(username=name, password_hash='x', role=role, unit_code=unit)
            db.add(user)
            db.flush()
            token, _ = issue_session(db, user)
            headers[name] = {'Authorization': f'Bearer {token}'}
        db.commit()
    return TestClient(app), headers


def test_same_unit_shares_and_other_units_cannot_see_or_edit():
    client, who = _setup()
    created = client.post('/unit-schedules', json={**NEW, 'unit_code': '310102', 'source': '상급부대'}, headers=who['chief'])
    assert created.status_code == 201
    item = created.json()
    # 부대코드와 구분은 서버가 정합니다.
    assert (item['unit_code'], item['source']) == ('310101', '동대 자체')
    assert [row['id'] for row in client.get('/unit-schedules', headers=who['clerk']).json()] == [item['id']]
    assert client.get('/unit-schedules', headers=who['other']).json() == []
    assert client.get('/unit-schedules?unit_code=310101', headers=who['other']).status_code == 403
    assert client.put(f"/unit-schedules/{item['id']}", json=item, headers=who['other']).status_code == 404


def test_login_is_required():
    client, _ = _setup()
    assert client.get('/unit-schedules').status_code == 401
    assert client.post('/unit-schedules', json=NEW).status_code == 401
    assert client.get('/unit-schedules', headers={'Authorization': 'Bearer wrong'}).status_code == 401


def test_audit_reads_only_its_dongdaes_and_cannot_write():
    client, who = _setup()
    client.post('/unit-schedules', json=NEW, headers=who['chief'])
    assert len(client.get('/unit-schedules?unit_code=310101', headers=who['audit']).json()) == 1
    assert client.get('/unit-schedules', headers=who['audit']).status_code == 403
    assert client.get('/unit-schedules?unit_code=310101', headers=who['outside']).status_code == 403
    assert client.post('/unit-schedules', json=NEW, headers=who['audit']).status_code == 403
    assert client.post('/unit-schedules', json=NEW, headers=who['nounit']).status_code == 403
    assert client.get('/unit-schedules', headers=who['nounit']).status_code == 403


def test_stale_update_is_rejected():
    client, who = _setup()
    item = client.post('/unit-schedules', json=NEW, headers=who['chief']).json()
    url = f"/unit-schedules/{item['id']}"
    first = client.put(url, json={**item, 'status': '준비 중'}, headers=who['clerk'])
    assert first.status_code == 200 and first.json()['version'] == 2
    assert client.put(url, json={**item, 'status': '준비 완료'}, headers=who['chief']).status_code == 409
    assert client.get('/unit-schedules', headers=who['chief']).json()[0]['status'] == '준비 중'


def test_schedule_table_is_not_added_to_the_shared_database():
    assert 'unit_schedule' not in Base.metadata.tables
    assert 'unit_schedule' in UnitBase.metadata.tables


def test_blank_values_are_rejected():
    client, who = _setup()
    for change in ({'title': '  '}, {'manager': ''}, {'date': '2026-13-01'}, {'status': '완료'}):
        assert client.post('/unit-schedules', json={**NEW, **change}, headers=who['chief']).status_code == 422
