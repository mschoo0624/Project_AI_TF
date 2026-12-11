"""Optional personnel information uses isolated databases and synthetic inputs."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app import models
from user.app.api.reservists import persons_router, router as reservist_router
from user.app.api.transfers import router as transfer_router
from user.app.database import Base, ensure_person_detail_columns, get_db
from user.app.schemas.person import PersonCreate, PersonProfileUpdate, PersonUpdate


DETAILS = {
    'callup_unit': '가상 소집부대', 'assembly_time': 'M+1일 14시',
    'response_time': '6H 이내', 'address': '가상시 테스트로 1',
}
PERSON = {
    'military_number': '26-900001', 'name': '테스트 인원', 'branch': '육군',
    'rank': '병장', 'unit': '가상 소속부대', 'specialty': '3111101',
    'service_year': 0, 'position': '행정병', 'mobilization_status': '해당없음', 'status': 'active',
}


@pytest.fixture
def environment():
    engine = create_engine('sqlite://', poolclass=StaticPool,
                           connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(persons_router)
    app.include_router(reservist_router)
    app.include_router(transfer_router)

    def database():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        yield client, engine
    engine.dispose()


def subset(data):
    return {key: data[key] for key in DETAILS}


def profile_values(person):
    return {key: person[key] for key in (
        'military_number', 'name', 'unit', 'branch', 'status',
        'mobilization_status', 'position', 'specialty',
    )}


def test_migration_adds_nullable_columns_without_changing_old_information():
    engine = create_engine('sqlite://')
    try:
        with engine.begin() as connection:
            connection.execute(text('CREATE TABLE person (military_number TEXT PRIMARY KEY, name TEXT, specialty TEXT, mobilization_status TEXT)'))
            connection.execute(text('INSERT INTO person VALUES (:id, :name, :specialty, :status)'),
                               {'id': '26-1', 'name': '원래 이름', 'specialty': '3111101', 'status': '동원지정'})
            original = connection.execute(text('SELECT * FROM person')).mappings().one()
            ensure_person_detail_columns(connection)
            columns = {column['name']: column for column in inspect(connection).get_columns('person')}
            added = set(DETAILS) | {'driver_license_class'}
            assert set(columns) == set(original) | added
            assert all(columns[key]['nullable'] and columns[key]['default'] is None for key in added)
            row = connection.execute(text('SELECT * FROM person')).mappings().one()
            assert {key: row[key] for key in original} == dict(original)
            assert subset(row) == dict.fromkeys(DETAILS)
            assert row['driver_license_class'] is None
            connection.execute(text('UPDATE person SET assembly_time=:value'), {'value': 'M+1일 14시'})
            ensure_person_detail_columns(connection)
            assert connection.scalar(text('SELECT assembly_time FROM person')) == 'M+1일 14시'
    finally:
        engine.dispose()


def test_create_and_read_preserve_text_and_unspecified_fields_are_null(environment):
    client, engine = environment
    blank = client.post('/persons', json=PERSON)
    assert blank.status_code == 201, blank.text
    assert subset(blank.json()) == dict.fromkeys(DETAILS)
    filled = client.post('/persons', json={**PERSON, 'military_number': '26-900002', **DETAILS})
    assert filled.status_code == 201, filled.text
    assert subset(filled.json()) == DETAILS
    for path in ('/persons/26-900002', '/reservists/26-900002'):
        assert subset(client.get(path).json()) == DETAILS
    for path in ('/persons', '/persons/roster', '/reservists'):
        response = client.get(path)
        assert response.status_code == 200, response.text
        row = next(row for row in response.json() if row['military_number'] == '26-900002')
        assert subset(row) == DETAILS
    with Session(engine) as db:
        saved = db.get(models.Person, '26-900002')
        assert {key: getattr(saved, key) for key in DETAILS} == DETAILS
        assert saved.specialty == PERSON['specialty']
        assert saved.mobilization_status == PERSON['mobilization_status']


def test_patch_omission_preserves_values_and_explicit_empty_input_clears_them(environment):
    client, _ = environment
    assert client.post('/persons', json={**PERSON, **DETAILS}).status_code == 201
    path = '/persons/' + PERSON['military_number']
    kept = client.patch(path, json={'name': '이름만 수정'})
    assert kept.status_code == 200, kept.text
    assert subset(kept.json()) == DETAILS
    changed = client.patch(path, json={'assembly_time': ' M+2일 09시 ', 'response_time': '12H 이내'})
    assert changed.status_code == 200, changed.text
    assert changed.json()['assembly_time'] == 'M+2일 09시'
    assert changed.json()['response_time'] == '12H 이내'
    cleared = client.patch(path, json={'callup_unit': None, 'assembly_time': '', 'response_time': '  ', 'address': None})
    assert cleared.status_code == 200, cleared.text
    assert subset(cleared.json()) == dict.fromkeys(DETAILS)


def test_profile_edit_number_change_and_clear_preserve_other_information(environment):
    client, _ = environment
    created = client.post('/persons', json=PERSON)
    assert created.status_code == 201, created.text
    original = created.json()
    path = '/persons/' + PERSON['military_number'] + '/profile'
    filled = client.patch(path, json={**profile_values(original), **DETAILS})
    assert filled.status_code == 200, filled.text
    assert subset(filled.json()) == DETAILS
    renamed = client.patch(path, json={**profile_values(original), 'military_number': '26-900003'})
    assert renamed.status_code == 200, renamed.text
    assert subset(renamed.json()) == DETAILS
    for key in ('rank', 'service_year', 'squad_id'):
        assert renamed.json()[key] == original[key]
    cleared = client.patch('/persons/26-900003/profile', json={
        **profile_values(renamed.json()), **dict.fromkeys(DETAILS, ''),
    })
    assert cleared.status_code == 200, cleared.text
    assert subset(cleared.json()) == dict.fromkeys(DETAILS)


@pytest.mark.parametrize('field,limit', [('callup_unit', 100), ('assembly_time', 100), ('response_time', 100), ('address', 255)])
def test_create_update_and_profile_apply_same_length_limits(field, limit):
    for schema, values in ((PersonCreate, PERSON), (PersonUpdate, {}),
                           (PersonProfileUpdate, profile_values(PERSON))):
        assert schema.model_validate({**values, field: '가' * limit}).model_dump()[field] == '가' * limit
        with pytest.raises(ValidationError):
            schema.model_validate({**values, field: '가' * (limit + 1)})


def test_transfer_submission_and_confirmation_keep_new_fields(environment):
    client, engine = environment
    with Session(engine) as db:
        db.add(models.Squad(name='가상 분대'))
        db.commit()
    person = {**PERSON, **DETAILS, 'service_year': 1, 'mobilization_status': '동원미지정'}
    submitted = client.post('/transfers', json={'person': person, 'training_records': []})
    assert submitted.status_code == 201, submitted.text
    assert subset(submitted.json()['person_details']) == DETAILS
    identifier = submitted.json()['id']
    confirmed = client.patch(f'/transfers/{identifier}/confirm')
    assert confirmed.status_code == 200, confirmed.text
    assert subset(confirmed.json()['person_details']) == DETAILS
    assert subset(client.get('/persons/' + PERSON['military_number']).json()) == DETAILS
    with Session(engine) as db:
        assert len(db.scalars(select(models.Person)).all()) == 1
