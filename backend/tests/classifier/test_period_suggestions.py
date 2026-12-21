"""Document-backed date suggestions; synthetic evidence and disposable storage only."""

from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from classifier_agent import submissions
from classifier_agent.periods import document_period, suggest_period
from classifier_agent.verification import rules_catalog
from user.app import models  # noqa: F401
from user.app.api import postponements as api
from user.app.database import Base, get_db
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from backend.tests.classifier.helpers import document


SUBMISSION_ID = 'qwen_' + 'b' * 32


def submission(kind='postponement.illness', values=None, **changes):
    return {
        'id': SUBMISSION_ID,
        'application_type': kind,
        'status': 'pending',
        'analysis_state': 'completed',
        'created_at': '2026-04-16T16:00:00+00:00',
        'extraction': document(kind, values or {}),
        'context': {},
        **changes,
    }


@pytest.mark.parametrize('kind', [kind for kind in rules_catalog()['types']
                                if kind not in {'statutory.police', 'statutory.firefighter'}])
def test_receipt_is_initial_start_except_qualifying_public_service(kind):
    item = submission(kind, {'issued_on': '2026-04-01'}, received_on='2026-04-10')
    result = suggest_period(item)

    assert result['start_date'] == '2026-04-10'
    start = result['date_evidence']['start_date']
    assert start['fields'] == ['received_on'] and start['evidence'] == []
    assert '신청 접수일' in start['basis']


@pytest.mark.parametrize('kind', ['statutory.police', 'statutory.firefighter'])
def test_police_and_firefighter_hold_uses_appointment_and_ongoing_employment(kind):
    item = submission(kind, {'employment_start': '2021-03-01', 'current_employment': True},
                      received_on='2026-12-21')
    before = deepcopy(item)
    result = suggest_period(item)
    assert result['start_date'] == '2021-03-01'
    assert result['end_date'] is None and result['ongoing'] is True
    assert result['status'] == 'suggested'
    assert result['end_condition'] == 'employment_ends'
    assert result['date_evidence']['start_date']['fields'] == ['employment_start']
    assert result['date_evidence']['end_date']['fields'] == ['current_employment']
    assert result['warnings'] == []
    assert item == before


@pytest.mark.parametrize('kind', ['statutory.police', 'statutory.firefighter'])
def test_public_service_end_is_documented_loss_of_status_not_receipt_or_year_end(kind):
    result = suggest_period(submission(kind, {
        'employment_start': '2021-03-01', 'employment_end': '2026-12-01',
        'current_employment': False,
    }, received_on='2026-12-21'))
    assert (result['start_date'], result['end_date']) == ('2021-03-01', '2026-12-01')
    assert result['status'] == 'suggested' and not result['ongoing']


@pytest.mark.parametrize('values', [
    {'current_employment': True},
    {'employment_start': '2021-03-01'},
    {'employment_start': '2021-03-01', 'current_employment': False},
])
def test_unknown_service_dates_or_unconfirmed_current_service_need_manual_confirmation(values):
    result = suggest_period(submission('statutory.police', values, received_on='2026-12-21'))
    assert result['status'] == 'partial'
    assert result['end_date'] is None
    assert result['start_date'] == values.get('employment_start')
    assert result['warnings']


def test_unverified_current_employment_cannot_suggest_ongoing_hold():
    item = submission('statutory.firefighter', {'employment_start': '2021-03-01', 'current_employment': True})
    item['extraction']['fields']['current_employment']['evidence'][0]['quote'] = '문서에 없는 재직 문구'
    result = suggest_period(item)
    assert result['status'] == 'needs_review'
    assert result['ongoing'] is False and result['end_date'] is None


@pytest.mark.parametrize('opinion', [
    '진단일로부터 약 8주의 안정 및 가료가 필요할 것으로 사료됩니다.',
    '8주의 안정 및 가료가 필요할 것으로 사료됩니다.',
])
def test_illness_duration_uses_diagnosis_date_and_includes_first_day(opinion):
    item = submission(values={'diagnosis_date': '2026-04-16', 'treatment_opinion': opinion})
    before = deepcopy(item)

    result = document_period(item)

    assert (result['start_date'], result['end_date']) == ('2026-04-16', '2026-06-10')
    assert result['status'] == 'suggested'
    assert result['basis'] and result['provision']
    sources = {source['field']: source for source in result['sources']}
    assert {'diagnosis_date', 'treatment_opinion'} <= sources.keys()
    assert sources['treatment_opinion']['evidence'] == item['extraction']['fields']['treatment_opinion']['evidence']
    for key in ('start_date', 'end_date'):
        endpoint = result['date_evidence'][key]
        assert endpoint['value'] == result[key]
        assert endpoint['fields'] == ['diagnosis_date', 'treatment_opinion']
        assert endpoint['evidence'] == [
            *item['extraction']['fields']['diagnosis_date']['evidence'],
            *item['extraction']['fields']['treatment_opinion']['evidence'],
        ]
    assert result['date_evidence']['end_date']['basis'] == '진단일 2026-04-16 기준 8주(56일), 시작일 포함 → 2026-06-10'
    assert ('별도 기산점이 없어' in result['date_evidence']['start_date']['basis']) == ('진단일' not in opinion)
    assert item == before
    application = suggest_period({**item, 'received_on': '2026-04-17', 'created_at': '2026-04-28T00:00:00Z'})
    assert (application['start_date'], application['end_date']) == ('2026-04-17', '2026-06-10')
    assert application['date_evidence']['end_date'] == result['date_evidence']['end_date']


def test_calendar_month_duration_is_not_converted_to_180_days():
    result = document_period(submission(values={
        'diagnosis_date': '2026-01-31',
        'treatment_opinion': '진단일로부터 6개월 치료가 필요함.',
    }))

    assert (result['start_date'], result['end_date']) == ('2026-01-31', '2026-07-30')
    basis = result['date_evidence']['end_date']['basis']
    assert '6개월(달력 기준)' in basis and '시작일 포함' in basis
    assert '180일' not in basis


@pytest.mark.parametrize(('start', 'end'), [
    ('2026-01-31', '2026-02-28'),
    ('2028-01-31', '2028-02-29'),
    ('2026-02-28', '2026-03-27'),
])
def test_calendar_month_end_respects_missing_corresponding_day(start, end):
    result = document_period(submission(values={
        'diagnosis_date': start, 'treatment_opinion': '진단일로부터 1개월 치료가 필요함.',
    }))

    assert (result['start_date'], result['end_date']) == (start, end)


def test_explicit_hospital_period_does_not_require_numeric_treatment_opinion():
    item = submission(values={
        'admission_date': '2026-04-16', 'discharge_date': '2026-04-30',
        'treatment_opinion': '입원하여 치료 중입니다.',
    })
    result = document_period(item)

    assert (result['start_date'], result['end_date']) == ('2026-04-16', '2026-04-30')
    assert result['status'] == 'suggested'
    assert 'treatment_opinion' in {source['field'] for source in result['sources']}
    for key, field in [('start_date', 'admission_date'), ('end_date', 'discharge_date')]:
        endpoint = result['date_evidence'][key]
        assert endpoint['fields'] == [field]
        assert endpoint['evidence'] == item['extraction']['fields'][field]['evidence']
        assert f'문서에 기재된 날짜 {result[key]}' in endpoint['basis']


def test_differing_hospital_and_treatment_periods_need_review():
    result = document_period(submission(values={
        'admission_date': '2026-04-16', 'discharge_date': '2026-04-30',
        'diagnosis_date': '2026-04-16', 'treatment_opinion': '진단일로부터 8주 치료가 필요함.',
    }))

    assert result['end_date'] is None
    assert result['status'] == 'needs_review'
    assert all(endpoint == {'value': None, 'basis': '', 'evidence': [], 'fields': []}
               for endpoint in result['date_evidence'].values())


@pytest.mark.parametrize(('field', 'value'), [
    ('treatment_start', '2026-04-01'),
    ('treatment_end', '2026-06-11'),
])
def test_partial_explicit_treatment_dates_cannot_be_hidden_by_calculated_period(field, value):
    result = document_period(submission(values={
        field: value,
        'diagnosis_date': '2026-04-16', 'treatment_opinion': '진단일로부터 8주 치료가 필요함.',
    }))

    assert result['end_date'] is None
    assert result['status'] == 'needs_review'


@pytest.mark.parametrize('opinion', [
    '진단일로부터 4주 치료가 필요합니다. 진단일로부터 8주 치료가 필요합니다.',
    '수술일로부터 8주 치료가 필요합니다.',
    '진단일로부터 8주 치료가 필요하지 않습니다.',
])
def test_ambiguous_negated_or_unavailable_anchor_does_not_invent_end(opinion):
    result = document_period(submission(values={
        'diagnosis_date': '2026-04-16', 'treatment_opinion': opinion,
    }))

    assert result['end_date'] is None
    assert result['status'] != 'suggested'


def test_after_surgery_duration_requires_surgery_date_instead_of_diagnosis():
    result = document_period(submission(values={
        'diagnosis_date': '2026-04-16', 'treatment_opinion': '수술 후 8주 치료가 필요합니다.',
    }))

    assert result['end_date'] is None
    assert result['status'] == 'needs_review'


def test_after_surgery_duration_uses_verified_surgery_date():
    item = submission(values={
        'diagnosis_date': '2026-04-16', 'surgery_date': '2026-04-20',
        'admission_date': '2026-04-20',
        'treatment_opinion': '수술 후 8주 치료가 필요합니다.',
    })
    result = document_period(item)

    assert (result['start_date'], result['end_date']) == ('2026-04-20', '2026-06-14')
    assert result['status'] == 'suggested'
    assert 'admission_date' in {source['field'] for source in result['sources']}
    for endpoint in result['date_evidence'].values():
        assert endpoint['fields'] == ['surgery_date', 'treatment_opinion']
        assert endpoint['evidence'] == [
            *item['extraction']['fields']['surgery_date']['evidence'],
            *item['extraction']['fields']['treatment_opinion']['evidence'],
        ]
        assert '수술일 2026-04-20' in endpoint['basis']


def test_literal_duration_anchor_uses_only_the_opinion_proof():
    item = submission(values={
        'diagnosis_date': '2026-04-16',
        'treatment_opinion': '2026년 4월 20일부터 8주 치료가 필요합니다.',
    })
    result = document_period(item)

    assert (result['start_date'], result['end_date']) == ('2026-04-20', '2026-06-14')
    for endpoint in result['date_evidence'].values():
        assert endpoint['fields'] == ['treatment_opinion']
        assert endpoint['evidence'] == item['extraction']['fields']['treatment_opinion']['evidence']
        assert '소견에 명시된 시작일 2026-04-20' in endpoint['basis']


def test_identical_accepted_candidates_merge_only_matching_endpoint_proofs():
    item = submission(values={
        'treatment_start': '2026-04-16', 'treatment_end': '2026-06-10',
        'treatment_opinion': '치료시작일로부터 8주 치료가 필요합니다.',
    })
    result = document_period(item)

    assert result['status'] == 'suggested'
    for key, fields in [
        ('start_date', ['treatment_start', 'treatment_opinion']),
        ('end_date', ['treatment_end', 'treatment_start', 'treatment_opinion']),
    ]:
        endpoint = result['date_evidence'][key]
        assert endpoint['fields'] == fields
        assert endpoint['evidence'] == [proof for field in fields
                                        for proof in item['extraction']['fields'][field]['evidence']]
        assert '문서에 기재된 날짜' in endpoint['basis']


@pytest.mark.parametrize('anchor', ['재진 후', '수술을 받은 날부터'])
def test_unrecognized_explicit_anchor_does_not_fall_back_to_diagnosis(anchor):
    result = document_period(submission(values={
        'diagnosis_date': '2026-04-16', 'treatment_opinion': f'{anchor} 8주 치료가 필요합니다.',
    }))

    assert result['end_date'] is None
    assert result['status'] == 'needs_review'


def test_prior_cast_aftercare_does_not_replace_explicit_treatment_anchor():
    result = document_period(submission(values={
        'diagnosis_date': '2026-04-16',
        'treatment_opinion': '6주간의 고정이 필요하며, 고정 제거 후 재활 치료를 시행하고, '
                             '진단일로부터 약 8주의 안정 및 가료가 필요할 것으로 사료됩니다.',
    }))

    assert (result['start_date'], result['end_date']) == ('2026-04-16', '2026-06-10')
    assert result['status'] == 'suggested'


@pytest.mark.parametrize('duration', ['1.5주', '4~8주', '4주~8주', '8주 이상'])
def test_fractional_range_or_bounded_duration_does_not_become_exact_period(duration):
    result = document_period(submission(values={
        'diagnosis_date': '2026-04-16',
        'treatment_opinion': f'진단일로부터 {duration} 치료가 필요합니다.',
    }))

    assert result['end_date'] is None
    assert result['status'] != 'suggested'
    assert all(endpoint == {'value': None, 'basis': '', 'evidence': [], 'fields': []}
               for endpoint in result['date_evidence'].values())


@pytest.mark.parametrize('invalidity', ['quote', 'conflicting', 'unresolved', 'invalid'])
def test_invalid_or_unresolved_document_fact_cannot_supply_period(invalidity):
    item = submission(values={
        'diagnosis_date': '2026-04-16', 'treatment_opinion': '진단일로부터 8주 치료가 필요함.',
    })
    opinion = item['extraction']['fields']['treatment_opinion']
    if invalidity == 'quote':
        opinion['evidence'][0]['quote'] = '문서에 없는 인용'
    else:
        opinion['status'] = invalidity

    result = document_period(item)

    assert result['end_date'] is None
    assert result['status'] != 'suggested'
    assert all(endpoint == {'value': None, 'basis': '', 'evidence': [], 'fields': []}
               for endpoint in result['date_evidence'].values())


def test_long_illness_receipt_start_uses_korea_day_and_original_treatment_end():
    item = submission('policy.long_illness', {
        'diagnosis_date': '2026-01-31',
        'treatment_opinion': '진단일로부터 6개월 치료가 필요함.',
    })
    result = suggest_period(item)

    assert (result['start_date'], result['end_date']) == ('2026-04-17', '2026-07-30')
    start = result['date_evidence']['start_date']
    assert start['value'] == '2026-04-17'
    assert start['fields'] == ['created_at'] and start['evidence'] == []
    assert '한국시간' in start['basis'] and '2026-04-17' in start['basis']
    end = result['date_evidence']['end_date']
    assert end['fields'] == ['diagnosis_date', 'treatment_opinion']
    assert end['evidence'] == [*item['extraction']['fields']['diagnosis_date']['evidence'],
                               *item['extraction']['fields']['treatment_opinion']['evidence']]
    assert '2026-01-31 기준 6개월(달력 기준)' in end['basis']
    assert '2026-04-17' not in end['basis']


def test_long_illness_missing_receipt_date_does_not_use_today():
    result = suggest_period(submission('policy.long_illness', {
        'diagnosis_date': '2026-01-31',
        'treatment_opinion': '진단일로부터 6개월 치료가 필요함.',
    }, created_at=None))

    assert result['start_date'] is None
    assert result['status'] != 'suggested'
    assert result['date_evidence']['start_date'] == {'value': None, 'basis': '', 'evidence': [], 'fields': []}
    assert result['date_evidence']['end_date']['value'] == '2026-07-30'
    assert 'created_at' not in result['date_evidence']['end_date']['fields']


def test_exam_registration_is_document_evidence_only():
    item = submission('postponement.exam', {
        'registration_date': '2026-04-01', 'exam_date': ['2026-05-12', '2026-05-13'],
        'issued_on': '2026-04-30',
    }, received_on='2026-04-12', created_at='2026-04-20T00:00:00Z')
    result = document_period(item)

    assert (result['start_date'], result['end_date']) == ('2026-04-01', '2026-05-13')
    assert result['status'] == 'suggested'
    assert '응시원서 접수일부터 시험 완료일까지' in result['basis']
    assert result['provision'] == '제24조 및 별표 7 제5호: 각종 시험응시'
    assert not any('응시원서 접수일 확인 필요' in message for message in result['warnings'])
    for key, field in [('start_date', 'registration_date'), ('end_date', 'exam_date')]:
        endpoint = result['date_evidence'][key]
        assert endpoint['value'] == result[key]
        assert endpoint['fields'] == [field]
        assert endpoint['evidence'] == item['extraction']['fields'][field]['evidence']
    application = suggest_period(item)
    assert (application['start_date'], application['end_date']) == ('2026-04-12', '2026-05-13')
    assert application['date_evidence']['end_date'] == result['date_evidence']['end_date']


def test_legacy_exam_uses_korean_upload_day_without_changing_extraction():
    item = submission('postponement.exam', {
        'exam_date': ['2027-01-13', '2027-01-12'], 'exam_stage': '제2차',
        'issued_on': '2026-12-10',
    }, created_at='2026-12-10T16:00:00Z', context={
        'training_start': {'value': '2027-01-11', 'source': 'synthetic training'},
        'training_end': {'value': '2027-01-13', 'source': 'synthetic training'},
    })
    before = deepcopy(item)
    result = suggest_period(item)
    assert (result['start_date'], result['end_date'], result['status']) == ('2026-12-11', '2027-01-13', 'suggested')
    start = result['date_evidence']['start_date']
    assert start['value'] == '2026-12-11' and start['evidence'] == [] and start['fields'] == ['created_at']
    assert '업로드일(한국시간)' in start['basis'] and '2026-12-11' in start['basis']
    assert '신청 접수일' in result['basis']
    assert any(source['field'] == 'created_at' and source['evidence'] == [] for source in result['sources'])
    assert any('합격 발표 대기' in message for message in result['warnings'])
    assert any('최초 훈련 부과일 기준 6개월' in message for message in result['warnings'])
    assert any('통산 연기 횟수' in message for message in result['warnings'])
    assert result['date_evidence']['end_date']['fields'] == ['exam_date']
    assert '마지막 날짜' in result['date_evidence']['end_date']['basis']
    assert result['date_evidence']['end_date']['evidence'] == item['extraction']['fields']['exam_date']['evidence']
    assert item == before


@pytest.mark.parametrize('created_at', [None, 'not-a-timestamp'])
def test_exam_missing_registration_and_application_day_leave_start_empty(created_at):
    item = submission('postponement.exam', {
        'exam_date': ['2027-01-12', '2027-01-13'], 'issued_on': '2026-12-10',
    }, created_at=created_at)

    result = suggest_period(item)

    assert (result['start_date'], result['end_date'], result['status']) == (None, '2027-01-13', 'partial')
    start = result['date_evidence']['start_date']
    assert start['value'] is None and start['evidence'] == [] and start['fields'] == []
    assert any('신청 접수일' in message for message in result['warnings'])


@pytest.mark.parametrize(('kind', 'values', 'received_on', 'end'), [
    ('postponement.exam', {'exam_date': ['2027-01-12', '2027-01-13']}, '2027-01-14', '2027-01-13'),
    ('policy.basic_livelihood', {'designation_end': '2026-12-01'}, '2026-12-14', '2026-12-01'),
])
def test_end_before_receipt_is_left_blank_with_a_warning(kind, values, received_on, end):
    result = suggest_period(submission(kind, values, received_on=received_on, created_at='2027-01-15T00:00:00Z'))
    assert result['status'] == 'needs_review'
    assert result['start_date'] == received_on and result['end_date'] is None
    assert result['date_evidence']['end_date']['value'] is None
    assert any(received_on in message and end in message for message in result['warnings'])


@pytest.mark.parametrize('problem', ['conflicting', 'unresolved', 'invalid', 'forged_evidence'])
def test_exam_bad_registration_evidence_is_not_mislabeled_as_a_missing_date(problem):
    item = submission('postponement.exam', {
        'registration_date': '2026-04-01', 'exam_date': ['2026-05-12', '2026-05-13'],
    })
    registration = item['extraction']['fields']['registration_date']
    if problem == 'forged_evidence':
        registration['evidence'][0]['quote'] = '문서에 없는 접수일'
    else:
        registration['status'] = problem

    result = suggest_period(item)

    assert result['status'] == 'needs_review'
    assert result['start_date'] == '2026-04-17' and result['end_date'] is None
    assert any('상충 값' in message for message in result['warnings'])
    assert not any('응시원서 접수일 확인 필요' in message for message in result['warnings'])
    assert result['date_evidence']['end_date'] == {'value': None, 'basis': '', 'evidence': [], 'fields': []}


@pytest.mark.parametrize(('kind', 'start_field', 'end_field'), [
    ('policy.school_student', 'enrollment_start', 'enrollment_end'),
    ('statutory.military_civilian', 'employment_start', 'employment_end'),
])
def test_status_hold_keeps_document_end_and_uses_receipt_to_start(kind, start_field, end_field):
    item = submission(kind, {
        start_field: '2026-03-01', end_field: '2026-08-31',
    }, received_on='2026-04-10')
    assert document_period(item)['start_date'] == '2026-03-01'
    result = suggest_period(item)

    assert (result['start_date'], result['end_date']) == ('2026-04-10', '2026-08-31')
    assert result['status'] == 'suggested'


@pytest.mark.parametrize(('kind', 'start_field'), [
    ('policy.school_student', 'enrollment_start'),
    ('statutory.military_civilian', 'employment_start'),
])
def test_ongoing_status_does_not_invent_year_end_or_one_year_expiry(kind, start_field):
    result = suggest_period(submission(kind, {start_field: '2026-03-01'}))

    assert result['start_date'] == '2026-04-17'
    assert result['end_date'] is None
    assert result['status'] != 'suggested'
    assert result['date_evidence']['start_date']['fields'] == ['created_at']
    assert result['date_evidence']['end_date'] == {'value': None, 'basis': '', 'evidence': [], 'fields': []}


def test_own_wedding_has_fourteen_day_window():
    item = submission('postponement.family_event', {
        'event_kind': '본인 결혼', 'event_date': '2026-05-20',
    })
    result = document_period(item)

    assert (result['start_date'], result['end_date']) == ('2026-05-06', '2026-06-03')
    application = suggest_period({**item, 'received_on': '2026-04-11'})
    assert (application['start_date'], application['end_date']) == ('2026-04-11', '2026-06-03')
    for key, direction in [('start_date', '14일 전'), ('end_date', '14일 후')]:
        endpoint = result['date_evidence'][key]
        assert endpoint['fields'] == ['event_date']
        assert endpoint['evidence'] == item['extraction']['fields']['event_date']['evidence']
        assert f'2026-05-20 기준 {direction}' in endpoint['basis']


def test_generic_wedding_does_not_assume_own_wedding():
    result = document_period(submission('postponement.family_event', {
        'event_kind': '결혼', 'event_date': '2026-05-20',
    }))

    assert (result['start_date'], result['end_date']) != ('2026-05-06', '2026-06-03')
    assert result['status'] != 'suggested'


def test_spouse_birth_has_thirty_day_window():
    result = document_period(submission('postponement.family_event', {
        'event_kind': '배우자 출산', 'relationship': '배우자', 'birth_date': '2026-05-20',
    }))

    assert (result['start_date'], result['end_date']) == ('2026-04-20', '2026-06-19')


def test_birth_date_without_spouse_evidence_does_not_select_spouse_rule():
    result = document_period(submission('postponement.family_event', {'birth_date': '2026-05-20'}))

    assert result['end_date'] is None
    assert result['status'] != 'suggested'


def test_actual_spouse_birth_date_takes_priority_over_expected_date():
    result = document_period(submission('postponement.family_event', {
        'event_kind': '배우자 출산', 'relationship': '배우자',
        'birth_date': '2026-05-20', 'expected_birth_date': '2026-05-30',
    }))

    assert (result['start_date'], result['end_date']) == ('2026-04-20', '2026-06-19')
    assert result['status'] == 'suggested'
    assert all(endpoint['fields'] == ['birth_date'] for endpoint in result['date_evidence'].values())


def test_reverse_document_period_is_rejected():
    result = suggest_period(submission('postponement.exam', {
        'registration_date': '2026-05-20', 'exam_date': '2026-05-10',
    }))

    assert result['status'] == 'needs_review'
    assert result['end_date'] is None


@pytest.mark.parametrize('state', ['queued', 'analyzing', 'failed', 'cancelled'])
def test_unfinished_analysis_does_not_suggest_using_old_extraction(state):
    result = suggest_period(submission('postponement.exam', {
        'registration_date': '2026-04-01', 'exam_date': '2026-05-10',
    }, analysis_state=state))

    assert result['start_date'] is None and result['end_date'] is None
    assert result['status'] != 'suggested'
    assert all(endpoint == {'value': None, 'basis': '', 'evidence': [], 'fields': []}
               for endpoint in result['date_evidence'].values())


def test_review_context_returns_suggestion_without_saving_application_or_submission(tmp_path, monkeypatch):
    path = tmp_path / 'period-review.sqlite3'
    monkeypatch.setenv('CLASSIFIER_DB_PATH', str(path))
    engine = create_engine(f'sqlite:///{path}', connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    item = submission('postponement.exam', {
        'registration_date': '2026-04-01', 'exam_date': '2026-05-10',
    }, military_number='22-1', filename='exam.pdf', received_on='2026-04-13')
    submissions.save(item)
    saved_submission = deepcopy(submissions.get(SUBMISSION_ID))
    with Session(engine) as db:
        db.add(Person(military_number='22-1', name='기간 검토', branch='육군', rank='병장',
                      service_year=1, mobilization_status='동원미지정', position='행정병'))
        db.add(Postponement(person_id='22-1', type='delay', reason='시험', category='postponement.exam',
                            status='pending', classifier_submission_id=SUBMISSION_ID))
        db.commit()
    service = FastAPI()
    service.include_router(api.router)

    def session():
        with Session(engine) as db:
            yield db

    service.dependency_overrides[get_db] = session
    with TestClient(service) as client:
        first = client.get(f'/postponements/submissions/{SUBMISSION_ID}/review-context')
        assert first.status_code == 200, first.text
        result = first.json()['period_suggestion']
        assert (result['start_date'], result['end_date']) == ('2026-04-13', '2026-05-10')
        assert result['date_evidence']['start_date']['fields'] == ['received_on']
        assert result['date_evidence']['end_date']['fields'] == ['exam_date']
        second = client.get(f'/postponements/submissions/{SUBMISSION_ID}/review-context')
        assert second.json()['period_suggestion'] == result
    with Session(engine) as db:
        application = db.scalars(select(Postponement)).one()
        assert application.status == 'pending'
        assert application.start_date is None and application.end_date is None
        assert application.approved_at is None
    assert submissions.get(SUBMISSION_ID) == saved_submission
    engine.dispose()
