"""Digital reports, immutable approval and carry-forward use isolated SQLite only."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta
import json
import sqlite3
from threading import Barrier

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from user.app import models
from user.app.database import get_db
from user.app.models.user import User
from user.app.services.auth import get_current_user
from user.app.worklog import pdf, repository
from user.app.worklog.router import router


@pytest.fixture
def environment(tmp_path, monkeypatch):
    journal = tmp_path / 'digital-journal.sqlite3'
    monkeypatch.setenv('WORKLOG_DB_PATH', str(journal))
    clock = [datetime(2026, 12, 8, 10, 0, tzinfo=repository.KST)]
    monkeypatch.setattr(repository, 'now', lambda: clock[0])
    engine = create_engine(f'sqlite:///{tmp_path / "business.sqlite3"}', connect_args={'check_same_thread': False})
    models.Person.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(models.Person(military_number='digital-test-1', name='가상인원', branch='육군', rank='병장'))
        db.commit()
    actor = {'username': 'writer', 'role': 'scheduler', 'is_active': True}
    app = FastAPI()
    app.include_router(router)

    def database():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: User(**actor)
    monkeypatch.setattr(pdf, 'render_pdf', lambda snapshot, **kwargs:
                        b'%PDF-synthetic\n' + json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode())
    with TestClient(app) as client:
        yield client, journal, engine, actor, clock
    engine.dispose()


def record(**changes):
    return repository.append_event(**{
        'category': 'postponement', 'action': 'approve', 'summary': '보류 승인', 'actor': 'writer',
        'people': [{'name': '가상인원', 'military_number': 'digital-test-1'}],
        'details': {'신청 구분': '보류'}, **changes,
    })


def section(content, key):
    return next(item for item in content['sections'] if item['key'] == key)


def save(client, detail, **changes):
    return client.post(f'/worklogs/{detail["date"]}/confirm', json={
        'notes': detail['notes'], 'digital': detail['digital'],
        'expected_event_id': detail['last_event_id'], 'expected_version': detail['version'], **changes,
    })


def approve(client, detail):
    return client.post(f'/worklogs/{detail["date"]}/approve', json={
        'expected_event_id': detail['last_event_id'], 'expected_version': detail['version'],
    })


def test_manual_digital_and_pdf_are_stored_as_the_same_version(environment):
    client, path, engine, _, _ = environment
    detail = client.get('/worklogs/today').json()
    assert detail['permissions'] == {'can_edit': True, 'can_approve': False}
    assert section(detail['digital'], 'resource_status')['rows'][0]['content'] == '1명'
    authored = deepcopy(detail['digital'])
    section(authored, 'resource_status')['rows'][0]['content'] = '담당자 확인 2명'
    section(authored, 'references')['rows'].append({'id': 'manual-1', 'item': '추가 기록', 'content': '검토 메모'})
    response = save(client, detail, digital=authored, notes='당일 비고')
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['version'] == detail['version'] + 1
    assert saved['digital'] == authored and not saved['has_unconfirmed_changes']
    snapshot = client.get('/worklogs/2026-12-08/revisions/1').json()
    assert snapshot['digital'] == authored and snapshot['notes'] == '당일 비고'
    pdf_bytes = client.get('/worklogs/2026-12-08/revisions/1/pdf').content
    assert json.loads(pdf_bytes.split(b'\n', 1)[1])['digital'] == authored
    with sqlite3.connect(path) as db:
        assert json.loads(db.execute('SELECT snapshot_json FROM worklog_revision').fetchone()[0])['digital'] == authored
        assert db.execute('SELECT pdf FROM worklog_revision').fetchone()[0] == pdf_bytes
    with Session(engine) as db:
        assert len(list(db.scalars(select(models.Person)))) == 1
    assert save(client, saved).json()['revisions'] == saved['revisions']


def test_approval_requires_authenticated_commander_and_locks_both_formats(environment):
    client, _, _, actor, _ = environment
    detail = client.get('/worklogs/today').json()
    saved = save(client, detail).json()
    assert approve(client, saved).status_code == 403
    actor.update(role='approver', username='commander')
    approved = approve(client, saved)
    assert approved.status_code == 200, approved.text
    closed = approved.json()
    assert closed['status'] == 'approved' and closed['approved_revision'] == 1
    assert closed['approved_by'] == 'commander'
    assert closed['permissions'] == {'can_edit': False, 'can_approve': False}
    original_pdf = client.get('/worklogs/2026-12-08/revisions/1/pdf').content
    assert save(client, closed, notes='수정 시도').status_code == 409
    assert save(client, closed).status_code == 409
    payload = {'notes': '수정 시도', 'digital': closed['digital'], 'expected_event_id': closed['last_event_id'], 'expected_version': closed['version']}
    assert client.post('/worklogs/2026-12-08/preview', json=payload).status_code == 409
    payload['notes'] = closed['notes']
    assert client.post('/worklogs/2026-12-08/preview', json=payload).content == original_pdf
    assert client.get('/worklogs/2026-12-08/revisions/1').json()['status'] == 'approved'
    assert client.get('/worklogs/2026-12-08/revisions/1/pdf').content == original_pdf
    actor.update(username='unauthenticated')
    assert approve(client, closed).status_code == 401
    actor.update(username='viewer', role='viewer')
    assert save(client, closed).status_code == 403


def test_closed_day_carries_later_work_forward_with_original_occurrence_date(environment):
    client, _, _, actor, clock = environment
    first = record(dedupe_key='first')
    detail = client.get('/worklogs/today').json()
    saved = save(client, detail).json()
    actor['role'] = 'approver'
    closed = approve(client, saved).json()
    original_pdf = repository.get_pdf(closed['date'], 1)
    clock[0] += timedelta(hours=2)
    carried = record(summary='결재 후 연기 승인', dedupe_key='later')
    assert carried['date'] == '2026-12-09'
    assert carried['occurred_at'].startswith('2026-12-08T12:00:00')
    assert repository.get_day(closed['date'])['events'] == [first]
    assert repository.get_day(closed['date'])['digital'] == closed['digital']
    assert repository.get_pdf(closed['date'], 1) == original_pdf
    tomorrow = client.get('/worklogs/2026-12-09').json()
    assert tomorrow['population_captured_at'] is None
    assert tomorrow['permissions']['can_approve'] is False
    assert '2026-12-08 12:00' in section(tomorrow['digital'], 'references')['rows'][0]['item']
    assert record(summary='중복 재시도', dedupe_key='later') == carried
    assert len(repository.get_day('2026-12-09')['events']) == 1
    saved_tomorrow = save(client, tomorrow).json()
    assert approve(client, saved_tomorrow).status_code == 409
    clock[0] = datetime(2026, 12, 9, 10, 0, tzinfo=repository.KST)
    current = client.get('/worklogs/today').json()
    updated = save(client, current).json()
    assert approve(client, updated).status_code == 200
    backdated = record(occurred_at='2026-12-08T16:00:00+09:00')
    assert backdated['date'] == '2026-12-10'


def test_stale_edits_and_new_events_prevent_approval(environment):
    client, _, _, actor, _ = environment
    initial = client.get('/worklogs/today').json()
    saved = save(client, initial).json()
    assert save(client, initial, notes='오래된 화면').status_code == 409
    actor['role'] = 'approver'
    assert approve(client, initial).status_code == 409
    record()
    assert approve(client, saved).status_code == 409
    latest = client.get('/worklogs/today').json()
    assert approve(client, latest).status_code == 409
    saved = save(client, latest).json()
    assert approve(client, saved).status_code == 200


def test_population_refresh_preserves_authored_rows_and_requires_fresh_version(environment):
    client, _, engine, _, _ = environment
    initial = client.get('/worklogs/today').json()
    assert client.get('/worklogs/today').json()['version'] == initial['version']
    authored = deepcopy(initial['digital'])
    section(authored, 'resource_status')['rows'][0]['content'] = '직접 확인한 수'
    saved = save(client, initial, digital=authored).json()
    with Session(engine) as db:
        db.add(models.Person(military_number='digital-test-2', name='추가인원', branch='육군', rank='병장'))
        db.commit()
    assert save(client, saved).status_code == 409
    latest = client.get('/worklogs/today').json()
    assert latest['version'] == saved['version'] + 1
    assert section(latest['digital'], 'resource_status')['rows'][0]['content'] == '직접 확인한 수'
    old = record(occurred_at='2026-12-07T10:00:00+09:00')
    historical = client.get('/worklogs/' + old['date']).json()
    assert historical['population_captured_at'] is None
    assert section(historical['digital'], 'resource_status')['rows'] == []
    repository.sync_population(old['date'], {'total_people': 999})
    assert repository.get_day(old['date'])['population_captured_at'] is None


def test_deleted_population_row_does_not_reappear_after_disappearing_and_returning(environment):
    client, _, engine, _, _ = environment
    initial = client.get('/worklogs/today').json()
    authored = deepcopy(initial['digital'])
    section(authored, 'resource_status')['rows'] = []
    saved = save(client, initial, digital=authored).json()
    with Session(engine) as db:
        db.get(models.Person, 'digital-test-1').branch = '해군'
        db.commit()
    moved = client.get('/worklogs/today').json()
    assert len(section(moved['digital'], 'resource_status')['rows']) == 1
    save(client, moved)
    with Session(engine) as db:
        db.get(models.Person, 'digital-test-1').branch = '육군'
        db.commit()
    returned = client.get('/worklogs/today').json()
    rows = section(returned['digital'], 'resource_status')['rows']
    assert [(row['item'], row['content']) for row in rows] == [('해군 · 병장', '0명')]


@pytest.mark.parametrize('section_key', ['resource_status', 'unavailable'])
def test_automatic_category_returns_after_a_saved_verified_zero(environment, section_key):
    client, _, engine, _, _ = environment
    target = '육군 · 병장' if section_key == 'resource_status' else '육군 · 비활성'
    with Session(engine) as db:
        db.get(models.Person, 'digital-test-1').status = 'inactive'
        db.commit()
    initial = client.get('/worklogs/today').json()
    save(client, initial)
    with Session(engine) as db:
        person = db.get(models.Person, 'digital-test-1')
        if section_key == 'resource_status':
            person.branch = '해군'
        else:
            person.status = 'active'
        db.commit()
    empty = client.get('/worklogs/today').json()
    assert next(row for row in section(empty['digital'], section_key)['rows'] if row['item'] == target)['content'] == '0명'
    assert client.get('/worklogs/today').json()['version'] == empty['version']
    assert save(client, empty).status_code == 200
    with Session(engine) as db:
        person = db.get(models.Person, 'digital-test-1')
        person.branch = '육군'
        person.status = 'inactive'
        db.add(models.Person(military_number='digital-test-2', name='추가인원', branch='육군', rank='병장', status='inactive'))
        db.commit()
    returned = client.get('/worklogs/today').json()
    assert next(row for row in section(returned['digital'], section_key)['rows'] if row['item'] == target)['content'] == '2명'
    assert client.get('/worklogs/today').json()['version'] == returned['version']


def test_pdf_failure_rolls_back_digital_notes_and_version(environment, monkeypatch):
    client, path, _, _, _ = environment
    initial = client.get('/worklogs/today').json()
    before = repository.get_day(initial['date'])
    def fail(*args, **kwargs):
        raise FileNotFoundError('missing template')
    monkeypatch.setattr(pdf, 'render_pdf', fail)
    assert save(client, initial, notes='저장 실패').status_code == 503
    assert repository.get_day(initial['date']) == before
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT COUNT(*) FROM worklog_revision').fetchone()[0] == 0
        assert db.execute('SELECT digital_json FROM worklog_day').fetchone()[0] is None


def test_migration_preserves_old_pdf_and_does_not_invent_historical_digital_content(environment):
    client, path, _, _, _ = environment
    old_snapshot = {'date': '2025-01-02', 'events': [], 'notes': '기존 비고'}
    with sqlite3.connect(path) as db:
        db.executescript(repository.SCHEMA)
        db.execute('INSERT INTO worklog_day(date, created_at, notes) VALUES (?, ?, ?)', ('2025-01-02', '2025-01-02T12:00:00+09:00', '기존 비고'))
        db.execute('INSERT INTO worklog_revision VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                   ('2025-01-02', 1, '2025-01-02T12:00:00+09:00', 'legacy', 0, 0, json.dumps(old_snapshot), b'original-pdf'))
    detail = client.get('/worklogs/2025-01-02').json()
    assert detail['status'] == 'draft' and detail['version'] == 0
    assert section(detail['digital'], 'resource_status')['rows'] == []
    revision = client.get('/worklogs/2025-01-02/revisions/1').json()
    assert revision['digital'] is None and revision['notes'] == '기존 비고'
    assert client.get('/worklogs/2025-01-02/revisions/1/pdf').content == b'original-pdf'


@pytest.mark.parametrize('changes', [
    {'expected_version': None}, {'expected_version': True}, {'expected_event_id': -1},
    {'digital': {'schema_version': 1, 'sections': []}}, {'unrecognized': 'value'},
])
def test_invalid_edits_are_rejected_without_saved_revisions(environment, changes):
    client, _, _, _, _ = environment
    initial = client.get('/worklogs/today').json()
    assert save(client, initial, **changes).status_code == 422
    assert repository.get_day(initial['date'])['revisions'] == []


def test_omitted_digital_cannot_bypass_generated_content_limits(environment):
    client, _, _, _, _ = environment
    for index in range(301):
        record(summary=f'업무 {index}')
    initial = client.get('/worklogs/today').json()
    response = client.post('/worklogs/2026-12-08/confirm', json={
        'notes': '', 'expected_event_id': initial['last_event_id'], 'expected_version': initial['version'],
    })
    assert response.status_code == 422, response.text
    assert repository.get_day(initial['date'])['revisions'] == []


def test_append_and_approve_race_never_changes_a_closed_snapshot(environment):
    client, _, _, _, _ = environment
    initial = client.get('/worklogs/today').json()
    saved = save(client, initial).json()
    barrier = Barrier(2)
    def sign():
        barrier.wait(timeout=10)
        try:
            return repository.approve(saved['date'], expected_event_id=saved['last_event_id'],
                                      expected_version=saved['version'], actor='commander')
        except repository.ChangedWorkLog:
            return None
    def append():
        barrier.wait(timeout=10)
        return record()
    with ThreadPoolExecutor(max_workers=2) as executor:
        sign_future, append_future = executor.submit(sign), executor.submit(append)
        closed, event = sign_future.result(), append_future.result()
    if closed:
        assert event['date'] == '2026-12-09'
        assert repository.get_day(saved['date'])['events'] == []
    else:
        assert event['date'] == '2026-12-08'
        assert repository.get_day(saved['date'])['status'] == 'draft'
