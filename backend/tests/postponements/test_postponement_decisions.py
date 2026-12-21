"""Approval scope and cross-store decisions against a disposable shared SQLite DB."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import json

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from classifier_agent import submissions
from classifier_agent.verification import rules_catalog
from user.app import models
from user.app.api import postponements as api
from user.app.api import training as training_hours_api
from user.app.api import training_results as training_api
from user.app.database import Base, get_db
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.training_recalculation import TrainingRoundState
from user.app.models.training_schedule import TrainingSchedule, TrainingSession
from user.app.services import postponement_decisions as decisions
from user.app.services.person_status import current_review_statuses
from user.app.services.training import TrainingInputs, _matching_excusal_record_ids
from user.app.services.training_recalculation import _approved_for_record, recalculate_person


SUBMISSION_ID = 'qwen_' + 'a' * 32


@pytest.fixture
def setup(tmp_path, monkeypatch):
    path = tmp_path / 'shared.sqlite3'
    monkeypatch.setenv('CLASSIFIER_DB_PATH', str(path))
    monkeypatch.setenv('CLASSIFIER_DATA_DIR', str(tmp_path / 'classifier-files'))
    engine = create_engine(f'sqlite:///{path}', connect_args={'check_same_thread': False, 'timeout': 15})
    Base.metadata.create_all(engine)
    rules = rules_catalog()
    kind = 'postponement.illness'
    submissions.save({
        'id': SUBMISSION_ID, 'status': 'pending', 'military_number': '22-1',
        'filename': 'diagnosis.pdf', 'application_type': kind, 'reason_category': '질병',
        'analysis_state': 'completed', 'review_revision': 3, 'review_rules_version': rules['version'],
        'review_checks': {},
    })
    with Session(engine) as db:
        db.add(Person(military_number='22-1', name='테스트', branch='육군', rank='병장',
                      service_year=1, mobilization_status='동원미지정', position='행정병'))
        db.commit()
    service = FastAPI()
    service.include_router(api.router)
    service.include_router(training_hours_api.router)
    service.include_router(training_api.router)
    def session():
        with Session(engine, autoflush=False) as db:
            yield db
    service.dependency_overrides[get_db] = session
    with TestClient(service) as client:
        yield client, engine
    engine.dispose()


def create(client):
    response = client.post('/postponements', json={
        'person_id': '22-1', 'reason': 'caller', 'category': 'caller',
        'classifier_submission_id': SUBMISSION_ID,
    })
    assert response.status_code == 201, response.text
    assert response.json()['category'] == 'postponement.illness'
    assert response.json()['reason'] == '질병'
    return response.json()['id']


def scope(**changes):
    return {'start_date': '2026-05-11', 'end_date': '2026-05-13',
            'education_record_id': None, 'review_revision': 3,
            'review_checks': {row['id']: True for row in rules_catalog()['types']['postponement.illness']['review_items']},
            **changes}


def test_approval_requires_bounded_scope_and_current_checked_revision(setup):
    client, engine = setup
    item_id = create(client)
    for body, expected in [({}, 422), (scope(end_date=None), 422),
                           (scope(end_date='2026-05-10'), 422),
                           (scope(review_revision=None), 422), (scope(review_revision=2), 409)]:
        response = client.patch(f'/postponements/{item_id}/approve', json=body)
        assert response.status_code == expected, response.text
        assert submissions.get(SUBMISSION_ID)['status'] == 'pending'
    # Even legacy persisted checks cannot stand in for this session's review.
    submissions.update(SUBMISSION_ID, lambda item: item.update(review_checks=scope()['review_checks']))
    assert client.patch(f'/postponements/{item_id}/approve', json=scope(review_checks={})).status_code == 409
    with Session(engine) as db:
        item = db.get(Postponement, item_id)
        assert item.status == 'pending' and item.start_date is None


def test_approval_and_revocation_update_both_stores_and_expire(setup):
    client, engine = setup
    item_id = create(client)
    response = client.patch(f'/postponements/{item_id}/approve', json=scope(note='원본 확인'))
    assert response.status_code == 200, response.text
    approved = submissions.get(SUBMISSION_ID)
    assert approved['status'] == 'approved' and approved['note'] == '원본 확인'
    assert client.patch(f'/postponements/{item_id}/approve', json={}).status_code == 200
    with Session(engine) as db:
        item = db.get(Postponement, item_id)
        person = db.get(Person, '22-1')
        assert current_review_statuses(person, TrainingInputs(approved=[item]), date(2026, 5, 12)) == ['연기']
        assert current_review_statuses(person, TrainingInputs(approved=[item]), date(2026, 5, 14)) == []
    assert client.patch(f'/postponements/{item_id}/revoke').status_code == 200
    revoked = submissions.get(SUBMISSION_ID)
    assert revoked['status'] == 'revoked' and revoked['revoked_at']
    assert revoked['approved_at'] == approved['approved_at']
    assert revoked['review_revision'] > approved['review_revision']
    with Session(engine) as db:
        assert db.get(Postponement, item_id).status == 'revoked'


@pytest.mark.parametrize('operation', ['approve', 'reject', 'revoke'])
def test_recalculation_failure_rolls_back_document_and_business_status(setup, monkeypatch, operation):
    client, engine = setup
    item_id = create(client)
    if operation == 'revoke':
        assert client.patch(f'/postponements/{item_id}/approve', json=scope()).status_code == 200
    before = submissions.get(SUBMISSION_ID)
    def fail(*args, **kwargs):
        raise RuntimeError('injected recalculation failure')
    monkeypatch.setattr(decisions, 'recalculate_person', fail)
    with pytest.raises(RuntimeError, match='injected'):
        client.patch(f'/postponements/{item_id}/{operation}', json=scope())
    assert submissions.get(SUBMISSION_ID) == before
    with Session(engine) as db:
        item = db.get(Postponement, item_id)
        assert item.status == ('approved' if operation == 'revoke' else 'pending')


def test_rejection_is_atomic_and_does_not_require_approval_scope(setup):
    client, engine = setup
    item_id = create(client)
    response = client.patch(f'/postponements/{item_id}/reject', json={
        'note': '서류 보완 필요', 'review_revision': 3, 'review_checks': {'identity': True}})
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'rejected'
    assert submissions.get(SUBMISSION_ID)['status'] == 'declined'
    assert submissions.get(SUBMISSION_ID)['review_checks']['identity'] is True
    assert client.patch(f'/postponements/{item_id}/approve', json=scope()).status_code == 409


@pytest.mark.parametrize('operation', ['approve', 'reject'])
def test_final_decision_requires_current_revision_and_valid_session_checks(setup, operation):
    client, engine = setup
    item_id = create(client)
    before = submissions.get(SUBMISSION_ID)
    for change, status in [
        ({'review_revision': None}, 422), ({'review_revision': 2}, 409),
        ({'review_checks': {'unknown': True}}, 422),
        ({'review_checks': {'identity': 'true'}}, 422),
    ]:
        response = client.patch(f'/postponements/{item_id}/{operation}', json=scope(**change))
        assert response.status_code == status, response.text
        assert submissions.get(SUBMISSION_ID) == before
    with Session(engine) as db:
        assert db.get(Postponement, item_id).status == 'pending'


@pytest.mark.parametrize('kind', ['statutory.police', 'statutory.firefighter'])
def test_employed_public_service_hold_has_open_end_until_recorded_loss_of_status(setup, kind):
    client, engine = setup
    submissions.update(SUBMISSION_ID, lambda item: item.update(application_type=kind, reason_category='재직'))
    created = client.post('/postponements', json={
        'person_id': '22-1', 'reason': '재직', 'classifier_submission_id': SUBMISSION_ID,
    })
    assert created.status_code == 201, created.text
    item_id = created.json()['id']
    checks = {row['id']: True for row in rules_catalog()['types'][kind]['review_items']}
    response = client.patch(f'/postponements/{item_id}/approve', json=scope(end_date=None, review_checks=checks))
    assert response.status_code == 200, response.text
    assert submissions.get(SUBMISSION_ID)['approval_scope']['end_date'] is None
    records = [Education(id=i, scheduled_date=day, training_year=day.year, person_id='22-1')
               for i, day in enumerate([date(2026, 5, 10), date(2026, 5, 11), date(2027, 1, 11)], 1)]
    with Session(engine) as db:
        item = db.get(Postponement, item_id)
        assert _matching_excusal_record_ids(records, [item]) == {2, 3}
        assert [_approved_for_record([item], row, 'hold') != [] for row in records] == [False, True, True]
    closed = correct(client, end_date='2026-12-01', review_checks=checks, change_reason='퇴직에 따른 보류 해소')
    assert closed.status_code == 200, closed.text
    with Session(engine) as db:
        item = db.get(Postponement, item_id)
        assert _matching_excusal_record_ids(records, [item]) == {2}
        assert _approved_for_record([item], records[2], 'hold') == []
    assert closed.json()['decision_history'][-1]['before']['scope']['end_date'] is None


def test_foreign_training_cannot_be_selected_and_linked_training_does_not_expand_scope(setup):
    client, engine = setup
    item_id = create(client)
    with Session(engine) as db:
        db.add(Person(military_number='other', name='다른 대상자'))
        db.flush()
        records = [Education(person_id=owner, education_year=1, training_year=2026,
                             scheduled_date=date(2026, 5, 12), training_type=kind)
                   for owner, kind in [('22-1', '기본훈련'), ('22-1', '작계훈련'), ('other', '기본훈련')]]
        db.add_all(records)
        db.commit()
        selected_id, other_id, foreign_id = [row.id for row in records]
    assert client.patch(f'/postponements/{item_id}/approve', json=scope(education_record_id=foreign_id)).status_code == 422
    assert client.patch(f'/postponements/{item_id}/approve', json=scope(
        education_record_id=selected_id, start_date='2026-06-01', end_date='2026-06-03',
    )).status_code == 422
    response = client.patch(f'/postponements/{item_id}/approve', json=scope(education_record_id=selected_id))
    assert response.status_code == 200, response.text
    assert response.json()['training_year'] == 2026
    with Session(engine) as db:
        item = db.get(Postponement, item_id)
        records = list(db.scalars(select(Education).where(Education.person_id == '22-1')))
        assert _matching_excusal_record_ids(records, [item]) == {selected_id}
        assert _approved_for_record([item], db.get(Education, other_id), 'delay') == []
        item.education_record_id = None
        assert _matching_excusal_record_ids(records, [item]) == {selected_id, other_id}


def test_review_context_returns_actual_training_period_and_application(setup):
    client, engine = setup
    item_id = create(client)
    with Session(engine) as db:
        schedule = TrainingSchedule(title='훈련', training_type='동원훈련Ⅰ형', training_round=1, service_year=1)
        db.add(schedule)
        db.flush()
        db.add_all([TrainingSession(schedule_id=schedule.id, day_number=i, session_date=date(2026, 10, day))
                    for i, day in enumerate([5, 6, 7], 1)])
        db.add(Education(person_id='22-1', education_year=1, training_year=2026,
                         schedule_id=schedule.id, scheduled_date=date(2026, 10, 5)))
        db.commit()
    response = client.get(f'/postponements/submissions/{SUBMISSION_ID}/review-context')
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['trainings'][0]['start_date'] == '2026-10-05'
    assert data['trainings'][0]['end_date'] == '2026-10-07'
    assert data['application']['id'] == item_id
    assert data['application']['start_date'] is None


@pytest.mark.parametrize('original', ['valid', 'missing', 'damaged'])
def test_review_context_refines_period_evidence_without_changing_dates_or_stored_data(setup, original):
    import fitz
    from backend.tests.classifier.helpers import document

    client, engine = setup
    extraction = document('postponement.illness', {
        'admission_date': '2026-05-11', 'discharge_date': '2026-05-13',
    })
    stale_box = [15, 20, 285, 150]
    for field in extraction['fields'].values():
        field['evidence'][0]['bbox'] = stale_box.copy()
    submissions.update(SUBMISSION_ID, lambda item: item.update(
        extraction=extraction, received_on='2026-05-11',
    ))
    path = submissions.root() / (SUBMISSION_ID + '.pdf')
    if original == 'valid':
        with fitz.open() as pdf:
            page = pdf.new_page(width=300, height=200)
            page.insert_text((30, 50), 'admission_date: 2026-05-11', fontsize=10)
            page.insert_text((30, 90), 'discharge_date: 2026-05-13', fontsize=10)
            pdf.save(path)
    elif original == 'damaged':
        path.write_bytes(b'not a readable PDF')

    def database_snapshot():
        with Session(engine) as db:
            tables = {table.name: sorted((tuple(row) for row in db.execute(select(table))), key=repr)
                      for table in Base.metadata.sorted_tables}
            stored = decisions.submission_in_session(db, SUBMISSION_ID)
        return tables, stored

    before_tables, before_item = database_snapshot()
    expected = api.suggest_period(before_item)
    response = client.get(f'/postponements/submissions/{SUBMISSION_ID}/review-context')
    assert response.status_code == 200, response.text
    actual = response.json()['period_suggestion']
    assert (actual['start_date'], actual['end_date']) == ('2026-05-11', '2026-05-13')

    if original == 'valid':
        proof = actual['date_evidence']['end_date']['evidence']
        assert proof and all(item['bbox'] != stale_box for item in proof)
        assert all(item['bbox'][3] - item['bbox'][1] < 25 for item in proof)
        assert all(item['bbox'][1] > 60 for item in proof)

        def without_boxes(value):
            if isinstance(value, dict):
                return {key: without_boxes(item) for key, item in value.items() if key != 'bbox'}
            if isinstance(value, list):
                return [without_boxes(item) for item in value]
            return value

        assert without_boxes(actual) == without_boxes(expected)
    else:
        assert actual == expected
    assert database_snapshot() == (before_tables, before_item)


def test_opposite_concurrent_decisions_cannot_split_status(setup):
    client, engine = setup
    item_id = create(client)
    def decide(decision):
        with Session(engine, autoflush=False) as db:
            item = db.get(Postponement, item_id)
            try:
                decisions.decide_postponement(
                    db, item, decision, 'reviewer', expected_revision=3,
                    checks=scope()['review_checks'],
                    scope={'start_date': date(2026, 5, 11), 'end_date': date(2026, 5, 13)},
                )
                return 200
            except HTTPException as exc:
                return exc.status_code
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(decide, ['approved', 'declined']))
    assert sorted(results) == [200, 409]
    with Session(engine) as db:
        item = db.get(Postponement, item_id)
        assert submissions.get(SUBMISSION_ID)['status'] == ('approved' if item.status == 'approved' else 'declined')


def test_missing_source_never_creates_or_approves_orphan_record(setup):
    client, engine = setup
    assert client.post('/postponements', json={
        'person_id': '22-1', 'reason': 'test', 'classifier_submission_id': 'qwen_' + 'b' * 32,
    }).status_code == 404
    with Session(engine) as db:
        assert db.scalar(select(Postponement)) is None


def test_legacy_split_decision_is_not_silently_approved_with_new_scope(setup):
    client, engine = setup
    item_id = create(client)
    submissions.update(SUBMISSION_ID, lambda item: item.update(status='approved'))
    response = client.patch(f'/postponements/{item_id}/approve', json=scope())
    assert response.status_code == 409
    with Session(engine) as db:
        assert db.get(Postponement, item_id).status == 'pending'


def test_linked_application_cannot_change_document_category(setup):
    client, engine = setup
    item_id = create(client)
    assert client.patch(f'/postponements/{item_id}', json={'type': 'hold'}).status_code == 422
    with Session(engine) as db:
        item = db.get(Postponement, item_id)
        item.type = 'hold'
        db.commit()
    assert client.patch(f'/postponements/{item_id}/approve', json=scope()).status_code == 409
    assert submissions.get(SUBMISSION_ID)['status'] == 'pending'


def correction(**changes):
    document = submissions.get(SUBMISSION_ID)
    return {
        'decision': 'approved', 'review_revision': document['review_revision'],
        'review_checks': scope()['review_checks'], 'note': document.get('note'),
        'change_reason': '원본 대조 후 처리 결과 정정',
        'start_date': '2026-05-11', 'end_date': '2026-05-13', 'education_record_id': None,
        **changes,
    }


def correct(client, **changes):
    return client.patch(f'/postponements/submissions/{SUBMISSION_ID}/decision', json=correction(**changes))


@pytest.mark.parametrize('training_round', [1, 2, 3])
@pytest.mark.parametrize('decision_path', ['pending', 'declined', 'approved', 'corrected'])
def test_document_decision_controls_next_roster_round(setup, training_round, decision_path):
    client, engine = setup
    approved = decision_path in {'approved', 'corrected'}
    expected_round = training_round if approved else min(3, training_round + 1)
    today = date.today()
    training_dates = [today - timedelta(days=training_round - number + 1)
                      for number in range(1, training_round + 1)]
    with Session(engine) as db:
        records = [Education(
            person_id='22-1', education_year=1, training_year=training_date.year,
            scheduled_date=training_date,
            training_type='동원훈련Ⅱ형', training_round=number,
            attendance_status='무단불참', training_hours=0, confirmed_by='확정자',
        ) for number, training_date in enumerate(training_dates, start=1)]
        schedules = [TrainingSchedule(
            title=f'{number}차 재부과', training_type='동원훈련Ⅱ형',
            training_round=number, service_year=1,
            sessions=[TrainingSession(day_number=1, session_date=today + timedelta(days=14),
                                      credited_hours=32)],
        ) for number in [expected_round, 2 if expected_round == 1 else 1]]
        db.add_all([*records, *schedules])
        db.flush()
        recalculate_person(db, '22-1')
        db.commit()
        record_id = records[-1].id
        training_date = records[-1].scheduled_date.isoformat()
        valid_schedule_id, wrong_schedule_id = [row.id for row in schedules]
        assert db.scalar(select(TrainingRoundState.current_round).where(
            TrainingRoundState.person_id == '22-1',
            TrainingRoundState.training_type == '동원훈련Ⅱ형',
        )) == min(3, training_round + 1)

    item_id = create(client)
    training_scope = {'start_date': training_date, 'end_date': training_date,
                      'education_record_id': record_id}
    if decision_path in {'declined', 'corrected'}:
        rejected = client.patch(f'/postponements/{item_id}/reject', json={
            'note': '증빙 부족', 'review_revision': 3, 'review_checks': scope()['review_checks']})
        assert rejected.status_code == 200, rejected.text
    if approved:
        response = (
            correct(client, **training_scope) if decision_path == 'corrected'
            else client.patch(f'/postponements/{item_id}/approve', json=scope(**training_scope))
        )
        assert response.status_code == 200, response.text

    with Session(engine) as db:
        assert db.scalar(select(TrainingRoundState.current_round).where(
            TrainingRoundState.person_id == '22-1',
            TrainingRoundState.training_type == '동원훈련Ⅱ형',
        )) == expected_round

    progress = client.get('/reservists/22-1/training-hours')
    assert progress.status_code == 200, progress.text
    for record in progress.json()['records']:
        assert record['attendance_status'] == '무단불참'
        assert record['effective_attendance_status'] == (
            '연기' if approved and record['id'] == record_id else '무단불참'
        )

    base_url = '/reservists/training-schedules'
    candidates = client.get(f'{base_url}/{valid_schedule_id}/assignment-candidates')
    assert candidates.status_code == 200, candidates.text
    assert candidates.json()['training_targets'] == [{
        'military_number': '22-1', 'training_round': expected_round, 'assignment_error': None,
    }]
    assert candidates.json()['military_numbers'] == ['22-1']
    invalid = client.post(f'{base_url}/{wrong_schedule_id}/roster', json={'person_ids': ['22-1']})
    assert invalid.status_code == 422, invalid.text
    assigned = client.post(f'{base_url}/{valid_schedule_id}/roster', json={'person_ids': ['22-1']})
    assert assigned.status_code == 201, assigned.text
    with Session(engine) as db:
        record = db.get(Education, assigned.json()['assigned'][0]['education_id'])
        assert record.training_round == expected_round
        assert record.attendance_status == 'scheduled'


@pytest.mark.parametrize('linked', [True, False])
def test_effective_training_status_respects_scope_hours_and_decision_changes(setup, linked):
    client, engine = setup
    cases = [
        ('scheduled', 0, 'manual', date(2026, 5, 12)),
        ('무단불참', 0, 'manual', date(2026, 5, 12)),
        ('scheduled', 0, 'manual', date(2026, 5, 14)),
        ('completed', 32, 'manual', date(2026, 5, 12)),
        ('조기퇴소', 8, 'manual', date(2026, 5, 12)),
        ('completed', 0, 'manual', date(2026, 5, 12)),
        ('scheduled', 0, 'estimated', date(2026, 5, 12)),
    ]
    with Session(engine) as db:
        records = [Education(
            person_id='22-1', education_year=1, training_year=2026,
            training_type='동원훈련Ⅱ형', training_round=1, scheduled_date=day,
            attendance_status=status, training_hours=hours, source_kind=source,
        ) for status, hours, source, day in cases]
        db.add_all(records)
        db.commit()
        record_ids = [row.id for row in records]
    item_id = create(client)
    training_scope = {'education_record_id': record_ids[0] if linked else None}
    approved = client.patch(f'/postponements/{item_id}/approve', json=scope(**training_scope))
    assert approved.status_code == 200, approved.text

    def check_display(is_approved):
        response = client.get('/reservists/22-1/training-hours')
        assert response.status_code == 200, response.text
        actual = {row['id']: row for row in response.json()['records']}
        for index, (status, hours, _, _) in enumerate(cases):
            row = actual[record_ids[index]]
            expected = '연기' if is_approved and (index == 0 or (index == 1 and not linked)) else status
            assert row['effective_attendance_status'] == expected
            assert row['attendance_status'] == status
            assert row['training_hours'] == hours
        with Session(engine) as db:
            assert [db.get(Education, record_id).attendance_status for record_id in record_ids] == [
                row[0] for row in cases
            ]

    check_display(True)
    assert correct(client, decision='declined').status_code == 200
    check_display(False)
    assert correct(client, **training_scope).status_code == 200
    check_display(True)
    assert client.patch(f'/postponements/{item_id}/revoke').status_code == 200
    check_display(False)


@pytest.mark.parametrize('operation', ['post', 'patch'])
def test_manual_training_write_does_not_extend_linked_deferral_to_other_training(setup, operation):
    client, engine = setup
    training_date = date.today() - timedelta(days=7)
    next_date = date.today() + timedelta(days=7)
    with Session(engine) as db:
        db.get(Person, '22-1').service_year = 5
        records = [Education(
            person_id='22-1', education_year=5, training_year=training_date.year,
            scheduled_date=training_date, training_type=kind, training_round=1,
            attendance_status='무단불참', training_hours=0, confirmed_by='확정자',
        ) for kind in ['기본훈련', '작계훈련(전·후반기)']]
        db.add_all(records)
        next_record = Education(
            person_id='22-1', education_year=5, training_year=next_date.year,
            scheduled_date=next_date, training_type='작계훈련(전·후반기)', training_round=2,
            attendance_status='scheduled', training_hours=0,
        ) if operation == 'patch' else None
        if next_record is not None:
            db.add(next_record)
        db.commit()
        linked_id = records[0].id
        next_id = next_record.id if next_record is not None else None
    item_id = create(client)
    approved = client.patch(f'/postponements/{item_id}/approve', json=scope(
        education_record_id=linked_id, start_date=training_date.isoformat(),
        end_date=training_date.isoformat(),
    ))
    assert approved.status_code == 200, approved.text
    url = '/reservists/22-1/training-hours'
    payload = {
        'service_year': 5, 'training_year': next_date.year, 'scheduled_date': next_date.isoformat(),
        'training_type': '작계훈련(전·후반기)', 'attendance_status': 'scheduled', 'training_hours': 0,
    }
    if operation == 'patch':
        url += f'/{next_id}'
        payload['expected_version'] = 1
    request = getattr(client, operation)
    wrong_round = request(url, json={**payload, 'training_round': 1})
    assert wrong_round.status_code == 422, wrong_round.text
    correct_round = request(url, json={**payload, 'training_round': 2})
    assert correct_round.status_code == (201 if operation == 'post' else 200), correct_round.text
    assert correct_round.json()['training_round'] == 2


def raw_document(engine):
    with engine.connect() as connection:
        return connection.exec_driver_sql('SELECT payload FROM submissions WHERE id=?', (SUBMISSION_ID,)).scalar_one()


def test_result_revisions_preserve_initial_and_every_before_after_and_training_effect(setup):
    client, engine = setup
    item_id = create(client)
    with Session(engine) as db:
        record = Education(person_id='22-1', education_year=1, training_year=2026,
                           scheduled_date=date(2026, 5, 12), training_type='기본훈련')
        db.add(record)
        db.commit()
        record_id = record.id
    assert client.patch(f'/postponements/{item_id}/approve', json=scope(note='최초 승인')).status_code == 200
    first = submissions.get(SUBMISSION_ID)['decision_history'][0]
    assert first['action'] == 'initial' and first['after']['note'] == '최초 승인'
    assert first['at'] and first['actor'] is None
    with Session(engine) as db:
        assert _approved_for_record([db.get(Postponement, item_id)], db.get(Education, record_id), 'delay')
    rejected = correct(client, decision='declined', note='증빙 부족으로 반려')
    assert rejected.status_code == 200, rejected.text
    history = rejected.json()['decision_history']
    assert history[0] == first
    assert history[1]['before'] == first['after']
    assert history[1]['after']['status'] == 'declined'
    assert history[1]['after']['approved_at'] is None
    assert history[1]['at'] == rejected.json()['decided_at']
    with Session(engine) as db:
        assert db.get(Postponement, item_id).status == 'rejected'
        assert _approved_for_record([db.get(Postponement, item_id)], db.get(Education, record_id), 'delay') == []
    approved = correct(client, note='보완 자료 확인 후 재승인', end_date='2026-05-14')
    assert approved.status_code == 200, approved.text
    assert approved.json()['decision_history'][:2] == history
    entry = approved.json()['decision_history'][2]
    assert entry['before'] == history[-1]['after']
    assert entry['after']['scope']['end_date'] == '2026-05-14'
    assert entry['reason'] == '원본 대조 후 처리 결과 정정'
    with Session(engine) as db:
        assert db.get(Postponement, item_id).end_date == date(2026, 5, 14)
        assert _approved_for_record([db.get(Postponement, item_id)], db.get(Education, record_id), 'delay')
    assert 'decision_history' not in submissions.list_summaries()[0]
    assert 'approval_scope' not in submissions.list_summaries()[0]


@pytest.mark.parametrize('changes,code', [
    ({'review_revision': 0}, 409), ({'change_reason': '  '}, 422),
    ({'actor': '위조 처리자'}, 422), ({'decision_history': []}, 422),
    ({'review_checks': {'unknown': True}}, 422), ({'review_checks': {}}, 409),
    ({'review_checks': {'identity': 'true'}}, 422),
    ({'start_date': None}, 422), ({'end_date': '2026-05-10'}, 422),
    ({'education_record_id': 999}, 422), ({'decision': 'pending'}, 422),
])
def test_invalid_correction_rolls_back_every_field(setup, changes, code):
    client, engine = setup
    item_id = create(client)
    assert client.patch(f'/postponements/{item_id}/approve', json=scope()).status_code == 200
    before = raw_document(engine)
    response = correct(client, note='실패해야 하는 수정', **changes)
    assert response.status_code == code, response.text
    assert raw_document(engine) == before
    with Session(engine) as db:
        item = db.get(Postponement, item_id)
        assert item.status == 'approved' and item.end_date == date(2026, 5, 13)


def test_noop_and_analysis_in_progress_do_not_create_revision(setup):
    client, engine = setup
    item_id = create(client)
    assert correct(client).status_code == 409
    assert client.patch(f'/postponements/{item_id}/approve', json=scope()).status_code == 200
    before = raw_document(engine)
    response = correct(client)
    assert response.status_code == 422 and '변경된' in response.json()['detail']
    assert raw_document(engine) == before
    submissions.update(SUBMISSION_ID, lambda row: row.update(analysis_state='analyzing'))
    before = raw_document(engine)
    assert correct(client, note='분석중 수정').status_code == 409
    assert raw_document(engine) == before


def test_legacy_completed_record_is_preserved_without_inventing_history(setup):
    client, engine = setup
    item_id = create(client)
    old_at = '2026-04-17T01:02:03+00:00'
    submissions.update(SUBMISSION_ID, lambda row: row.update(
        status='declined', decided_at=old_at, note='기존 반려 내용', decision_history=[]))
    with Session(engine) as db:
        db.get(Postponement, item_id).status = 'rejected'
        db.commit()
    before_raw = raw_document(engine)
    legacy = submissions.get(SUBMISSION_ID)['decision_history'][0]
    assert legacy['legacy'] is True and legacy['at'] == old_at
    assert legacy['actor'] is None and legacy['before'] is None
    assert raw_document(engine) == before_raw  # Reading does not rewrite a legacy record.
    response = correct(client, decision='declined', note='기존 반려 비고 정정')
    assert response.status_code == 200, response.text
    history = response.json()['decision_history']
    assert history[0] == legacy
    assert history[1]['before']['note'] == '기존 반려 내용'
    assert history[1]['after']['note'] == '기존 반려 비고 정정'
    assert json.loads(raw_document(engine))['decision_history'] == history


def test_legacy_unknown_date_and_actor_stay_unknown(setup):
    client, engine = setup
    submissions.update(SUBMISSION_ID, lambda row: row.update(status='declined'))
    response = correct(client, decision='declined', note='이전 기록의 비고 보완')
    assert response.status_code == 200, response.text
    first = response.json()['decision_history'][0]
    assert first['at'] is None and first['actor'] is None


def test_correction_clears_removed_training_year_and_old_hold_markers(setup):
    client, engine = setup
    item_id = create(client)
    with Session(engine) as db:
        record = Education(person_id='22-1', education_year=1, training_year=2026,
                           scheduled_date=date(2026, 5, 12), training_type='기본훈련')
        db.add(record)
        db.commit()
        record_id = record.id
    assert client.patch(f'/postponements/{item_id}/approve', json=scope(education_record_id=record_id)).status_code == 200
    marker = datetime(2026, 6, 1, 1, 2, 3)
    with Session(engine) as db:
        item = db.get(Postponement, item_id)
        item.hold_ended_recalculated_at = marker
        item.resolution_reported_at = marker
        db.commit()
    response = correct(client, end_date='2027-05-13', education_record_id=None)
    assert response.status_code == 200, response.text
    change = response.json()['decision_history'][-1]
    assert change['before']['scope']['training_year'] == 2026
    assert change['after']['scope']['training_year'] is None
    assert change['before']['resolution_reported_at'].startswith('2026-06-01')
    assert change['after']['resolution_reported_at'] is None
    assert change['after']['hold_ended_recalculated_at'] is None
    with Session(engine) as db:
        item = db.get(Postponement, item_id)
        assert item.training_year is None and item.education_record_id is None
        assert item.resolution_reported_at is None and item.hold_ended_recalculated_at is None


@pytest.mark.parametrize('linked', [True, False])
def test_recalculation_failure_rolls_back_correction_and_new_link(setup, monkeypatch, linked):
    client, engine = setup
    item_id = create(client) if linked else None
    if linked:
        assert client.patch(f'/postponements/{item_id}/reject', json={
            'note': '원래 반려', 'review_revision': 3, 'review_checks': scope()['review_checks']}).status_code == 200
    else:
        submissions.update(SUBMISSION_ID, lambda row: row.update(status='declined', note='원래 반려'))
    before = raw_document(engine)
    def fail(*args, **kwargs):
        raise RuntimeError('correction recalculation failed')
    monkeypatch.setattr(decisions, 'recalculate_person', fail)
    with pytest.raises(RuntimeError, match='correction recalculation'):
        correct(client, note='재승인')
    assert raw_document(engine) == before
    with Session(engine) as db:
        item = db.scalar(select(Postponement))
        assert (item.status == 'rejected') if linked else item is None


def test_unlinked_rejection_can_edit_note_and_requires_identity_to_approve(setup):
    client, engine = setup
    submissions.update(SUBMISSION_ID, lambda row: row.update(status='declined', military_number=''))
    assert correct(client, note='승인 불가').status_code == 422
    response = correct(client, decision='declined', note='미연결 문서 비고 정정')
    assert response.status_code == 200, response.text
    with Session(engine) as db:
        assert db.scalar(select(Postponement)) is None
    submissions.update(SUBMISSION_ID, lambda row: row.update(military_number='22-1'))
    response = correct(client, note='대상자가 연결된 반려 건 재승인')
    assert response.status_code == 200, response.text
    with Session(engine) as db:
        item = db.scalar(select(Postponement))
        assert item.status == 'approved' and item.person_id == '22-1'


def test_authenticated_actor_is_recorded_for_initial_correction_and_revocation(setup):
    from user.app.models.user import User
    from user.app.services.auth import issue_session
    client, engine = setup
    with Session(engine) as db:
        reviewer = User(username='검토자', password_hash='unused', role='approver')
        db.add(reviewer)
        db.flush()
        token, _ = issue_session(db, reviewer)
        db.commit()
    client.headers['Authorization'] = 'Bearer ' + token
    item_id = create(client)
    assert client.patch(f'/postponements/{item_id}/approve', json=scope()).status_code == 200
    assert correct(client, note='등록 계정으로 수정').status_code == 200
    assert client.patch(f'/postponements/{item_id}/revoke').status_code == 200
    history = submissions.get(SUBMISSION_ID)['decision_history']
    assert [entry['actor'] for entry in history] == ['검토자'] * 3
    assert [entry['action'] for entry in history] == ['initial', 'correction', 'revocation']
    assert history[-1]['before'] == history[-2]['after']


def test_concurrent_corrections_only_one_wins(setup):
    client, engine = setup
    item_id = create(client)
    assert client.patch(f'/postponements/{item_id}/approve', json=scope()).status_code == 200
    body = correction()
    def revise(note):
        with Session(engine, autoflush=False) as db:
            try:
                decisions.revise_document_decision(
                    db, SUBMISSION_ID, 'approved', 'reviewer', actor_user_id=None,
                    note=note, change_reason='정정', expected_revision=body['review_revision'],
                    checks=body['review_checks'], scope={'start_date': date(2026, 5, 11),
                                                       'end_date': date(2026, 5, 13),
                                                       'education_record_id': None},
                )
                return 200
            except HTTPException as exc:
                return exc.status_code
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(revise, ['첫 수정', '동시 수정'])) == [200, 409]
    assert len(submissions.get(SUBMISSION_ID)['decision_history']) == 2
