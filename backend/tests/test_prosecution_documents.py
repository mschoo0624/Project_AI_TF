"""Complaint persistence uses synthetic records in a temporary SQLite database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import hashlib
import json
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from user.app import models
from user.app.api.prosecution_documents import router
from user.app.database import get_db
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.prosecution_document import ProsecutionDocument, ProsecutionDocumentCounter
from user.app.models.training_schedule import TrainingSchedule, TrainingSession
from user.app.schemas.prosecution_document import DraftCreate
from user.app.services import prosecution_defaults, prosecution_documents
from user.app.services.auth import get_current_user
from user.app.services.prosecution_defaults import korea_today
from user.app.services.prosecution_draft import draft_sources


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monkeypatch.setattr(prosecution_defaults, 'korea_today', lambda: date(2026, 12, 1))
    path = tmp_path / 'complaints.sqlite3'
    engine = create_engine(f'sqlite:///{path}', connect_args={'check_same_thread': False})
    models.Person.metadata.create_all(engine)
    with engine.begin() as connection:
        prosecution_defaults.seed_unit_settings(connection)
    with Session(engine) as db:
        db.add_all([
            Person(military_number='test-001', name='가상대상자', branch='육군', rank='병장',
                   service_year=3, mobilization_status='동원미지정'),
            Person(military_number='test-002', name='다른사람', branch='육군', rank='병장',
                   service_year=3, mobilization_status='동원미지정'),
        ])
        db.flush()
        for owner in ('test-001', 'test-002'):
            db.add_all([Education(person_id=owner, education_year=3, training_year=2020,
                                  scheduled_date=date(2020, month, 1), training_type='동원훈련Ⅱ형',
                                  training_round=month, attendance_status='무단불참', confirmed_by='test-reviewer')
                        for month in (1, 2, 3)])
        db.commit()
        ids = list(db.scalars(select(Education.id).where(Education.person_id == 'test-001')).all())
        other_id = db.scalar(select(Education.id).where(Education.person_id == 'test-002'))
        snapshot = draft_sources(db, db.get(Person, 'test-001'))['records']
    app = FastAPI()
    app.include_router(router)
    def dependency():
        with Session(engine) as db:
            yield db
    app.dependency_overrides[get_db] = dependency
    app.dependency_overrides[get_current_user] = lambda: models.User(
        id=1, username='test-reviewer', unit_code='1234', role='approver', is_active=True,
    )
    payload = {
        'id': str(uuid4()), 'person_id': 'test-001', 'training_record_ids': ids,
        'training_snapshot': snapshot,
        'fields': {'name': '가상대상자', 'military_number': 'test-001', 'number': '가상-001',
                   'summary': '자동 입력한 내용과 담당자 작성 내용', 'reason': '', 'birth_digits': ''},
    }
    with TestClient(app) as client:
        yield client, engine, path, payload, other_id
    engine.dispose()


def test_create_list_reload_and_reopen_database(environment):
    client, engine, path, payload, _ = environment
    response = client.post('/prosecution-documents', json=payload)
    assert response.status_code == 201, response.text
    saved = response.json()
    assert saved['version'] == 1
    assert saved['created_at'].endswith('+00:00')
    assert saved['training_snapshot'][0]['dates'] == ['2020-01-01']
    assert saved['training_record_ids'] == payload['training_record_ids']
    assert client.get('/prosecution-documents/' + saved['id']).json() == saved
    listed = client.get('/prosecution-documents').json()
    assert len(listed) == 1 and listed[0]['name'] == '가상대상자'
    assert listed[0]['document_number'] == '2026-01호'
    # A new engine/session proves persistence outside the request and its connection.
    reopened = create_engine(f'sqlite:///{path}')
    with Session(reopened) as db:
        row = db.get(ProsecutionDocument, saved['id'])
        assert row is not None and '담당자 작성 내용' in row.fields_json
        assert db.get(Person, 'test-001').name == '가상대상자'
        assert set(db.scalars(select(Education.attendance_status))) == {'무단불참'}
        following = prosecution_documents.create_document(
            db, DraftCreate.model_validate({**payload, 'id': str(uuid4())}), 'test-reviewer', unit_code='1234',
        )
        assert following['fields']['number'] == '2026-02호'
        assert db.get(ProsecutionDocumentCounter, 2026).last_number == 2
    reopened.dispose()


def test_linked_training_details_are_saved_and_changes_require_refresh(environment):
    client, engine, _, payload, _ = environment
    with Session(engine) as db:
        schedule = TrainingSchedule(title='가상 연동 훈련', training_type='동원훈련Ⅱ형',
                                    training_round=1, service_year=3)
        schedule.sessions = [TrainingSession(day_number=1, session_date=date(2020, 1, 1), credited_hours=8)]
        db.add(schedule)
        record = db.get(Education, payload['training_record_ids'][0])
        record.schedule = schedule
        record.confirmed_at = datetime(2020, 1, 2, 3, 4)
        db.commit()
        payload['training_snapshot'] = draft_sources(db, db.get(Person, 'test-001'))['records']
        schedule_id = schedule.id
    saved = client.post('/prosecution-documents', json=payload)
    assert saved.status_code == 201, saved.text
    snapshot = saved.json()['training_snapshot'][0]
    assert snapshot['schedule_title'] == '가상 연동 훈련'
    assert snapshot['scheduled_hours'] == 8 and snapshot['completed_hours'] == 0
    assert snapshot['training_year'] == 2020
    assert snapshot['confirmed_at'] == '2020-01-02T03:04:00+00:00'
    with Session(engine) as db:
        schedule = db.get(TrainingSchedule, schedule_id)
        schedule.title = '수정된 연동 훈련'
        schedule.sessions[0].credited_hours = 4
        db.commit()
    stale = {**payload, 'id': str(uuid4())}
    rejected = client.post('/prosecution-documents', json=stale)
    assert rejected.status_code == 409
    # Saved documents keep their original facts even when linked data later changes.
    reopened = client.get('/prosecution-documents/' + saved.json()['id']).json()
    assert reopened['training_snapshot'][0] == snapshot


def test_full_unit_path_allows_1500_characters_and_rejects_longer(environment):
    client, _, _, payload, _ = environment
    payload['fields']['reserve_unit'] = '부대' * 750
    response = client.post('/prosecution-documents', json=payload)
    assert response.status_code == 201, response.text
    assert response.json()['fields']['reserve_unit'] == payload['fields']['reserve_unit']
    payload['fields']['reserve_unit'] += '명'
    rejected = client.put('/prosecution-documents/' + response.json()['id'], json={
        'version': 1, 'fields': payload['fields'],
    })
    assert rejected.status_code == 422


def test_older_saved_snapshots_remain_readable_and_editable(environment):
    client, engine, _, payload, _ = environment
    saved = client.post('/prosecution-documents', json=payload).json()
    old_keys = {'id', 'training_type', 'training_round', 'service_year', 'dates',
                'attendance_status', 'confirmed_by'}
    old_snapshot = [{key: value for key, value in item.items() if key in old_keys}
                    for item in saved['training_snapshot']]
    with Session(engine) as db:
        row = db.get(ProsecutionDocument, saved['id'])
        row.training_snapshot_json = json.dumps(old_snapshot, ensure_ascii=False)
        db.commit()
    reopened = client.get('/prosecution-documents/' + saved['id'])
    assert reopened.status_code == 200
    assert reopened.json()['training_snapshot'] == old_snapshot
    edited = client.put('/prosecution-documents/' + saved['id'], json={
        'version': 1, 'fields': {**saved['fields'], 'reason': '이전 문서 수정'},
    })
    assert edited.status_code == 200
    assert edited.json()['training_snapshot'] == old_snapshot


def test_duplicate_create_is_idempotent_but_changed_payload_conflicts(environment):
    client, engine, _, payload, _ = environment
    first = client.post('/prosecution-documents', json=payload)
    second = client.post('/prosecution-documents', json=payload)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    changed = {**payload, 'fields': {**payload['fields'], 'summary': '다른 내용'}}
    assert client.post('/prosecution-documents', json=changed).status_code == 409
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(ProsecutionDocument)) == 1


@pytest.mark.parametrize('hash_version', ['complete', 'before_unit_settings', 'before_automatic_repeat'])
def test_legacy_creation_hash_retry_keeps_snapshot_and_missing_unit(environment, hash_version):
    client, engine, _, payload, _ = environment
    saved = client.post('/prosecution-documents', json=payload).json()
    validated = DraftCreate.model_validate(payload)
    fields = validated.fields
    if hash_version != 'complete':
        excluded = {'number', 'commander', 'complainant_address', 'office_phone', 'mobile_phone'}
        if hash_version == 'before_automatic_repeat':
            excluded.add('police')
        fields = {key: value for key, value in fields.items()
                  if key not in excluded}
    previous_content = {
        'person_id': validated.person_id, 'fields': fields,
        'training_record_ids': validated.training_record_ids,
        'training_snapshot': sorted((item.model_dump() for item in validated.training_snapshot), key=lambda item: item['id']),
    }
    with Session(engine) as db:
        row = db.get(ProsecutionDocument, saved['id'])
        row.unit_code = None
        row.creation_hash = hashlib.sha256(prosecution_documents._encode(previous_content).encode('utf-8')).hexdigest()
        db.commit()
    retried = client.post('/prosecution-documents', json=payload)
    assert retried.status_code == 201
    assert retried.json() == {**saved, 'unit_code': None}
    with Session(engine) as db:
        assert db.get(ProsecutionDocumentCounter, 2026).last_number == 1


def test_changed_source_rejects_first_save_but_not_completed_request_retry(environment):
    client, engine, _, payload, _ = environment
    with Session(engine) as db:
        record = db.get(Education, payload['training_record_ids'][0])
        record.scheduled_date = date(2020, 1, 5)
        record.confirmed_by = 'different-reviewer'
        db.commit()
    rejected = client.post('/prosecution-documents', json=payload)
    assert rejected.status_code == 409
    assert '작성 근거가 변경' in rejected.json()['detail']
    assert client.get('/prosecution-documents').json() == []
    with Session(engine) as db:
        payload['training_snapshot'] = draft_sources(db, db.get(Person, 'test-001'))['records']
    saved = client.post('/prosecution-documents', json=payload)
    assert saved.status_code == 201
    with Session(engine) as db:
        for record in db.scalars(select(Education)):
            record.attendance_status = 'completed'
        db.commit()
    retried = client.post('/prosecution-documents', json=payload)
    assert retried.status_code == 201
    assert retried.json() == saved.json()


@pytest.mark.parametrize('excluded', [set(), {'number', 'commander', 'complainant_address', 'office_phone', 'mobile_phone'},
                                     prosecution_defaults.SERVER_OWNED_FIELDS - {'repeat'}, prosecution_defaults.SERVER_OWNED_FIELDS])
def test_committed_request_retry_before_notice_facts_does_not_change_document(environment, excluded):
    client, engine, _, payload, _ = environment
    saved = client.post('/prosecution-documents', json=payload).json()
    new_keys = {'location', 'delivered_at', 'recipient', 'deliverer', 'absence_reason', 'postponement_approved'}
    old_snapshot = [{key: value for key, value in item.items() if key not in new_keys}
                    for item in payload['training_snapshot']]
    old_payload = {**payload, 'training_snapshot': old_snapshot}
    content = {
        'person_id': payload['person_id'],
        'fields': {key: value for key, value in DraftCreate.model_validate(payload).fields.items() if key not in excluded},
        'training_record_ids': payload['training_record_ids'], 'training_snapshot': old_snapshot,
    }
    with Session(engine) as db:
        row = db.get(ProsecutionDocument, saved['id'])
        row.training_snapshot_json = prosecution_documents._encode(old_snapshot)
        row.creation_hash = hashlib.sha256(prosecution_documents._encode(content).encode('utf-8')).hexdigest()
        db.commit()
    retried = client.post('/prosecution-documents', json=old_payload)
    assert retried.status_code == 201, retried.text
    assert retried.json() == {**saved, 'training_snapshot': old_snapshot}
    changed_snapshot = [{**item, 'recipient': '다른 수령자'} for item in old_snapshot]
    assert client.post('/prosecution-documents', json={**old_payload, 'training_snapshot': changed_snapshot}).status_code == 409
    with Session(engine) as db:
        assert db.get(ProsecutionDocumentCounter, 2026).last_number == 1


def test_update_rejects_stale_version_and_preserves_original_training(environment):
    client, engine, _, payload, _ = environment
    saved = client.post('/prosecution-documents', json=payload).json()
    # Historical saved documents remain available after attendance/eligibility changes.
    with Session(engine) as db:
        for record in db.scalars(select(Education)):
            record.attendance_status = 'completed'
        db.commit()
    updated_fields = {**saved['fields'], 'reason': '담당자 수정내용'}
    update_payload = {'version': saved['version'], 'fields': updated_fields}
    response = client.put('/prosecution-documents/' + saved['id'], json=update_payload)
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated['version'] == 2
    assert updated['fields']['reason'] == '담당자 수정내용'
    assert updated['training_snapshot'] == saved['training_snapshot']
    assert updated['created_at'] == saved['created_at']
    assert client.put('/prosecution-documents/' + saved['id'], json=update_payload).status_code == 409
    assert client.get('/prosecution-documents/' + saved['id']).json()['fields']['reason'] == '담당자 수정내용'


def test_create_rejects_another_person_training(environment):
    client, _, _, payload, other_id = environment
    payload['training_record_ids'] = [other_id]
    assert client.post('/prosecution-documents', json=payload).status_code == 409
    assert client.get('/prosecution-documents').json() == []


@pytest.mark.parametrize('field,value', [
    ('birth_digits', '010101-1234567'), ('unexpected', 'value'),
    ('summary', 'x' * 6001), ('repeat', 'unknown'), ('name', 123),
])
def test_rejects_invalid_field_values(environment, field, value):
    client, _, _, payload, _ = environment
    payload['fields'][field] = value
    assert client.post('/prosecution-documents', json=payload).status_code == 422


def test_identity_immutable_and_missing_document_is_404(environment):
    client, _, _, payload, _ = environment
    saved = client.post('/prosecution-documents', json=payload).json()
    fields = {**saved['fields'], 'military_number': 'test-002'}
    assert client.put('/prosecution-documents/' + saved['id'], json={'fields': fields, 'version': 1}).status_code == 422
    assert client.get('/prosecution-documents/' + str(uuid4())).status_code == 404
    assert client.get('/prosecution-documents/not-a-uuid').status_code == 422


def test_common_fields_are_server_owned_and_retries_ignore_preview_values(environment):
    client, engine, _, payload, _ = environment
    expected = {
        'commander': '김민준', 'complainant_address': '전남광주 북구 설죽로 447',
        'office_phone': '062-1231-2312', 'mobile_phone': '010-1231-2312', 'police': '광주북부경찰서',
    }
    payload['fields'].update({key: '임의 변경' for key in expected})
    saved = client.post('/prosecution-documents', json=payload).json()
    assert {key: saved['fields'][key] for key in expected} == expected
    assert saved['fields']['number'] == '2026-01호'
    # Refreshing a preview, crossing a year, or receiving server-populated fields
    # must not turn a response-loss retry into a second save or a conflict.
    retried = {**payload, 'fields': {**saved['fields'], 'number': '2027-02호'}}
    response = client.post('/prosecution-documents', json=retried)
    assert response.status_code == 201 and response.json() == saved
    updated = client.put('/prosecution-documents/' + saved['id'], json={
        'version': 1, 'fields': {**payload['fields'], 'number': '2027-99호', 'reason': '수정'},
    })
    assert updated.status_code == 200
    assert updated.json()['fields']['number'] == '2026-01호'
    assert {key: updated.json()['fields'][key] for key in expected} == expected
    with Session(engine) as db:
        assert db.get(ProsecutionDocumentCounter, 2026).last_number == 1
    following = client.post('/prosecution-documents', json={**payload, 'id': str(uuid4())})
    assert following.json()['fields']['number'] == '2026-02호'


def test_preview_does_not_reserve_number_or_create_counter(environment):
    client, engine, _, payload, _ = environment
    with Session(engine) as db:
        person = db.get(Person, payload['person_id'])
        for _ in range(3):
            preview = draft_sources(db, person, unit_code='1234')['document_defaults']
            assert preview['number'] == '2026-01호'
            assert preview['commander'] == '김민준'
            assert preview['complainant_address'] == '전남광주 북구 설죽로 447'
            assert preview['office_phone'] == '062-1231-2312'
            assert preview['mobile_phone'] == '010-1231-2312'
        assert db.scalar(select(func.count()).select_from(ProsecutionDocumentCounter)) == 0
    assert client.post('/prosecution-documents', json=payload).json()['fields']['number'] == '2026-01호'
    with Session(engine) as db:
        assert draft_sources(db, db.get(Person, payload['person_id']))['document_defaults']['number'] == '2026-02호'


def test_unconfirmed_repeat_suggestion_uses_history_and_preserves_saved_recommendation(environment):
    client, engine, _, payload, _ = environment
    with Session(engine) as db:
        assert draft_sources(db, db.get(Person, payload['person_id']))['repeat'] == 'first'
    first = client.post('/prosecution-documents', json={
        **payload, 'fields': {**payload['fields'], 'repeat': 'repeat'},
    }).json()
    assert first['fields']['repeat'] == 'first'
    with Session(engine) as db:
        assert draft_sources(db, db.get(Person, payload['person_id']))['repeat'] == 'repeat'
    second = client.post('/prosecution-documents', json={
        **payload, 'id': str(uuid4()), 'fields': {**payload['fields'], 'repeat': 'first'},
    }).json()
    assert second['fields']['repeat'] == 'repeat'
    assert client.get('/prosecution-documents/' + first['id']).json()['fields']['repeat'] == 'first'
    # A response-loss retry can carry a refreshed preview flag without creating a document.
    assert client.post('/prosecution-documents', json=payload).json() == first
    for saved, attempted in ((first, 'repeat'), (second, 'first')):
        response = client.put('/prosecution-documents/' + saved['id'], json={
            'version': saved['version'], 'fields': {**saved['fields'], 'repeat': attempted},
        })
        assert response.status_code == 200
        assert response.json()['fields']['repeat'] == saved['fields']['repeat']


@pytest.mark.parametrize('choice', ['first', 'repeat', ''])
def test_manual_repeat_survives_save_reload_and_update(environment, choice):
    client, _, _, payload, _ = environment
    fields = {**payload['fields'], 'repeat': choice, 'repeat_source': 'manual',
              'repeat_note': '확인한 사건 기록'}
    response = client.post('/prosecution-documents', json={**payload, 'fields': fields})
    assert response.status_code == 201, response.text
    saved = response.json()
    reopened = client.get('/prosecution-documents/' + saved['id']).json()
    for key in ('repeat', 'repeat_source', 'repeat_note'):
        assert reopened['fields'][key] == fields[key]
    changed_choice = '' if choice else 'first'
    response = client.put('/prosecution-documents/' + saved['id'], json={
        'version': saved['version'], 'fields': {**reopened['fields'], 'repeat': changed_choice,
                                                'repeat_note': '다시 확인'},
    })
    assert response.status_code == 200, response.text
    updated = client.get('/prosecution-documents/' + saved['id']).json()['fields']
    assert updated['repeat'] == changed_choice and updated['repeat_source'] == 'manual'
    assert updated['repeat_note'] == '다시 확인'
    # A changed manual decision is a different request, not an idempotent retry.
    conflict = client.post('/prosecution-documents', json={**payload, 'fields': {**fields, 'repeat': changed_choice}})
    assert conflict.status_code == 409


@pytest.mark.parametrize('field,value', [('repeat_source', 'invalid'), ('repeat_note', '가' * 1001)])
def test_review_controls_validate_values(environment, field, value):
    client, _, _, payload, _ = environment
    response = client.post('/prosecution-documents', json={**payload, 'fields': {**payload['fields'], field: value}})
    assert response.status_code == 422


@pytest.mark.parametrize('old_value', ['', 'confirmed'])
def test_removed_receipt_control_does_not_break_saved_document_reopen_and_edit(environment, monkeypatch, old_value):
    client, engine, _, payload, _ = environment
    saved = client.post('/prosecution-documents', json=payload).json()
    with Session(engine) as db:
        row = db.get(ProsecutionDocument, saved['id'])
        stored_fields = {**saved['fields'], 'notice_received': old_value}
        row.fields_json = prosecution_documents._encode(stored_fields)
        db.commit()
        original_json = row.fields_json
    reopened = client.get('/prosecution-documents/' + saved['id']).json()
    assert reopened == saved
    with Session(engine) as db:
        assert db.get(ProsecutionDocument, saved['id']).fields_json == original_json
    rendered = []
    def render(fields):
        rendered.append(fields)
        return b'%PDF-test'
    monkeypatch.setattr('user.app.api.prosecution_documents.render_document', render)
    assert client.post('/prosecution-documents/preview', json={'fields': reopened['fields']}).status_code == 200
    assert client.get('/prosecution-documents/' + saved['id'] + '/pdf').status_code == 200
    assert all(fields == saved['fields'] for fields in rendered)
    updated = client.put('/prosecution-documents/' + saved['id'], json={
        'version': reopened['version'], 'fields': {**reopened['fields'], 'repeat_note': '수정 비고'},
    })
    assert updated.status_code == 200, updated.text
    assert 'notice_received' not in updated.json()['fields']
    with Session(engine) as db:
        fields = json.loads(db.get(ProsecutionDocument, saved['id']).fields_json)
        assert 'notice_received' not in fields and fields['repeat_note'] == '수정 비고'


def test_repeat_matches_military_number_across_units_not_name(environment):
    client, engine, _, payload, _ = environment
    first = client.post('/prosecution-documents', json=payload).json()
    with Session(engine) as db:
        other = db.get(Person, 'test-002')
        other.name = first['fields']['name']
        db.commit()
        source = draft_sources(db, other, unit_code='1234')
        assert source['repeat'] == 'first'
        request = {
            **payload, 'id': str(uuid4()), 'person_id': other.military_number,
            'fields': {**payload['fields'], 'name': other.name, 'military_number': other.military_number},
            'training_record_ids': [item['id'] for item in source['records']],
            'training_snapshot': source['records'],
        }
        other_saved = prosecution_documents.create_document(
            db, DraftCreate.model_validate(request), 'tester', unit_code='1234',
        )
        assert other_saved['fields']['repeat'] == 'first'
        same_person = prosecution_documents.create_document(
            db, DraftCreate.model_validate({**payload, 'id': str(uuid4())}), 'other-unit', unit_code='9999',
        )
        assert same_person['fields']['repeat'] == 'repeat'


@pytest.mark.parametrize('has_other_document', [False, True])
@pytest.mark.parametrize('legacy_value', [None, ''])
def test_legacy_repeat_excludes_itself_and_read_does_not_write(environment, legacy_value, has_other_document):
    client, engine, _, payload, _ = environment
    saved = client.post('/prosecution-documents', json=payload).json()
    with Session(engine) as db:
        row = db.get(ProsecutionDocument, saved['id'])
        fields = json.loads(row.fields_json)
        if legacy_value is None:
            fields.pop('repeat')
        else:
            fields['repeat'] = legacy_value
        row.fields_json = prosecution_documents._encode(fields)
        original = row.fields_json
        db.commit()
    if has_other_document:
        response = client.post('/prosecution-documents', json={**payload, 'id': str(uuid4())})
        assert response.status_code == 201
    expected = 'repeat' if has_other_document else 'first'
    reopened = client.get('/prosecution-documents/' + saved['id']).json()
    assert reopened['fields']['repeat'] == expected
    with Session(engine) as db:
        row = db.get(ProsecutionDocument, saved['id'])
        assert row.fields_json == original and row.version == 1
    response = client.put('/prosecution-documents/' + saved['id'], json={
        'version': 1, 'fields': {**reopened['fields'], 'repeat': 'first' if has_other_document else 'repeat'},
    })
    assert response.status_code == 200 and response.json()['fields']['repeat'] == expected


def test_annual_sequence_rolls_at_korean_midnight_and_retry_keeps_original(environment, monkeypatch):
    client, engine, _, payload, _ = environment
    instant = datetime(2026, 12, 31, 14, 59, 59, tzinfo=timezone.utc)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz)
    # Restore the real date conversion while controlling its UTC instant.
    monkeypatch.setattr(prosecution_defaults, 'korea_today', korea_today)
    monkeypatch.setattr(prosecution_defaults, 'datetime', Clock)
    first = client.post('/prosecution-documents', json=payload).json()
    assert first['fields']['number'] == '2026-01호'
    instant = datetime(2026, 12, 31, 15, 0, tzinfo=timezone.utc)
    with Session(engine) as db:
        assert draft_sources(db, db.get(Person, payload['person_id']))['document_defaults']['number'] == '2027-01호'
    second = client.post('/prosecution-documents', json={**payload, 'id': str(uuid4())}).json()
    third = client.post('/prosecution-documents', json={**payload, 'id': str(uuid4())}).json()
    assert second['fields']['number'] == '2027-01호'
    assert third['fields']['number'] == '2027-02호'
    assert client.post('/prosecution-documents', json=payload).json() == first
    with Session(engine) as db:
        assert db.get(ProsecutionDocumentCounter, 2026).last_number == 1
        assert db.get(ProsecutionDocumentCounter, 2027).last_number == 2


def test_failed_save_rolls_back_allocated_number(environment, monkeypatch):
    client, engine, _, payload, _ = environment
    with Session(engine) as db:
        def fail_commit():
            raise RuntimeError('synthetic save failure')
        monkeypatch.setattr(db, 'commit', fail_commit)
        with pytest.raises(RuntimeError, match='synthetic save failure'):
            prosecution_documents.create_document(db, DraftCreate.model_validate(payload), 'tester', unit_code='1234')
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(ProsecutionDocumentCounter)) == 0
        assert db.scalar(select(func.count()).select_from(ProsecutionDocument)) == 0
    saved = client.post('/prosecution-documents', json=payload)
    assert saved.status_code == 201 and saved.json()['fields']['number'] == '2026-01호'


@pytest.mark.parametrize('same_identifier,workers', [(False, 6), (True, 2)])
def test_concurrent_saves_allocate_unique_numbers_and_duplicate_retry_does_not_consume(
        environment, monkeypatch, same_identifier, workers):
    _, engine, _, payload, _ = environment
    ready = Barrier(workers)
    allocate = prosecution_documents.allocate_document_number
    def allocate_after_readers(db):
        ready.wait(timeout=10)
        return allocate(db)
    monkeypatch.setattr(prosecution_documents, 'allocate_document_number', allocate_after_readers)
    def create(_):
        request = payload if same_identifier else {**payload, 'id': str(uuid4())}
        with Session(engine) as db:
            return prosecution_documents.create_document(db, DraftCreate.model_validate(request), 'tester', unit_code='1234')
    with ThreadPoolExecutor(max_workers=workers) as pool:
        saved = list(pool.map(create, range(workers)))
    expected_count = 1 if same_identifier else workers
    assert {item['fields']['number'] for item in saved} == {
        f'2026-{number:02d}호' for number in range(1, expected_count + 1)
    }
    assert all(item['fields']['repeat'] == ('first' if item['fields']['number'] == '2026-01호' else 'repeat')
               for item in saved)
    with Session(engine) as db:
        assert db.get(ProsecutionDocumentCounter, 2026).last_number == expected_count
        assert db.scalar(select(func.count()).select_from(ProsecutionDocument)) == expected_count
    if same_identifier:
        assert saved[0] == saved[1]


def test_legacy_numbers_seed_counter_and_saved_common_snapshot_changes_only_on_edit(environment):
    client, engine, _, payload, _ = environment
    saved = client.post('/prosecution-documents', json=payload).json()
    with Session(engine) as db:
        row = db.get(ProsecutionDocument, saved['id'])
        old_fields = {**saved['fields'], 'number': '2026-99호', 'commander': '이전 이름',
                      'complainant_address': '이전 주소', 'office_phone': '이전 사무실', 'mobile_phone': '이전 휴대폰'}
        row.fields_json = json.dumps(old_fields, ensure_ascii=False)
        # Simulate a database created before the annual counter existed.
        db.delete(db.get(ProsecutionDocumentCounter, 2026))
        db.commit()
    before = client.get('/prosecution-documents/' + saved['id']).json()
    assert before['fields'] == old_fields
    with Session(engine) as db:
        assert draft_sources(db, db.get(Person, payload['person_id']))['document_defaults']['number'] == '2026-100호'
        assert db.get(ProsecutionDocumentCounter, 2026) is None
    following = client.post('/prosecution-documents', json={**payload, 'id': str(uuid4())})
    assert following.json()['fields']['number'] == '2026-100호'
    assert client.get('/prosecution-documents/' + saved['id']).json()['fields'] == old_fields
    updated = client.put('/prosecution-documents/' + saved['id'], json={'version': 1, 'fields': old_fields})
    assert updated.status_code == 200 and updated.json()['fields']['number'] == '2026-99호'
    assert updated.json()['fields']['commander'] == '김민준'
    assert updated.json()['fields']['complainant_address'] == '전남광주 북구 설죽로 447'
    assert updated.json()['fields']['office_phone'] == '062-1231-2312'
    assert updated.json()['fields']['mobile_phone'] == '010-1231-2312'
    with Session(engine) as db:
        assert db.get(ProsecutionDocumentCounter, 2026).last_number == 100


def test_initialized_counter_skips_saved_json_scan_and_allocation_rolls_back(environment, monkeypatch):
    client, engine, _, payload, _ = environment
    saved = client.post('/prosecution-documents', json=payload)
    assert saved.status_code == 201

    def forbidden_scan(*args, **kwargs):
        raise AssertionError('initialized counter must not scan saved document JSON')

    monkeypatch.setattr(prosecution_defaults, '_legacy_last_number', forbidden_scan)
    with Session(engine) as db:
        assert prosecution_defaults.document_defaults(db)['number'] == '2026-02호'
        assert prosecution_defaults.allocate_document_number(db) == '2026-02호'
        db.rollback()
        assert prosecution_defaults.document_defaults(db)['number'] == '2026-02호'
    following = client.post('/prosecution-documents', json={**payload, 'id': str(uuid4())})
    assert following.status_code == 201
    assert following.json()['fields']['number'] == '2026-02호'
