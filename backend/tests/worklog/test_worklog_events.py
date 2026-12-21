"""Daily-log capture tests use synthetic requests and isolated SQLite databases."""
from datetime import date, datetime, timedelta
import json
import re
from uuid import uuid4

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from user.app import models
from user.app.database import get_db
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.education import Education
from user.app.models.squad import Squad
from user.app.worklog.events import match_operation
from user.app.worklog.middleware import WorkLogMiddleware


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monkeypatch.setenv('CLASSIFIER_DATA_DIR', str(tmp_path / 'submissions'))
    engine = create_engine(f'sqlite:///{tmp_path / "business.sqlite3"}', connect_args={'check_same_thread': False})
    models.Person.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add(Squad(id=1, name='가상분대'))
        db.flush()
        db.add_all([Person(military_number=f'test-{index:03}', name=f'가상인원{index}', branch='육군',
                           rank='병장', position='소총수', unit='가상부대', service_year=3, squad_id=1,
                           mobilization_status='동원미지정') for index in (1, 2)])
        db.commit()
    app, captured = FastAPI(), []
    app.add_middleware(WorkLogMiddleware, session_factory=factory, writer=lambda **event: captured.append(event))
    def dependency():
        with factory() as db:
            yield db
    app.dependency_overrides[get_db] = dependency
    yield app, captured, factory
    engine.dispose()


def test_success_failure_noop_and_deleted_identity(environment):
    app, captured, factory = environment
    @app.patch('/persons/{number}')
    def edit(number: str, values: dict):
        if values.get('reject'):
            raise HTTPException(422, 'invalid')
        with factory() as db:
            row = db.get(Person, number)
            row.name = values['name']
            db.commit()
            return {'military_number': number, 'name': row.name}
    @app.delete('/persons/{number}', status_code=204)
    def remove(number: str):
        with factory() as db:
            db.delete(db.get(Person, number))
            db.commit()
    with TestClient(app) as client:
        assert client.patch('/persons/test-001', json={'name': '변경이름', 'password': 'secret', 'rrn': 'private'}).status_code == 200
        assert client.patch('/persons/test-001', json={'name': '변경이름'}).status_code == 200
        assert client.patch('/persons/test-001', json={'reject': True}).status_code == 422
        assert len(captured) == 1
        assert captured[0]['people'][0]['name'] == '변경이름'
        assert captured[0]['people'][0]['position'] == '소총수'
        encoded = json.dumps(captured, ensure_ascii=False)
        assert 'secret' not in encoded and 'private' not in encoded
        assert client.delete('/persons/test-001').status_code == 204
        assert len(captured) == 2
        assert captured[1]['people'][0]['name'] == '변경이름'
        assert captured[1]['action'] == 'personnel.delete'


def test_additional_person_fields_each_trigger_worklog_and_noop_does_not(environment):
    app, captured, factory = environment
    @app.patch('/persons/{number}')
    def edit(number: str, values: dict):
        with factory() as db:
            row = db.get(Person, number)
            for field, value in values.items():
                setattr(row, field, value)
            db.commit()
            return {'military_number': number}
    fields = {
        'callup_unit': ('소집부대', '가상소집부대'),
        'assembly_time': ('집결일시', 'M+1일 14시'),
        'response_time': ('응소시간', '6H 이내'),
        'address': ('주소', '가상주소'),
    }
    with TestClient(app) as client:
        for count, (field, (label, value)) in enumerate(fields.items(), start=1):
            assert client.patch('/persons/test-001', json={field: value}).status_code == 200
            assert client.patch('/persons/test-001', json={field: value}).status_code == 200
            assert len(captured) == count
            assert captured[-1]['category'] == 'personnel'
            assert captured[-1]['details']['변경 항목'] == [
                {'대상': '인원 test-001', '항목': label, '이전': None, '이후': value},
            ]


def test_full_assignment_release_records_every_person_and_excludes_noop(environment):
    app, captured, factory = environment
    @app.post('/squads/assignments/reset')
    def release():
        with factory() as db:
            rows = db.scalars(select(Person).where(Person.squad_id.is_not(None))).all()
            for row in rows:
                row.squad_id = None
            db.commit()
            return {'reset_count': len(rows)}
    with TestClient(app) as client:
        assert client.post('/squads/assignments/reset').status_code == 200
        assert client.post('/squads/assignments/reset').status_code == 200
    assert len(captured) == 1
    assert {person['military_number'] for person in captured[0]['people']} == {'test-001', 'test-002'}
    assert all(person['squad_id'] is None for person in captured[0]['people'])
    assert len(captured[0]['details']['변경 항목']) == 2


def test_real_prosecution_router_retries_do_not_duplicate_entry(environment):
    from user.app.api.prosecution_documents import router
    from user.app.services.prosecution_draft import draft_sources
    from user.app.services.auth import get_current_user
    app, captured, factory = environment
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: models.User(
        id=1, username='tester', unit_code='1234', is_active=True,
    )
    with factory() as db:
        db.add_all([Education(person_id='test-001', education_year=3, training_year=2020,
                              scheduled_date=date(2020, month, 1), training_type='동원훈련Ⅱ형',
                              training_round=month, attendance_status='무단불참', confirmed_by='test') for month in (1, 2, 3)])
        db.commit()
        sources = draft_sources(db, db.get(Person, 'test-001'))
    payload = {'id': str(uuid4()), 'person_id': 'test-001',
               'training_record_ids': [row['id'] for row in sources['records']], 'training_snapshot': sources['records'],
               'fields': {'military_number': 'test-001', 'name': '가상인원1', 'number': '가상-001', 'birth_digits': '010203'}}
    with TestClient(app) as client:
        assert client.post('/prosecution-documents', json=payload).status_code == 201
        assert client.post('/prosecution-documents', json=payload).status_code == 201
        assert len(captured) == 1
        assert captured[0]['category'] == 'prosecution'
        assert '010203' not in json.dumps(captured)
        assert client.put('/prosecution-documents/' + payload['id'], json={'version': 1, 'fields': payload['fields']}).status_code == 200
        assert len(captured) == 2
        assert captured[0]['dedupe_key'] != captured[1]['dedupe_key']
        path = '/prosecution-documents/' + payload['id']
        assert client.delete(path, params={'version': 1}).status_code == 409
        assert len(captured) == 2
        assert client.delete(path, params={'version': 2}).status_code == 200
        assert len(captured) == 3
        assert captured[-1]['action'] == 'prosecution.delete'
        assert captured[-1]['people'][0]['name'] == '가상인원1'
        assert len({event['dedupe_key'] for event in captured}) == 3
        assert client.delete(path, params={'version': 2}).status_code == 404
        assert len(captured) == 3


def test_new_training_record_does_not_report_old_records_as_deleted(environment):
    app, captured, factory = environment
    with factory() as db:
        db.add(Education(person_id='test-001', education_year=3, training_hours=1))
        db.commit()
    @app.post('/reservists/{number}/training-hours')
    def add(number: str):
        with factory() as db:
            row = Education(person_id=number, education_year=3, training_hours=2)
            db.add(row)
            db.commit()
            return {'id': row.id, 'person_id': number}
    with TestClient(app) as client:
        assert client.post('/reservists/test-001/training-hours').status_code == 200
    assert len(captured) == 1
    changes = captured[0]['details']['변경 항목']
    assert all(change['대상'] == '훈련 기록 2' for change in changes)
    assert all(change['이전'] is None for change in changes)


@pytest.fixture
def person_result_environment(environment):
    from user.app.api.training_results import router
    from user.app.models.training_schedule import TrainingSchedule, TrainingSession
    from user.app.services.auth import issue_session
    from user.app.services.training_recalculation import recalculate_person

    app, captured, factory = environment
    app.include_router(router)
    today = date.today()
    with factory() as db:
        person = db.get(Person, 'test-001')
        person.service_year = 2
        person.discharge_date = date(today.year - 2, 1, 1)
        actor = models.User(username='result-editor', password_hash='unused-test-hash', role='scheduler')
        schedule = TrainingSchedule(
            title='과거 결과 정정 시험', training_type='동원훈련Ⅱ형', training_round=1, service_year=1,
            sessions=[TrainingSession(day_number=1, session_date=date(today.year - 1, 5, 1), credited_hours=32)],
        )
        db.add_all([actor, schedule])
        db.flush()
        old = Education(person_id='test-001', education_year=1, training_year=today.year - 1,
                        scheduled_date=date(today.year - 1, 5, 1), schedule_id=schedule.id,
                        training_type='동원훈련Ⅱ형', training_round=1, attendance_status='scheduled',
                        training_hours=0, source_kind='manual', version=1)
        current = Education(person_id='test-001', education_year=2, training_year=today.year,
                            scheduled_date=today - timedelta(days=2), training_type='동원훈련Ⅱ형',
                            training_round=1, attendance_status='참석', training_hours=40,
                            source_kind='manual', notes='초과 이수', version=1)
        db.add_all([old, current])
        db.flush()
        old_id, current_id = old.id, current.id
        recalculate_person(db, person.military_number, today=today)
        token, _ = issue_session(db, actor)
        db.commit()
    payload = {
        'idempotency_key': 'worklog-person-result-0001', 'correction_reason': '원본 자료 대조',
        'entry': {'education_id': old_id, 'expected_version': 1, 'attendance_status': '참석',
                  'training_hours': 8, 'notes': '과거 결과 정정'},
    }
    with TestClient(app) as client:
        yield client, {'Authorization': f'Bearer {token}'}, payload, current_id, captured, factory


def _business_snapshot(factory):
    with factory() as db:
        return {
            table.name: sorted(json.dumps(dict(row), default=str, sort_keys=True)
                               for row in db.execute(select(table)).mappings())
            for table in models.Person.metadata.sorted_tables
        }


def test_person_result_confirm_records_original_and_carryover_changes_without_preview_or_retry(person_result_environment):
    from user.app.models.audit_log import AuditLog
    from user.app.worklog.digital import build_digital

    client, headers, payload, current_id, captured, factory = person_result_environment
    path = '/reservists/training-results/people/test-001'
    before = _business_snapshot(factory)
    preview = client.post(path + '/preview', headers=headers, json=payload)
    assert preview.status_code == 200, preview.text
    assert captured == [] and _business_snapshot(factory) == before
    payload['preview_token'] = preview.json()['preview_token']
    saved = client.post(path + '/confirm', headers=headers, json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()['preview']['changes'] == preview.json()['changes']
    assert len(captured) == 1
    event = captured[0]
    assert event['action'] == 'training.results' and event['actor'] == 'result-editor'
    assert [person['military_number'] for person in event['people']] == ['test-001']
    assert event['details']['정정 사유'] == '원본 자료 대조'
    changes = event['details']['변경 항목']
    assert any(row['대상'] == f"훈련 기록 {payload['entry']['education_id']}" and row['항목'] == '이수 시간'
               and (row['이전'], row['이후']) == (0, 8) for row in changes)
    assert any(row['항목'] == '이월 잔여 시간' and (row['이전'], row['이후']) == (24, 16) for row in changes)
    assert not any(row['대상'] == f'훈련 기록 {current_id}' for row in changes)
    digital = build_digital(date.today().isoformat(), [{**event, 'id': 1}], None)
    assert next(section for section in digital['sections'] if section['key'] == 'training')['rows']
    assert not next(section for section in digital['sections'] if section['key'] == 'references')['rows']
    with factory() as db:
        audit = db.scalar(select(AuditLog).where(AuditLog.action == 'training_result.bulk_confirm'))
        assert json.loads(audit.after_data)['correction_reason'] == payload['correction_reason']
        assert json.loads(audit.before_data)['training_hours'] == 0
    saved_state = _business_snapshot(factory)
    retry = client.post(path + '/confirm', headers=headers, json=payload)
    assert retry.status_code == 200 and retry.json()['replayed'] is True
    assert len(captured) == 1 and _business_snapshot(factory) == saved_state

    correction = {
        'idempotency_key': 'worklog-person-result-0002', 'correction_reason': '초과 이수시간 정정',
        'entry': {'education_id': current_id, 'expected_version': 1, 'attendance_status': '참석',
                  'training_hours': 32, 'notes': '초과 이수'},
    }
    preview = client.post(path + '/preview', headers=headers, json=correction)
    assert preview.status_code == 200, preview.text
    correction['preview_token'] = preview.json()['preview_token']
    response = client.post(path + '/confirm', headers=headers, json=correction)
    assert response.status_code == 200, response.text
    assert len(captured) == 2 and captured[0]['dedupe_key'] != captured[1]['dedupe_key']
    changes = captured[1]['details']['변경 항목']
    assert any(row['항목'] == '이월 잔여 시간' and (row['이전'], row['이후']) == (16, 24) for row in changes)
    assert any(row['대상'].startswith('이월 충당 ') and row['항목'] == '충당 시간'
               and (row['이전'], row['이후']) == (8, None) for row in changes)


@pytest.mark.parametrize('attendance_status', ['참석', '무단불참'])
def test_person_result_unchanged_values_do_not_log_version_or_recalculation_timestamps(person_result_environment, attendance_status):
    from user.app.services.training_recalculation import recalculate_person

    client, headers, payload, _, captured, factory = person_result_environment
    payload['entry'].update(attendance_status=attendance_status, training_hours=8 if attendance_status == '참석' else 0)
    with factory() as db:
        record = db.get(Education, payload['entry']['education_id'])
        record.attendance_status = attendance_status
        record.training_hours = payload['entry']['training_hours']
        record.confirmed_by = 'result-editor' if attendance_status == '무단불참' else None
        record.confirmed_at = datetime(2020, 1, 1) if record.confirmed_by else None
        record.notes = payload['entry']['notes']
        recalculate_person(db, record.person_id)
        db.commit()
    path = '/reservists/training-results/people/test-001'
    preview = client.post(path + '/preview', headers=headers, json=payload)
    assert preview.status_code == 200, preview.text
    payload['preview_token'] = preview.json()['preview_token']
    saved = client.post(path + '/confirm', headers=headers, json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()['replayed'] is False
    with factory() as db:
        assert db.get(Education, payload['entry']['education_id']).version == 2
    assert captured == []


def test_first_absence_confirmation_is_logged_even_when_annual_and_round_results_do_not_change(environment):
    from user.app.api.training_results import router
    from user.app.services.auth import issue_session
    from user.app.services.training import training_absence_assessment
    from user.app.services.training_recalculation import recalculate_person

    app, captured, factory = environment
    app.include_router(router)
    today = date.today()
    with factory() as db:
        person = db.get(Person, 'test-001')
        person.service_year = 1
        person.discharge_date = date(today.year - 1, 1, 1)
        person.mobilization_status = '동원지정'
        actor = models.User(username='absence-approver', password_hash='unused-test-hash', role='approver')
        record = Education(person_id=person.military_number, education_year=1, training_year=today.year,
                           training_type='동원훈련Ⅰ형', training_round=1, scheduled_date=today - timedelta(days=2),
                           attendance_status='무단불참', training_hours=0, source_kind='manual', version=1)
        db.add_all([actor, record])
        db.flush()
        record_id = record.id
        recalculate_person(db, person.military_number, today=today)
        assert training_absence_assessment(db, person).triggers == []
        token, _ = issue_session(db, actor)
        db.commit()
    payload = {
        'idempotency_key': 'worklog-first-absence-confirm',
        'entry': {'education_id': record_id, 'expected_version': 1,
                  'attendance_status': '무단불참', 'training_hours': 0},
    }
    path = '/reservists/training-results/people/test-001'
    headers = {'Authorization': f'Bearer {token}'}
    with TestClient(app) as client:
        preview = client.post(path + '/preview', headers=headers, json=payload)
        assert preview.status_code == 200, preview.text
        assert captured == []
        payload['preview_token'] = preview.json()['preview_token']
        saved = client.post(path + '/confirm', headers=headers, json=payload)
        assert saved.status_code == 200, saved.text
        assert len(captured) == 1
        assert captured[0]['details']['변경 항목'] == [{
            '대상': f'훈련 기록 {record_id}', '항목': '확정 담당자', '이전': None, '이후': 'absence-approver',
        }]
        assert client.post(path + '/confirm', headers=headers, json=payload).json()['replayed'] is True
        payload['idempotency_key'] = 'worklog-repeat-absence-confirm'
        payload['entry']['expected_version'] = 2
        preview = client.post(path + '/preview', headers=headers, json=payload)
        assert preview.status_code == 200, preview.text
        payload['preview_token'] = preview.json()['preview_token']
        saved = client.post(path + '/confirm', headers=headers, json=payload)
        assert saved.status_code == 200 and saved.json()['replayed'] is False, saved.text
    assert len(captured) == 1
    with factory() as db:
        record = db.get(Education, record_id)
        assert record.version == 3 and record.confirmed_by == 'absence-approver' and record.confirmed_at is not None
        assert len(training_absence_assessment(db, db.get(Person, 'test-001')).triggers) == 1


@pytest.mark.parametrize('failure', ['stale_preview', 'after_write'])
def test_failed_person_result_confirm_preserves_transaction_and_creates_no_event(person_result_environment, monkeypatch, failure):
    from user.app.api import training_results as api

    client, headers, payload, _, captured, factory = person_result_environment
    path = '/reservists/training-results/people/test-001'
    preview = client.post(path + '/preview', headers=headers, json=payload)
    assert preview.status_code == 200, preview.text
    payload['preview_token'] = preview.json()['preview_token']
    if failure == 'stale_preview':
        payload['preview_token'] = '0' * 64
    else:
        save = api.save_person_result
        def fail_after_write(*args, **kwargs):
            save(*args, **kwargs)
            raise HTTPException(409, '저장 후 검증 실패 시험')
        monkeypatch.setattr(api, 'save_person_result', fail_after_write)
    before = _business_snapshot(factory)
    response = client.post(path + '/confirm', headers=headers, json=payload)
    assert response.status_code == 409, response.text
    assert captured == [] and _business_snapshot(factory) == before


def test_classifier_upload_body_not_retained_and_linked_decision_not_duplicated(environment):
    from classifier_agent import submissions
    app, captured, factory = environment
    @app.post('/classifier-api/submissions', status_code=202)
    def upload(file: UploadFile = File(...)):
        assert file.file.read() == b'%PDF private document bytes'
        return submissions.save({'id': 'synthetic', 'filename': file.filename, 'military_number': 'test-001',
                                 'applicant_name': '가상인원1', 'reason_category': '질병', 'application_type': 'postponement.illness', 'status': 'pending',
                                 'analysis_state': 'completed'})
    @app.post('/classifier-api/submissions/{identifier}/decision')
    def decide(identifier: str, payload: dict):
        return submissions.update(identifier, lambda row: row.update(status=payload['decision']))
    @app.post('/classifier-api/submissions/{identifier}/verify')
    def verify(identifier: str):
        result = {'result_label': '근거 부족'}
        submissions.update(identifier, lambda row: row.update(verification=result, review_revision=row.get('review_revision', 0) + 1))
        return result
    @app.patch('/postponements/{identifier}/approve')
    def approve(identifier: int):
        with factory() as db:
            row = db.get(Postponement, identifier)
            nested = client.post(f'/classifier-api/submissions/{row.classifier_submission_id}/decision', json={'decision': 'approved'})
            assert nested.status_code == 200
            row.status = 'approved'
            db.commit()
            return {'id': row.id, 'person_id': row.person_id, 'status': row.status}
    with TestClient(app) as client:
        assert client.post('/classifier-api/submissions', files={'file': ('가상.pdf', b'%PDF private document bytes', 'application/pdf')}).status_code == 202
        assert len(captured) == 1
        assert 'private document bytes' not in json.dumps(captured)
        assert captured[0]['details']['신청 구분'] == '연기'
        with factory() as db:
            db.add(Postponement(person_id='test-001', type='delay', reason='질병', classifier_submission_id='synthetic'))
            db.commit()
        assert client.patch('/postponements/1/approve').status_code == 200
        assert len(captured) == 2
        assert captured[1]['action'] == 'postponement.approve'
        assert captured[1]['details']['신청 구분'] == '연기'
        submissions.save({'id': 'unlinked', 'filename': '다른가상.pdf', 'military_number': '', 'applicant_name': '신청인',
                          'reason_category': '경찰관', 'application_type': 'statutory.police', 'status': 'pending', 'analysis_state': 'completed'})
        assert client.post('/classifier-api/submissions/unlinked/decision', json={'decision': 'declined'}).status_code == 200
        assert client.post('/classifier-api/submissions/unlinked/decision', json={'decision': 'declined'}).status_code == 200
        assert len(captured) == 3
        assert captured[2]['people'][0]['name'] == '신청인'
        assert captured[2]['details']['신청 구분'] == '보류'
        with factory() as db:
            db.add(Postponement(person_id='test-001', type='delay', reason='질병', classifier_submission_id='direct'))
            db.commit()
        submissions.save({'id': 'direct', 'military_number': 'test-001', 'applicant_name': '가상인원1',
                          'reason_category': '질병', 'status': 'pending', 'analysis_state': 'completed'})
        assert client.post('/classifier-api/submissions/direct/decision', json={'decision': 'declined'}).status_code == 200
        assert len(captured) == 4
        assert client.post('/classifier-api/submissions/direct/verify').status_code == 200
        assert client.post('/classifier-api/submissions/direct/verify').status_code == 200
        assert len(captured) == 6
        assert captured[-1]['action'] == 'postponement.document_verify'


def test_supported_business_write_routes_use_actual_prefixes():
    from user.app.api import organization, postponements, prosecution_documents, reservists, squads, training, training_results, transfers
    routers = [organization.router, postponements.router, prosecution_documents.router, reservists.router,
               reservists.persons_router, squads.router, training.router, training.persons_training_router,
               training_results.router, transfers.router]
    excluded = {'/postponements/resolve-applicant', '/postponements/verify', '/prosecution-documents/preview',
                '/prosecution-documents/download-bundle',
                '/reservists/training-schedules/{schedule_id}/enable-demo-early-save',
                '/reservists/training-schedules/{schedule_id}/results-import/preview',
                '/reservists/training-results/people/{military_number}/preview',
                '/organization/{node_id}/auto-fill/preview',
                '/organization/{node_id}/auto-fill/validate',
                '/organization/{node_id}/ranking-rules/try',
                '/squads/assignments/review-warning'}
    for router in routers:
        for route in router.routes:
            for method in route.methods & {'POST', 'PATCH', 'PUT', 'DELETE'}:
                if route.path in excluded:
                    continue
                path = re.sub(r'\{[^}]+\}', '1', route.path)
                assert match_operation(method, path), f'{method} {route.path}'
    assert match_operation('GET', '/persons/1') is None
    assert match_operation('POST', '/copilot/chat') is None
    assert match_operation('POST', '/worklogs/today/confirm') is None
    assert match_operation('POST', '/reservists/training-results/people/1/preview') is None


def test_document_revisions_record_scope_checks_and_repeated_same_result(environment):
    from classifier_agent import submissions
    from classifier_agent.verification import rules_catalog

    app, captured, factory = environment
    identifier = 'qwen_' + 'd' * 32
    application_type = 'postponement.illness'
    check = rules_catalog()['types'][application_type]['review_items'][0]
    submissions.save({'id': identifier, 'military_number': 'test-001', 'applicant_name': '가상인원1',
                      'application_type': application_type, 'status': 'approved', 'analysis_state': 'completed',
                      'review_revision': 1, 'review_checks': {check['id']: True}, 'note': '최초 확인',
                      'extraction': {'private_document': '본문과 모델 응답은 업무일지에 저장하지 않음'}})
    with factory() as db:
        db.add(Postponement(person_id='test-001', type='delay', reason='질병', status='approved',
                           classifier_submission_id=identifier, start_date=date(2026, 5, 11),
                           end_date=date(2026, 5, 13), training_year=2026, education_record_id=17))
        db.commit()

    @app.patch('/postponements/submissions/{submission_id}/decision')
    def revise(submission_id: str, payload: dict):
        def mutate(item):
            if item['review_revision'] != payload['review_revision']:
                raise HTTPException(409, 'stale revision')
            scope = {key: payload.get(key) for key in ('start_date', 'end_date', 'education_record_id', 'training_year')}
            proposed = {'status': payload['decision'], 'note': payload['note'], 'approval_scope': scope,
                        'review_checks': payload['review_checks']}
            if all(item.get(key) == value for key, value in proposed.items()):
                return
            item.update(proposed)
            item['review_revision'] += 1
            item.setdefault('decision_history', []).append({
                'action': 'correction', 'at': '2026-12-11T01:00:00+00:00', 'actor': 'tester',
                'reason': payload['change_reason'],
            })
        return submissions.update(submission_id, mutate)

    body = {'decision': 'approved', 'review_revision': 1, 'note': '범위 정정', 'change_reason': '대상 훈련 재확인',
            'start_date': '2026-05-12', 'end_date': '2026-05-15', 'education_record_id': None,
            'training_year': None, 'review_checks': {check['id']: False}}
    with TestClient(app) as client:
        assert client.patch(f'/postponements/submissions/{identifier}/decision', json=body).status_code == 200
        body.update(review_revision=2)
        assert client.patch(f'/postponements/submissions/{identifier}/decision', json=body).status_code == 200
        assert len(captured) == 1
        body.update(note='최종 재확인', change_reason='원본과 재대조', review_checks={check['id']: True})
        assert client.patch(f'/postponements/submissions/{identifier}/decision', json=body).status_code == 200
        assert client.patch(f'/postponements/submissions/{identifier}/decision', json=body).status_code == 409

    assert len(captured) == 2
    first = captured[0]
    assert first['action'] == 'postponement.document_revision'
    assert first['details']['신청 구분'] == '연기'
    assert first['people'][0]['name'] == '가상인원1'
    changes = {change['항목']: change for change in first['details']['변경 항목']}
    assert changes['시작일']['이전'] == '2026-05-11'
    assert changes['시작일']['이후'] == '2026-05-12'
    assert changes['종료일']['이전'] == '2026-05-13'
    assert changes['대상 훈련']['이전'] == 17 and changes['대상 훈련']['이후'] is None
    assert changes['훈련 연도']['이전'] == 2026 and changes['훈련 연도']['이후'] is None
    assert changes[f"근거 확인: {check['label']}"]['이후'] is False
    assert changes['수정 사유']['이후'] == '대상 훈련 재확인'
    assert first['dedupe_key'] != captured[1]['dedupe_key']
    assert '본문과 모델 응답' not in json.dumps(captured, ensure_ascii=False)


def test_unlinked_rejection_revision_keeps_applicant_in_daily_log(environment):
    from classifier_agent import submissions

    app, captured, factory = environment
    identifier = 'qwen_' + 'e' * 32
    submissions.save({'id': identifier, 'military_number': '', 'applicant_name': '미연결 신청자',
                      'application_type': 'statutory.police', 'status': 'declined',
                      'analysis_state': 'completed', 'review_revision': 1, 'note': '서류 부족'})

    @app.patch('/postponements/submissions/{submission_id}/decision')
    def revise(submission_id: str):
        return submissions.update(submission_id, lambda item: item.update(
            note='제출 서류가 다른 신청인의 문서임', review_revision=2,
            decision_history=[{'action': 'correction', 'reason': '반려 사유 구체화'}],
        ))

    with TestClient(app) as client:
        assert client.patch(f'/postponements/submissions/{identifier}/decision').status_code == 200
    assert len(captured) == 1
    assert captured[0]['people'][0]['name'] == '미연결 신청자'
    assert captured[0]['details']['신청 구분'] == '보류'
    assert any(change['항목'] == '비고' and change['이전'] == '서류 부족'
               for change in captured[0]['details']['변경 항목'])


def test_log_writer_failure_does_not_turn_committed_write_into_error(environment, caplog):
    app, captured, factory = environment
    def fail(**event):
        raise OSError('disk full')
    app.user_middleware.clear()
    app.add_middleware(WorkLogMiddleware, session_factory=factory, writer=fail)
    @app.patch('/persons/{number}')
    def edit(number: str):
        with factory() as db:
            person = db.get(Person, number)
            person.name = '저장완료'
            db.commit()
            return {'military_number': number}
    with TestClient(app) as client:
        assert client.patch('/persons/test-001').status_code == 200
    with factory() as db:
        assert db.get(Person, 'test-001').name == '저장완료'
    assert 'Daily-log recording failed' in caplog.text
