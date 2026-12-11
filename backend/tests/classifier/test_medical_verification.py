"""Synthetic rule tests; no model requests or applicant DB writes."""
import pytest
from backend.classifier_agent.extraction import selected_fields
from backend.classifier_agent.verification import Evaluation, rules_catalog, verify_application, _duration_days
from backend.tests.classifier.helpers import document, context


@pytest.mark.parametrize('text,expected', [
    ('진단일로부터 8주의 안정 및 가료가 필요함.', 56),
    ('6주간 고정이 필요합니다. 진단일로부터 8주의 안정 및 가료가 필요합니다.', 56),
    ('진단일로부터 약 8주의 안정 및 가료가 필요함.', None),
    ('진단일로부터 8주 치료가 필요하지 않음.', None),
    ('진단일로부터 8주 치료가 필요하다고 볼 수 없음.', None),
    ('진단일로부터 6개월 치료가 필요함.', None),
    ('진단일로부터 4주 치료가 필요함. 진단일로부터 8주 치료가 필요함.', None),
])
def test_explicit_duration_only(text, expected):
    rule = rules_catalog()['types']['postponement.illness']['checks'][0]['children'][1]['children'][1]
    assert _duration_days(text, rule) == expected


def test_period_inclusive_boundary_and_no_issue_date_substitution():
    rule = rules_catalog()['types']['postponement.illness']['checks'][0]['children'][1]['children'][1]
    doc = document('postponement.illness', {'diagnosis_date': '2026-04-16', 'treatment_opinion': '진단일로부터 8주 치료가 필요함.'})
    for day, expected in [('2026-06-10', 'pass'), ('2026-06-11', 'fail')]:
        result = Evaluation([doc], context(training_start=day, training_end=day)).evaluate(rule)
        assert result['status'] == expected
        assert result['values']['calculated_days'] == 56
    del doc['fields']['diagnosis_date']
    assert Evaluation([doc], context()).evaluate(rule)['status'] == 'missing'


@pytest.mark.parametrize('text,expected', [
    ('거동 불가. 진단일로부터 8주 치료가 필요함.', 'pass'),
    ('거동 불가가 아님.', 'review'),
    ('체중 부하 제한 및 8주 안정이 필요함.', 'review'),
    ('거동 불가일 경우 추가 치료.', 'review'),
])
def test_indirect_negated_conditional_opinions(text, expected):
    rule = rules_catalog()['types']['postponement.illness']['checks'][0]['children'][1]['children'][0]
    doc = document('postponement.illness', {'treatment_opinion': text})
    assert Evaluation([doc], {}).evaluate(rule)['status'] == expected


def test_medical_service_change_needs_official_history():
    doc = document('policy.medical_service_change', {'subject_name': '홍길동', 'diagnosis': '질환', 'treatment_opinion': '치료 중'})
    assert verify_application([doc], context())['result'] == 'insufficient'
    assert verify_application([doc], context(medical_service_history_confirmed=True))['result'] == 'sufficient'
    assert verify_application([doc], context(medical_service_history_confirmed=False))['result'] == 'not_met'


def test_medical_fields_do_not_request_inferred_states():
    for kind in ('postponement.illness', 'policy.long_illness', 'policy.medical_service_change'):
        fields = selected_fields(kind)[1]
        assert {'subject_name', 'patient_resident_number', 'diagnosis', 'secondary_diagnosis', 'treatment_opinion'} <= fields.keys()
        assert not ({'reference_date', 'treatment_duration', 'inpatient_status', 'subject_service_number', 'mobility_restriction'} & fields.keys())
        if kind != 'policy.medical_service_change':
            assert {'treatment_start', 'treatment_end', 'issued_on'} <= fields.keys()
            assert fields['issued_on']['extraction'] == 'layout'


def test_supporting_fields_are_presented_for_document_confirmation():
    rule = rules_catalog()['types']['postponement.illness']['common'][1]
    doc = document('postponement.illness', {'diagnosis': '염좌', 'secondary_diagnosis': '골절', 'treatment_opinion': '골절 치료'})
    result = Evaluation([doc], context()).evaluate(rule)
    assert result['status'] == 'pass'
    assert result['values']['secondary_diagnosis'] == '골절'
    assert result['evidence']
    doc['fields']['secondary_diagnosis']['status'] = 'invalid'
    assert Evaluation([doc], context()).evaluate(rule)['status'] == 'review'
