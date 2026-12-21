"""Persistence and UI integration using stubbed or recorded extraction, without model calls."""
from pathlib import Path
import json
from threading import Event, Thread
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from backend.classifier_agent import API as api
from backend.classifier_agent.review_decision import apply_decision, revoke_decision


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('CLASSIFIER_DATA_DIR', str(tmp_path/'store'))
    monkeypatch.setenv('WORKLOG_DB_PATH', str(tmp_path/'worklogs.sqlite3'))
    def extract(path, application_type, **kwargs):
        assert Path(path).read_bytes() == b'%PDF-fixture'
        return {'application_type': application_type, 'document_id': 'fixture', 'fields': {},
                'status': 'extracted', 'pdf': {'status': 'extracted', 'pages': [{'number': 1, 'text': 'fixture'}]}}
    monkeypatch.setattr(api, 'extract_application', extract)
    executor = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(api, 'jobs', executor)
    monkeypatch.setattr(api, 'jobs_closed', False)
    monkeypatch.setattr(executor, 'submit', lambda *args: None)
    def unavailable(*args, **kwargs):
        import httpx
        raise httpx.ConnectError('isolated test: no business service')
    monkeypatch.setattr(api.httpx, 'post', unavailable)
    yield TestClient(api.app)
    executor.shutdown(wait=False, cancel_futures=True)


def test_integrated_router_preserves_all_endpoints_and_workflow(client):
    service = FastAPI(lifespan=api.lifespan)
    service.include_router(api.router, prefix='/classifier-api')
    standalone = api.app.openapi()['paths']
    integrated = service.openapi()['paths']
    for path, methods in standalone.items():
        assert integrated['/classifier-api'+path].keys() == methods.keys()
    with TestClient(service) as app:
        assert app.get('/classifier-api/application-types').status_code == 200
        assert app.get('/application-types').status_code == 404
        response = app.post('/classifier-api/submissions', data={'application_type': 'postponement.illness', 'military_number': '22-1'}, files={'file': ('sample.pdf', b'%PDF-fixture')})
        assert response.status_code == 202
        id = response.json()['id']
        assert app.post(f'/classifier-api/submissions/{id}/cancel').status_code == 200
        response = app.post('/classifier-api/submissions', data={'application_type': 'postponement.illness', 'military_number': '22-1'}, files={'file': ('sample.pdf', b'%PDF-fixture')})
        id = response.json()['id']
        api.analyze_submission(id)
        assert app.get(f'/classifier-api/submissions/{id}/pdf?download=true').content == b'%PDF-fixture'
        item = app.get(f'/classifier-api/submissions/{id}').json()
        assert app.post(f'/classifier-api/submissions/{id}/decision', json={'decision': 'approved'}).status_code == 409
        checked = app.patch(f'/classifier-api/submissions/{id}/review-checks', json={'revision': item['review_revision'], 'checks': {row['id']: True for row in item['review_items']}})
        assert checked.status_code == 200
        # Approval must go through the business transaction, not this document-only route.
        assert app.post(f'/classifier-api/submissions/{id}/decision', json={'decision': 'approved'}).status_code == 409
        approve_document(id)
        assert app.post(f'/classifier-api/submissions/{id}/reanalyze').status_code == 202
    saved = api.submissions.get(id)
    assert saved['analysis_state'] == 'failed'
    assert saved['status'] == 'approved'
    assert api.jobs_closed is True


def test_internal_client_targets_integrated_routes_and_rejects_legacy(monkeypatch):
    import httpx
    from user.app.services import classifier_client as connection
    calls = []
    def response(url, **kwargs):
        calls.append(url)
        return httpx.Response(200, json={}, request=httpx.Request('POST', url))
    monkeypatch.setattr(connection.httpx, 'get', response)
    monkeypatch.setattr(connection.httpx, 'post', response)
    id = 'qwen_'+'a'*32
    connection.get_submission(id)
    connection.verify_documents([], {}, id)
    assert calls == [f'http://127.0.0.1:8002/classifier-api/submissions/{id}', f'http://127.0.0.1:8002/classifier-api/submissions/{id}/verify']
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as error:
        connection.get_submission('legacy-id')
    assert error.value.status_code == 422 and len(calls) == 2


@pytest.mark.parametrize('repair_mode, expected_repair', [(None, True), ('0', False), ('1', True), ('invalid', None)])
def test_main_server_connects_classifier_lifecycle_and_routes(client, monkeypatch, repair_mode, expected_repair):
    import sys
    import importlib
    from types import ModuleType
    from fastapi import APIRouter
    cached_main = sys.modules.get('user.app.main')
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    # Exercise the actual main app; bypass unrelated model loading and real DB writes.
    monkeypatch.setitem(sys.modules, 'classifier_agent.API', api)
    rag = ModuleType('RAG.legalrag.server')
    rag.router = APIRouter()
    rag.start_loading = lambda: None
    monkeypatch.setitem(sys.modules, 'RAG.legalrag.server', rag)
    rag_package = importlib.import_module('RAG.legalrag')
    monkeypatch.setattr(rag_package, 'server', rag, raising=False)
    # Other tests import main while collecting. Load a separate app rather than
    # reusing or reloading that module with a different classifier instance.
    spec = importlib.util.spec_from_file_location(
        'classifier_integration_main', Path(__file__).resolve().parents[2] / 'user/app/main.py')
    main = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, main)
    spec.loader.exec_module(main)
    assert main.rag_server is rag
    assert main.start_analysis_service is api.start_analysis_service
    monkeypatch.setattr(main.copilot_llm, 'warm_up', lambda: None)
    monkeypatch.setattr('user.app.worklog.middleware.capture_state', lambda *args: None)
    if repair_mode is None:
        monkeypatch.delenv('DB_REPAIR_LEGACY_DATA', raising=False)
    else:
        monkeypatch.setenv('DB_REPAIR_LEGACY_DATA', repair_mode)
    initialization_calls = []
    monkeypatch.setattr(main, 'init_db', lambda **kwargs: initialization_calls.append(kwargs))
    monkeypatch.setattr(main, 'seed_debug_accounts', lambda bind: None)
    monkeypatch.setattr(main, 'seed_initial_examples', lambda bind: None)
    for name in ('initialize_prediction_cache', 'initialize_attendance_cache', '_reconcile_due_training_records'):
        monkeypatch.setattr(main, name, lambda: None)
    if expected_repair is None:
        with pytest.raises(RuntimeError, match='DB_REPAIR_LEGACY_DATA must be 0 or 1'):
            with TestClient(main.app):
                pytest.fail('Invalid initialization mode must reject startup')
        assert initialization_calls == []
        return
    pending = enqueue(client)
    with TestClient(main.app) as integrated:
        assert integrated.get('/classifier-api/application-types').status_code == 200
        assert integrated.get(f'/classifier-api/submissions/{pending["id"]}').json()['analysis_state'] == 'failed'
        response = integrated.post('/classifier-api/submissions', data={'application_type': 'postponement.illness'}, files={'file': ('test.pdf', b'%PDF-fixture')})
        assert response.status_code == 202
        id = response.json()['id']
    assert api.submissions.get(id)['analysis_state'] == 'failed'
    assert api.jobs_closed
    assert initialization_calls == [{'repair_legacy_data': expected_repair}]
    assert sys.modules.get('user.app.main') is cached_main


def upload(client):
    response = client.post('/submissions', data={'application_type': 'postponement.illness',
        'military_number': '22-1', 'applicant_name': '홍길동'}, files={'file': ('medical.pdf', b'%PDF-fixture', 'application/pdf')})
    assert response.status_code == 202, response.text
    api.analyze_submission(response.json()['id'])
    return client.get(f'/submissions/{response.json()["id"]}').json()


@pytest.mark.parametrize('start,end,expected', [
    ('2026-05-01', '2026-05-11', True),
    ('2026-05-13', '2026-05-20', True),
    ('2026-05-01', '2026-05-10', False),
    ('2026-05-14', '2026-05-20', False),
    ('2026-05-20', '2026-05-01', False),
    (None, None, False),
])
def test_training_overlap_uses_display_dates_without_saving_context(client, start, end, expected):
    from backend.tests.classifier.helpers import document
    item = upload(client)
    values = {} if start is None else {'admission_date': start, 'discharge_date': end}
    api.submissions.update(item['id'], lambda row: row.update(extraction=document('postponement.illness', values)))
    before = api.submissions.get(item['id'])
    response = client.get(f"/submissions/{item['id']}/training-overlap?start=2026-05-11&end=2026-05-13")
    assert response.status_code == 200
    assert response.json()['overlaps'] is expected
    assert api.submissions.get(item['id']) == before


def test_exam_display_overlap_does_not_require_registration_or_change_decision(client):
    from backend.tests.classifier.helpers import document
    item = upload(client)
    api.submissions.update(item['id'], lambda row: row.update(
        application_type='postponement.exam',
        extraction=document('postponement.exam', {'exam_date': ['2026-05-12', '2026-05-13']})))
    before = api.submissions.get(item['id'])
    response = client.get(f"/submissions/{item['id']}/training-overlap?start=2026-05-11&end=2026-05-13")
    assert response.status_code == 200
    assert response.json()['overlaps'] is True
    check = next(row for row in response.json()['checks'] if row['id'] == 'exam_dates_overlap')
    assert check['values']['overlapping_dates'] == ['2026-05-12', '2026-05-13']
    assert api.submissions.get(item['id']) == before


@pytest.mark.parametrize('start,end,expected', [
    ('2026-12-09', '2026-12-09', False),
    ('2026-12-09', '2026-12-10', True),
    ('2027-01-11', '2027-01-13', True),
    ('2027-02-03', '2027-02-04', True),
    ('2027-02-04', '2027-02-05', False),
])
def test_document_period_display_overlap_keeps_medical_eligibility_for_review(client, start, end, expected):
    from backend.tests.classifier.helpers import document
    item = upload(client)
    api.submissions.update(item['id'], lambda row: row.update(extraction=document('postponement.illness', {
        'diagnosis_date': '2026-12-10',
        'treatment_opinion': '진단일로부터 약 8주의 안정 및 가료가 필요할 것으로 사료됩니다.',
    })))
    before = api.submissions.get(item['id'])
    response = client.get(f"/submissions/{item['id']}/training-overlap?start={start}&end={end}")
    assert response.status_code == 200
    result = response.json()
    assert result['overlaps'] is expected
    check = next(row for row in result['checks'] if row['id'] == 'suggested_period_overlap')
    assert check['status'] == ('pass' if expected else 'fail')
    assert (check['values']['start_date'], check['values']['end_date']) == ('2026-12-10', '2027-02-03')
    assert check['evidence']
    assert all(row['status'] == 'review' for row in result['checks'] if row['id'] == 'treatment_period')
    assert api.submissions.get(item['id']) == before


@pytest.mark.parametrize('fault', ['missing_start', 'empty', 'conflicting', 'missing_evidence'])
def test_display_overlap_rejects_incomplete_or_untrusted_periods(client, fault):
    from backend.tests.classifier.helpers import document
    item = upload(client)
    extraction = document('postponement.illness', {
        'diagnosis_date': '2026-12-10',
        'treatment_opinion': '진단일로부터 약 8주의 안정 및 가료가 필요할 것으로 사료됩니다.',
    })
    if fault == 'missing_start':
        del extraction['fields']['diagnosis_date']
    elif fault == 'empty':
        extraction['fields'].clear()
    elif fault == 'conflicting':
        extraction['fields']['diagnosis_date']['status'] = 'conflicting'
    else:
        extraction['fields']['diagnosis_date']['evidence'] = []
    api.submissions.update(item['id'], lambda row: row.update(extraction=extraction))
    before = api.submissions.get(item['id'])
    response = client.get(f"/submissions/{item['id']}/training-overlap?start=2027-01-11&end=2027-01-13")
    assert response.status_code == 200
    assert response.json()['overlaps'] is False
    assert all(row['id'] != 'suggested_period_overlap' for row in response.json()['checks'])
    assert api.submissions.get(item['id']) == before


def test_exam_application_receipt_is_not_document_overlap_evidence(client):
    from backend.classifier_agent.periods import suggest_period
    from backend.tests.classifier.helpers import document
    item = upload(client)
    api.submissions.update(item['id'], lambda row: row.update(
        application_type='postponement.exam', created_at='2026-12-10T16:00:00Z', received_on='2026-12-09',
        extraction=document('postponement.exam', {'exam_date': ['2027-01-12', '2027-01-13']})))
    before = api.submissions.get(item['id'])
    suggestion = suggest_period(before)
    assert suggestion['status'] == 'suggested'
    assert suggestion['start_date'] == '2026-12-09'
    response = client.get(f"/submissions/{item['id']}/training-overlap?start=2027-01-04&end=2027-01-06")
    assert response.status_code == 200
    assert response.json()['overlaps'] is False
    assert all(row['id'] != 'suggested_period_overlap' for row in response.json()['checks'])
    assert api.submissions.get(item['id']) == before


def test_recorded_future_medical_pdf_period_overlaps_demo_training(client):
    fixture = json.loads((Path(__file__).resolve().parents[2] / 'demo_data/illness_application.json').read_text(encoding='utf-8'))
    item = upload(client)
    api.submissions.update(item['id'], lambda row: row.update(extraction=fixture['extraction']))
    before = api.submissions.get(item['id'])
    response = client.get(f"/submissions/{item['id']}/training-overlap?start=2027-01-11&end=2027-01-13")
    assert response.status_code == 200
    assert response.json()['overlaps'] is True
    check = next(row for row in response.json()['checks'] if row['id'] == 'suggested_period_overlap')
    assert (check['values']['start_date'], check['values']['end_date']) == ('2026-12-10', '2027-02-03')
    assert api.submissions.get(item['id']) == before


@pytest.mark.parametrize('kind', ['postponement.illness', 'postponement.exam', 'policy.long_illness'])
def test_provision_view_highlights_only_matching_rule_row(client, kind):
    response = client.get(f'/verification-view/{kind}')
    assert response.status_code == 200
    page = response.json()
    if kind == 'postponement.illness':
        assert page['page'] == 1 and page['reason_number'] == '1'
    if kind == 'policy.long_illness':
        assert page['reason_number'] is None
    assert len(page['boxes']) == 1
    x0, y0, x1, y1 = page['boxes'][0]
    assert 0 <= x0 < x1 <= page['width']
    assert 0 <= y0 < y1 <= page['height']
    image = client.get(f"/verification-sources/{page['table']}/pages/{page['page']}/image")
    assert image.status_code == 200 and image.headers['content-type'] == 'image/png'
    assert client.get('/verification-view/unknown').status_code == 404


def check_all(client, id):
    item = client.get(f'/submissions/{id}').json()
    response = client.patch(f'/submissions/{id}/review-checks', json={
        'checks': {entry['id']: True for entry in item['review_items']}, 'revision': item['review_revision']})
    assert response.status_code == 200, response.text


def approve_document(id, note=None):
    item = api.submissions.get(id)
    return api.submissions.update(id, lambda row: apply_decision(
        row, 'approved', note, expected_revision=item['review_revision'],
        checks={entry['id']: True for entry in api.rules_catalog()['types'][item['application_type']]['review_items']}))


def test_optional_identity_and_archive(client):
    response = client.post('/submissions', data={'application_type': 'postponement.illness'},
                           files={'file': ('medical.pdf', b'%PDF-fixture', 'application/pdf')})
    assert response.status_code == 202
    item = response.json()
    api.analyze_submission(item['id'])
    assert item['military_number'] == ''
    result = client.post(f'/submissions/{item["id"]}/verify', json={'context': {}})
    assert result.status_code == 200
    assert result.json()['result'] != 'sufficient'
    response = client.post(f'/submissions/{item["id"]}/identity', json={'military_number': '22-1', 'applicant_name': '홍길동'})
    assert response.status_code == 200
    assert response.json()['verification'] is None
    assert client.post(f'/submissions/{item["id"]}/identity', json={'military_number': 'other', 'applicant_name': '다른 사람'}).status_code == 409
    api.submissions.update(item['id'], lambda row: row.update(archived=True))
    assert client.get('/submissions').json() == []
    assert client.get(f'/submissions/{item["id"]}/pdf').status_code == 200


def test_saved_pdf_verification_confirmation_and_human_decision(client):
    item = upload(client); id = item['id']
    assert client.get('/submissions').json()[0]['id'] == id
    assert client.get(f'/submissions/{id}/pdf').content == b'%PDF-fixture'
    facts = {'applicant_service_number': {'value': '22-1', 'source': 'person:22-1'}}
    result = client.post(f'/submissions/{id}/verify', json={'context': facts})
    assert result.status_code == 200
    assert result.json()['result'] != 'sufficient'
    assert client.get(f'/submissions/{id}').json()['verification'] == result.json()
    assert client.post(f'/submissions/{id}/request-confirmation', json={'note': '치료 기간 보완'}).status_code == 200
    assert client.get('/submissions').json()[0]['confirmation_requested'] is True
    # User explicitly retains human final approval, even when evidence is insufficient.
    assert client.post(f'/submissions/{id}/decision', json={'decision': 'approved'}).status_code == 409
    check_all(client, id)
    approved = approve_document(id, '원본 확인 완료')
    assert approved['status'] == 'approved'
    assert approved['note'] == '원본 확인 완료'
    assert client.post(f'/submissions/{id}/decision', json={'decision': 'approved'}).status_code == 409
    assert client.post(f'/submissions/{id}/decision', json={'decision': 'declined', 'revision': approved['review_revision']}).status_code == 409
    assert client.post(f'/submissions/{id}/verify', json={'context': facts}).status_code == 409


def test_wrong_person_and_failed_extraction_cleanup(client, monkeypatch):
    item = upload(client)
    assert client.post(f'/submissions/{item["id"]}/verify', json={'context': {
        'applicant_service_number': {'value': 'other', 'source': 'person:other'}}}).status_code == 422
    def fail(*args, **kwargs): raise api.ModelError('test failure')
    monkeypatch.setattr(api, 'extract_application', fail)
    response = client.post('/submissions', data={'application_type': 'postponement.illness',
        'military_number': '22-1', 'applicant_name': '홍길동'}, files={'file': ('medical.pdf', b'%PDF-fixture')})
    assert response.status_code == 202
    api.analyze_submission(response.json()['id'])
    assert client.get(f'/submissions/{response.json()["id"]}').json()['analysis_state'] == 'failed'
    assert len(list(api.submissions.root().glob('*.pdf'))) == 2
    assert len(client.get('/submissions').json()) == 2
    assert api.busy.acquire(blocking=False)
    api.busy.release()


def enqueue(client):
    response = client.post('/submissions', data={'application_type': 'postponement.illness', 'military_number': '22-1'},
                           files={'file': ('test.pdf', b'%PDF-fixture')})
    assert response.status_code == 202
    return response.json()


def test_received_on_is_independent_of_upload_and_survives_reanalysis(client, monkeypatch):
    uploaded = '2026-12-14T16:30:00+00:00'  # December 15 in Korea
    monkeypatch.setattr(api.submissions, 'now', lambda: uploaded)
    response = client.post('/submissions', data={
        'application_type': 'postponement.illness', 'received_on': '2026-12-12', 'military_number': '22-1',
    }, files={'file': ('test.pdf', b'%PDF-fixture')})
    assert response.status_code == 202
    item = response.json()
    key = item['id']
    api.analyze_submission(key)
    assert client.post(f'/submissions/{key}/reanalyze').status_code == 202
    api.analyze_submission(key)
    assert client.post(f'/submissions/{key}/verify', json={'context': {
        'applicant_service_number': {'value': '22-1', 'source': 'DB'},
        'application_date': {'value': '2026-01-01', 'source': 'manual'},
    }}).status_code == 200
    recorded = api.submissions.get(key)
    assert recorded['context']['application_date']['value'] == '2026-12-12'
    for row in (item, recorded, client.get(f'/submissions/{key}').json(),
                client.get('/submissions?summary=true').json()[0]):
        assert row['received_on'] == '2026-12-12'
        assert row['created_at'] == uploaded
    assert enqueue(client)['received_on'] == '2026-12-15'
    api.submissions.update(key, lambda row: row.pop('received_on'))
    assert client.get(f'/submissions/{key}').json()['received_on'] == '2026-12-15'
    assert 'received_on' not in api.submissions.get(key)


@pytest.mark.parametrize('received_on', ['2026-02-29', '20261212', '2026-12-16'])
def test_invalid_receipt_rejected_before_upload(client, monkeypatch, received_on):
    monkeypatch.setattr(api.submissions, 'now', lambda: '2026-12-14T16:30:00Z')
    response = client.post('/submissions', data={
        'application_type': 'postponement.illness', 'received_on': received_on,
    }, files={'file': ('test.pdf', b'%PDF-fixture')})
    assert response.status_code == 422 and '접수일' in response.json()['detail']
    assert not api.submissions.list_all()
    assert not list(api.submissions.root().glob('*.pdf'))


def test_submission_is_saved_before_analysis_and_queued_cancel_prevents_work(client, monkeypatch):
    monkeypatch.setattr(api, 'extract_application', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('must not run')))
    item = enqueue(client)
    assert item['analysis_state'] == 'queued'
    assert client.get('/submissions').json()[0]['id'] == item['id']
    assert client.get(f'/submissions/{item["id"]}/pdf').content == b'%PDF-fixture'
    assert client.post(f'/submissions/{item["id"]}/decision', json={'decision': 'approved'}).status_code == 409
    assert client.post(f'/submissions/{item["id"]}/cancel').json()['analysis_state'] == 'cancelled'
    api.analyze_submission(item['id'])
    assert client.get(f'/submissions/{item["id"]}').json()['analysis_state'] == 'cancelled'


def test_cancel_during_work_does_not_publish_late_result(client, monkeypatch):
    started, finish = Event(), Event()
    original = api.extract_application
    def slow(*args, **kwargs):
        started.set()
        assert finish.wait(3)
        return original(*args, **kwargs)
    monkeypatch.setattr(api, 'extract_application', slow)
    item = enqueue(client)
    worker = Thread(target=api.analyze_submission, args=(item['id'],))
    worker.start()
    try:
        assert started.wait(3)
        assert client.get(f'/submissions/{item["id"]}').json()['analysis_state'] == 'analyzing'
        assert client.post(f'/submissions/{item["id"]}/cancel').status_code == 200
    finally:
        finish.set(); worker.join(3)
    saved = client.get(f'/submissions/{item["id"]}').json()
    assert not worker.is_alive()
    assert saved['analysis_state'] == 'cancelled'
    assert saved['extraction']['fields'] == {}
    assert saved['verification'] is None


def test_server_restart_marks_interrupted_jobs_retryable(client):
    item = enqueue(client)
    with TestClient(api.app) as restarted:
        assert restarted.get(f'/submissions/{item["id"]}').json()['analysis_state'] == 'failed'
        assert restarted.post(f'/submissions/{item["id"]}/retry').json()['analysis_state'] == 'queued'
        api.analyze_submission(item['id'])
        assert restarted.get(f'/submissions/{item["id"]}').json()['analysis_state'] == 'completed'


def test_partial_checks_are_not_persisted_and_final_rejection_records_current_session_checks(client):
    item = upload(client); id = item['id']
    assert len(item['review_items']) == 5
    assert client.patch(f'/submissions/{id}/review-checks', json={'checks': {'invented': True}, 'revision': 0}).status_code == 422
    assert client.patch(f'/submissions/{id}/review-checks', json={'checks': {'identity': True}, 'revision': item['review_revision']}).status_code == 200
    assert client.patch(f'/submissions/{id}/review-checks', json={'checks': {'identity': False}, 'revision': item['review_revision']-1}).status_code == 409
    check_all(client, id)
    before = client.get(f'/submissions/{id}').json()
    assert before['review_checks'] == {} and before['review_revision'] == item['review_revision']
    assert client.post(f'/submissions/{id}/verify', json={'context': {'applicant_service_number': {'value': '22-1', 'source': 'DB'}}}).status_code == 200
    assert client.get(f'/submissions/{id}').json()['review_checks'] == {}
    assert client.post(f'/submissions/{id}/decision', json={'decision': 'approved'}).status_code == 409
    current = client.get(f'/submissions/{id}').json()
    assert client.post(f'/submissions/{id}/decision', json={'decision': 'declined', 'note': '근거 부족',
        'revision': current['review_revision'], 'review_checks': {'identity': True}}).status_code == 200
    final = api.submissions.get(id)
    assert final['review_checks'] == {'identity': True}
    assert final['decision_history'][-1]['after']['review_checks'] == {'identity': True}


def verification_payload(source='DB'):
    return api.StoredVerification(context={
        'applicant_service_number': {'value': '22-1', 'source': source},
    })


@pytest.mark.parametrize('newer_finishes_first', [False, True])
def test_newer_verification_wins_regardless_of_completion_order(client, monkeypatch, newer_finishes_first):
    item = upload(client); id = item['id']
    check_all(client, id)
    before = api.submissions.get(id)
    started = {name: Event() for name in ('older', 'newer')}
    release = {name: Event() for name in started}

    def delayed(documents, context):
        name = context['applicant_service_number']['source']
        started[name].set()
        assert release[name].wait(5), 'Verification was not released'
        return {**before['verification'], 'result_label': name}

    monkeypatch.setattr(api, 'verify_application', delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        older = pool.submit(api.verify_submission, id, verification_payload('older'))
        try:
            assert started['older'].wait(5)
            reserved = api.submissions.get(id)
            assert reserved['review_revision'] == before['review_revision'] + 1
            assert reserved['review_checks'] == before['review_checks']
            assert reserved['verification'] == before['verification']
            newer = pool.submit(api.verify_submission, id, verification_payload('newer'))
            assert started['newer'].wait(5)
            assert api.submissions.get(id)['review_revision'] == before['review_revision'] + 2
            if newer_finishes_first:
                release['newer'].set()
                expected = newer.result(timeout=5)
            release['older'].set()
            with pytest.raises(HTTPException) as error:
                older.result(timeout=5)
            assert error.value.status_code == 409
            if not newer_finishes_first:
                assert api.submissions.get(id)['verification'] == before['verification']
                release['newer'].set()
                expected = newer.result(timeout=5)
        finally:
            for event in release.values():
                event.set()
    saved = api.submissions.get(id)
    assert saved['verification'] == expected
    assert saved['verification']['result_label'] == 'newer'
    assert saved['context']['applicant_service_number']['source'] == 'newer'
    assert saved['review_checks'] == {}
    assert saved['review_revision'] == before['review_revision'] + 3


@pytest.mark.parametrize('intervention', ['decision', 'reanalysis', 'analysis_run'])
def test_stale_verification_preserves_intervening_review_or_analysis(client, monkeypatch, intervention):
    item = upload(client); id = item['id']
    before = api.submissions.get(id)
    started, release = Event(), Event()

    def delayed(documents, context):
        if context.get('applicant_service_number', {}).get('source') == 'blocked':
            started.set()
            assert release.wait(5), 'Verification was not released'
            return {**before['verification'], 'result_label': 'stale'}
        return {**before['verification'], 'result_label': 'reanalyzed'}

    monkeypatch.setattr(api, 'verify_application', delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(api.verify_submission, id, verification_payload('blocked'))
        try:
            assert started.wait(5)
            if intervention == 'decision':
                assert client.post(f'/submissions/{id}/decision', json={
                    'decision': 'declined', 'note': 'new decision',
                    'revision': api.submissions.get(id)['review_revision'], 'review_checks': {'identity': True},
                }).status_code == 200
            elif intervention == 'reanalysis':
                assert client.post(f'/submissions/{id}/reanalyze').status_code == 202
                api.analyze_submission(id)
            else:
                # Independently exercise the analysis-run guard, with no revision change.
                api.submissions.update(id, lambda row: row.update(analysis_run='new-analysis-run'))
            latest = api.submissions.get(id)
            release.set()
            with pytest.raises(HTTPException) as error:
                pending.result(timeout=5)
            assert error.value.status_code == 409
        finally:
            release.set()
    assert api.submissions.get(id) == latest


def test_failed_verification_keeps_prior_results_context_and_checks(client, monkeypatch):
    item = upload(client); id = item['id']
    check_all(client, id)
    before = api.submissions.get(id)

    def fail(*args):
        raise RuntimeError('synthetic calculation failure')

    monkeypatch.setattr(api, 'verify_application', fail)
    with pytest.raises(RuntimeError, match='synthetic calculation failure'):
        api.verify_submission(id, verification_payload())
    expected = {**before, 'review_revision': before['review_revision'] + 1}
    assert api.submissions.get(id) == expected


@pytest.mark.parametrize('newer_is_valid', [False, True])
def test_failed_or_invalid_newer_request_has_correct_effect_on_inflight_verification(client, monkeypatch, newer_is_valid):
    item = upload(client); id = item['id']
    check_all(client, id)
    before = api.submissions.get(id)
    started, release = Event(), Event()
    result = {**before['verification'], 'result_label': 'older result'}

    def calculate(documents, context):
        if context['applicant_service_number']['source'] == 'newer':
            raise RuntimeError('synthetic newer failure')
        started.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(api, 'verify_application', calculate)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(api.verify_submission, id, verification_payload('older'))
        try:
            assert started.wait(5)
            reserved = api.submissions.get(id)
            if newer_is_valid:
                with pytest.raises(RuntimeError, match='synthetic newer failure'):
                    api.verify_submission(id, verification_payload('newer'))
                assert api.submissions.get(id) == {**reserved, 'review_revision': reserved['review_revision'] + 1}
            else:
                payload = verification_payload('newer').model_dump()
                payload['context']['applicant_service_number']['value'] = 'another-person'
                assert client.post(f'/submissions/{id}/verify', json=payload).status_code == 422
                assert api.submissions.get(id) == reserved
            release.set()
            if newer_is_valid:
                with pytest.raises(HTTPException) as error:
                    pending.result(timeout=5)
                assert error.value.status_code == 409
                assert api.submissions.get(id) == {**before, 'review_revision': before['review_revision'] + 2}
            else:
                assert pending.result(timeout=5) == result
                saved = api.submissions.get(id)
                assert saved['verification'] == result and saved['review_checks'] == {}
                assert saved['context']['applicant_service_number']['source'] == 'older'
        finally:
            release.set()


@pytest.mark.parametrize('invalid_request, status', [
    ('wrong_person', 422), ('malformed_context', 422), ('processed', 409), ('incomplete', 409),
    ('missing', 404),
])
def test_rejected_verification_does_not_reserve_or_calculate(client, monkeypatch, invalid_request, status):
    item = upload(client); id = item['id']
    payload = verification_payload().model_dump()
    if invalid_request == 'wrong_person':
        payload['context']['applicant_service_number']['value'] = 'another-person'
    elif invalid_request == 'malformed_context':
        payload['context']['applicant_service_number']['source'] = ''
    elif invalid_request == 'processed':
        assert client.post(f'/submissions/{id}/decision', json={'decision': 'declined', 'revision': item['review_revision']}).status_code == 200
    elif invalid_request == 'incomplete':
        assert client.post(f'/submissions/{id}/reanalyze').status_code == 202
    before = api.submissions.get(id)

    def unexpected(*args):
        pytest.fail('Rejected verification must not calculate')

    monkeypatch.setattr(api, 'verify_application', unexpected)
    requested_id = 'qwen_' + '0' * 32 if invalid_request == 'missing' else id
    response = client.post(f'/submissions/{requested_id}/verify', json=payload)
    assert response.status_code == status
    assert api.submissions.get(id) == before


def test_pdf_page_image_and_page_bounds(client):
    item = upload(client)
    path = Path(__file__).resolve().parents[3]/'frontend/public/pdfs/보류연기자예시/홍길동.pdf'
    (api.submissions.root()/(item['id']+'.pdf')).write_bytes(path.read_bytes())
    response = client.get(f'/submissions/{item["id"]}/pages/1/image')
    assert response.status_code == 200
    assert response.content.startswith(b'\x89PNG')
    assert client.get(f'/submissions/{item["id"]}/pages/0/image').status_code == 404
    assert client.get(f'/submissions/{item["id"]}/pages/999/image').status_code == 404


def test_download_keeps_original_filename_and_preview_stays_inline(client):
    from urllib.parse import quote
    item = upload(client); id = item['id']
    filename = '홍길동 진단서.pdf'
    api.submissions.update(id, lambda row: row.update(filename=filename))
    response = client.get(f'/submissions/{id}/pdf?download=true')
    assert response.status_code == 200
    assert response.content == b'%PDF-fixture'
    assert response.headers['content-disposition'] == "attachment; filename*=utf-8''" + quote(filename)
    preview = client.get(f'/submissions/{id}/pdf')
    assert 'attachment' not in preview.headers.get('content-disposition', '')


def test_reanalysis_reuses_pdf_resets_checks_and_blocks_review_until_done(client):
    item = upload(client); id = item['id']
    check_all(client, id)
    response = client.post(f'/submissions/{id}/reanalyze')
    assert response.status_code == 202
    queued = response.json()
    assert queued['analysis_state'] == 'queued' and queued['reanalysis'] is True
    assert queued['review_checks'] == {}
    assert queued['extraction'] == item['extraction']  # original preview remains available
    assert client.post(f'/submissions/{id}/reanalyze').status_code == 409
    assert client.post(f'/submissions/{id}/decision', json={'decision': 'approved'}).status_code == 409
    assert client.patch(f'/submissions/{id}/review-checks', json={'checks': {}, 'revision': queued['review_revision']}).status_code == 409
    api.analyze_submission(id)
    completed = client.get(f'/submissions/{id}').json()
    assert completed['analysis_state'] == 'completed'
    assert completed['review_revision'] > queued['review_revision']
    assert completed['status'] == 'pending' and completed['review_checks'] == {}
    assert client.get(f'/submissions/{id}/pdf').content == b'%PDF-fixture'


def test_cancelled_reanalysis_can_retry_without_old_run_overwriting_new_one(client, monkeypatch):
    item = upload(client); id = item['id']
    client.post(f'/submissions/{id}/reanalyze')
    started, release = Event(), Event()
    original = api.extract_application
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(3)
        return original(*args, **kwargs)
    monkeypatch.setattr(api, 'extract_application', slow)
    worker = Thread(target=api.analyze_submission, args=(id,)); worker.start()
    try:
        assert started.wait(3)
        assert client.post(f'/submissions/{id}/cancel').status_code == 200
        assert client.post(f'/submissions/{id}/retry').status_code == 200
    finally:
        release.set(); worker.join(3)
    assert not worker.is_alive()
    assert client.get(f'/submissions/{id}').json()['analysis_state'] == 'queued'
    api.analyze_submission(id)
    assert client.get(f'/submissions/{id}').json()['analysis_state'] == 'completed'


def test_reanalysis_does_not_revoke_final_decision(client):
    item = upload(client); id = item['id']
    check_all(client, id)
    approve_document(id)
    approved_at = client.get(f'/submissions/{id}').json()['decided_at']
    from datetime import datetime
    assert datetime.fromisoformat(approved_at).utcoffset().total_seconds() == 0
    assert client.post(f'/submissions/{id}/reanalyze').status_code == 202
    api.analyze_submission(id)
    assert client.get(f'/submissions/{id}').json()['status'] == 'approved'
    assert client.get(f'/submissions/{id}').json()['decided_at'] == approved_at


def test_summary_route_skips_pdf_enrichment_and_preserves_detail(client, monkeypatch):
    item = upload(client)
    def enrich(*args):
        pytest.fail('List summary must not refine PDF coordinates')
    with monkeypatch.context() as patch:
        patch.setattr(api, 'refine_evidence_boxes', enrich)
        result = client.get('/submissions?summary=true')
    assert result.status_code == 200
    assert result.json()[0]['id'] == item['id']
    assert 'extraction' not in result.json()[0]
    assert client.get('/submissions').json()[0]['extraction'] == item['extraction']
    assert client.get(f'/submissions/{item["id"]}').json()['extraction'] == item['extraction']


def test_analysis_state_polling_and_pdf_download_skip_review_enrichment(client, monkeypatch):
    item = enqueue(client)
    calls = []
    monkeypatch.setattr(api, 'refine_evidence_boxes', lambda *args: calls.append(args))
    original = api.extract_application

    def extract(path, application_type, **kwargs):
        for _ in range(5):
            assert kwargs['cancelled']() is False
        return original(path, application_type, **kwargs)

    monkeypatch.setattr(api, 'extract_application', extract)
    api.analyze_submission(item['id'])
    assert calls == []
    response = client.get(f'/submissions/{item["id"]}/pdf?download=true')
    assert response.content == b'%PDF-fixture'
    assert calls == []
    assert client.get(f'/submissions/{item["id"]}').status_code == 200
    assert len(calls) == 1


def test_shared_decision_rejects_stale_revision_and_stored_draft_fallback_then_revokes(client):
    from fastapi import HTTPException
    item = upload(client)
    check_all(client, item['id'])
    checked = api.submissions.get(item['id'])
    with pytest.raises(HTTPException) as error:
        apply_decision(checked, 'approved', expected_revision=checked['review_revision']-1)
    assert error.value.status_code == 409
    checked['review_rules_version'] = 'old-rules'
    checked['review_checks'] = {entry['id']: True for entry in item['review_items']}
    with pytest.raises(HTTPException) as error:
        apply_decision(checked, 'approved', expected_revision=checked['review_revision'])
    assert error.value.status_code == 409
    approved = approve_document(item['id'])
    revoked = api.submissions.update(item['id'], revoke_decision)
    assert revoked['status'] == 'revoked'
    assert revoked['revoked_at']
    assert revoked['approved_at'] == approved['approved_at']
    assert revoked['review_revision'] == approved['review_revision']+1


def test_direct_decision_blocks_linked_document_and_all_approvals(client):
    item = upload(client)
    check_all(client, item['id'])
    assert client.post(f'/submissions/{item["id"]}/decision', json={'decision': 'approved'}).status_code == 409
    with api.submissions.connect() as connection:
        connection.execute('CREATE TABLE postponement (id INTEGER PRIMARY KEY, classifier_submission_id TEXT)')
        connection.execute('INSERT INTO postponement VALUES (1, ?)', (item['id'],))
    assert client.post(f'/submissions/{item["id"]}/decision', json={'decision': 'declined', 'revision': item['review_revision']}).status_code == 409
    assert api.submissions.get(item['id'])['status'] == 'pending'
    unlinked = upload(client)
    api.submissions.update(unlinked['id'], lambda row: row.update(military_number=''))
    assert client.post(f'/submissions/{unlinked["id"]}/decision', json={'decision': 'declined', 'revision': unlinked['review_revision']}).status_code == 200
