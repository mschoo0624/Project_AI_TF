"""Synthetic deterministic fixtures; no LLM calls or real applicant records."""
from datetime import date
from types import SimpleNamespace
import pytest

from fastapi.testclient import TestClient

from backend.tests.classifier.helpers import context, document, illness
from backend.classifier_agent.API import app
from backend.classifier_agent.verification import Evaluation, rules_catalog, verify_application






@pytest.mark.parametrize('number,expected', [
    ('010203-3******', '2001-02-03'), ('010203-*******', '??01-02-03'),
    ('010203', '??01-02-03'), ('000229-*******', '??00-02-29'),
    ('1998. 8. 24.', '1998-08-24'), ('1998-08-24', '1998-08-24'),
    ('1998년 8월 24일', '1998-08-24'),
])
def test_resident_number_links_birth_without_inventing_century(number, expected):
    doc = document('postponement.exam', {'patient_resident_number': number})
    evaluation = Evaluation([doc], context(applicant_birth_date='2001-02-03'))
    value, state, proof = evaluation.read('subject_birth_date')
    assert (value, state) == (expected, 'pass')
    assert proof and doc['fields']['patient_resident_number']['value'] == number
    if number.startswith('010203'):
        check = evaluation.evaluate(dict(id='birth', label='생년월일', op='equal_fields', fields=['subject_birth_date', 'context.applicant_birth_date']))
        assert check['status'] == 'pass'


def test_birth_link_keeps_both_proofs_and_warns_on_disagreement():
    doc = document('postponement.exam', {'subject_birth_date': '2001-02-03', 'patient_resident_number': '010203-*******'})
    value, state, proof = Evaluation([doc], {}).read('subject_birth_date')
    assert (value, state, len(proof)) == ('2001-02-03', 'pass', 2)
    conflict = document('postponement.exam', {'subject_birth_date': '2001-02-04', 'patient_resident_number': '010203-*******'})
    check = next(c for c in verify_application([conflict], context())['checks'] if c['id'] == 'birth_information_link')
    assert check['status'] == 'review' and len(check['evidence']) == 2
    assert '불일치' in check['message']


@pytest.mark.parametrize('number', ['011332', '010230-*******', '010203-abc', '1998. 2. 30.', '98. 8. 24.', '1998년 8월'])
def test_invalid_resident_birth_needs_review(number):
    assert Evaluation([document('postponement.exam', {'patient_resident_number': number})], {}).read('subject_birth_date')[1] == 'review'


@pytest.mark.parametrize('birthday,expected', [('1998-08-24', 'pass'), ('1998-08-25', 'review')])
def test_date_shaped_resident_cell_compares_to_actual_birthday(birthday, expected):
    doc = document('postponement.exam', {'subject_birth_date': birthday, 'patient_resident_number': '1998. 8. 24.'})
    check = next(c for c in verify_application([doc], context())['checks'] if c['id'] == 'birth_information_link')
    assert check['status'] == expected
    assert len(check['evidence']) == 2
    assert doc['fields']['patient_resident_number']['value'] == '1998. 8. 24.'




def test_inpatient_alternative_and_boundary():
    result = verify_application([illness()], context())
    assert result['result'] == 'sufficient'
    assert result['automatic_approval'] is False
    assert result['missing_information'] == []
    assert result['related_provisions'][0]['table'] == 7
    assert result['related_provisions'][0]['page'] == 1
    assert '입원' in result['related_provisions'][0]['page_text']
    # One failed alternative is not sufficient to reject all other alternatives.
    assert verify_application([illness(discharge_date='2026-05-09')], context())['result'] == 'insufficient'


def test_missing_not_false_and_partial_date():
    doc = illness(); del doc['fields']['discharge_date']
    result = verify_application([doc], context())
    assert result['result'] == 'insufficient'
    assert 'discharge_date' in result['missing_information']
    assert verify_application([illness(admission_date='2026-05')], context())['result'] == 'review_required'


def test_tampered_evidence_cannot_pass():
    doc = illness(); doc['fields']['admission_date']['evidence'][0]['quote'] = '없는 근거'
    assert verify_application([doc], context())['result'] == 'review_required'


def split_evidence_document(field='diagnosis_date', value='2026-04-16', label='진단 연월일', text='2026 년 4월 16일'):
    doc = document('postponement.illness', {field: value})
    doc['pdf']['pages'][0].update(text=f'{label}\n{text}', sources=[
        {'id': 'p1s1', 'text': label}, {'id': 'p1s2', 'text': text},
    ])
    doc['fields'][field]['evidence'] = [
        {'document_id': doc['document_id'], 'page': 1, 'source_id': source['id'], 'quote': source['text']}
        for source in doc['pdf']['pages'][0]['sources']
    ]
    return doc


@pytest.mark.parametrize(('field', 'value', 'label', 'text'), [
    ('diagnosis_date', '2026-04-16', '진단 연월일', '2026 년 4월 16일'),
    ('subject_name', '테스트', '환자의 성명', '테스트'),
])
def test_field_value_uses_label_and_value_evidence_collectively(field, value, label, text):
    doc = split_evidence_document(field, value, label, text)

    actual, state, proof = Evaluation([doc], {}).read_raw(field)

    assert (actual, state) == (value, 'pass')
    assert proof == doc['fields'][field]['evidence']


def test_evidence_on_multiple_pages_keeps_each_quotes_original_page():
    doc = split_evidence_document()
    page = doc['pdf']['pages'][0]
    label_source, value_source = page['sources']
    page.update(text=label_source['text'], sources=[label_source])
    doc['pdf']['pages'].append({'number': 2, 'text': value_source['text'], 'sources': [value_source]})
    doc['fields']['diagnosis_date']['evidence'][1]['page'] = 2

    value, state, proof = Evaluation([doc], {}).read_raw('diagnosis_date')

    assert (value, state) == ('2026-04-16', 'pass')
    assert [entry['page'] for entry in proof] == [1, 2]


def test_evidence_supports_line_ids_for_legacy_pages_without_sources():
    doc = split_evidence_document()
    doc['pdf']['pages'][0].pop('sources')
    for number, proof in enumerate(doc['fields']['diagnosis_date']['evidence'], 1):
        proof['source_id'] = f'p1l{number}'

    assert Evaluation([doc], {}).read_raw('diagnosis_date')[:2] == ('2026-04-16', 'pass')


@pytest.mark.parametrize('tamper', ['quote', 'document_id', 'page', 'source_id', 'source_quote', 'unsupported_value'])
def test_valid_value_quote_does_not_hide_forged_or_unsupported_evidence(tamper):
    doc = split_evidence_document()
    label = doc['fields']['diagnosis_date']['evidence'][0]
    if tamper == 'quote':
        label['quote'] = '원문에 없는 라벨'
    elif tamper == 'document_id':
        label['document_id'] = 'different-document'
    elif tamper == 'page':
        doc['pdf']['pages'].append({'number': 2, 'text': '다른 페이지'})
        label['page'] = 2
        label.pop('source_id')
    elif tamper == 'source_id':
        label['source_id'] = 'missing-source'
    elif tamper == 'source_quote':
        label['source_id'] = 'p1s2'
    else:
        doc['fields']['diagnosis_date']['value'] = '2026-04-17'

    value, state, _ = Evaluation([doc], {}).read_raw('diagnosis_date')

    assert value is None and state == 'review'


@pytest.mark.parametrize('text', ['년 월 일', '____년 __월 __일'])
def test_legacy_unresolved_blank_date_form_is_missing_with_verified_evidence(text):
    doc = split_evidence_document('onset_date', None, '발병 연월일', text)
    doc['fields']['onset_date']['status'] = 'unresolved'

    value, state, proof = Evaluation([doc], {}).read_raw('onset_date')

    assert value is None and state == 'missing'
    assert proof == doc['fields']['onset_date']['evidence']
    assert doc['fields']['onset_date']['status'] == 'unresolved'


@pytest.mark.parametrize('text', ['2026년 월 일', '2026년 4월', '미상', '진단일로부터 8주'])
def test_partial_or_relative_date_evidence_stays_unresolved(text):
    doc = split_evidence_document('onset_date', None, '발병 연월일', text)
    doc['fields']['onset_date']['status'] = 'unresolved'

    assert Evaluation([doc], {}).read_raw('onset_date')[:2] == (None, 'review')


@pytest.mark.parametrize('problem', ['fabricated_quote', 'wrong_document', 'invalid', 'conflicting'])
def test_untrusted_or_invalid_blank_date_form_is_not_treated_as_missing(problem):
    doc = split_evidence_document('onset_date', None, '발병 연월일', '년 월 일')
    field = doc['fields']['onset_date']
    field['status'] = 'unresolved'
    if problem == 'fabricated_quote':
        doc['pdf']['pages'][0]['sources'][1]['text'] = '다른 원문'
    elif problem == 'wrong_document':
        field['evidence'][1]['document_id'] = 'different-document'
    else:
        field['status'] = problem

    assert Evaluation([doc], {}).read_raw('onset_date')[:2] == (None, 'review')


def test_name_mismatch_and_wrong_number_not_masked_by_birthday():
    assert verify_application([illness(subject_name='김철수')], context())['result'] == 'not_met'
    doc = illness(subject_service_number='wrong', subject_birth_date='1990-01-01')
    assert verify_application([doc], context(applicant_birth_date='1990-01-01'))['result'] == 'not_met'


def test_death_has_no_caregiver_requirement():
    doc = document('postponement.family', {'subject_name': '홍길동', 'subject_service_number': '22-1',
        'relationship': '친조부', 'relationship_path': '가족관계 증명', 'death_date': '2026-05-04'})
    assert verify_application([doc], context(death_document_confirmed=True))['result'] == 'sufficient'
    # May 11 falls outside May 4..10 (7 inclusive days).
    result = verify_application([doc], context(death_document_confirmed=True, training_start='2026-05-11', training_end='2026-05-11'))
    assert result['result'] != 'sufficient'


def test_counts_missing_and_limit():
    doc = document('postponement.exam', {'subject_name': '홍길동', 'subject_service_number': '22-1',
        'exam_name': '기사시험', 'registration_date': '2026-05-01', 'exam_date': '2026-05-10'})
    assert verify_application([doc], context(exam_document_confirmed=True, exam_lifetime_count=5))['result'] == 'sufficient'
    assert verify_application([doc], context(exam_document_confirmed=True, exam_lifetime_count=6))['result'] == 'not_met'
    assert verify_application([doc], context(exam_document_confirmed=True))['result'] == 'insufficient'


def test_date_list_evidence_covers_each_day_across_pages_and_rejects_any_forged_quote():
    from copy import deepcopy
    doc = document('postponement.exam', {'exam_date': ['2026-05-12', '2026-05-13']})
    doc['pdf']['pages'] = [
        {'number': 1, 'text': '시험일 2026-05-12'},
        {'number': 2, 'text': '시험일 2026-05-13'},
    ]
    doc['fields']['exam_date']['evidence'] = [
        {'document_id': doc['document_id'], 'page': page['number'], 'quote': page['text']}
        for page in doc['pdf']['pages']]
    assert Evaluation([doc], {}).read('exam_date')[:2] == (['2026-05-12', '2026-05-13'], 'pass')
    bad = deepcopy(doc)
    bad['fields']['exam_date']['evidence'][1]['quote'] = '시험일 2026-05-14'
    assert Evaluation([bad], {}).read('exam_date')[1] == 'review'
    bad = deepcopy(doc)
    bad['fields']['exam_date']['value'].append('2026-05-14')
    assert Evaluation([bad], {}).read('exam_date')[1] == 'review'


def test_date_lists_from_multiple_documents_are_additive_and_keep_scalar_compatibility():
    first = document('postponement.exam', {'exam_date': '2026-05-12'}, id='first')
    second = document('postponement.exam', {'exam_date': ['2026-05-13']}, id='second')
    assert Evaluation([first, second], {}).read('exam_date')[:2] == (['2026-05-12', '2026-05-13'], 'pass')


def test_date_occurrence_does_not_fill_gaps_or_replace_exam_eligibility():
    doc = document('postponement.exam', {'exam_date': ['2026-05-10', '2026-05-13'], 'exam_stage': '제2차'})
    rule = rules_catalog()['types']['postponement.exam']['comparison_checks'][0]
    ctx = context(training_start='2026-05-11', training_end='2026-05-12')
    assert Evaluation([doc], ctx).evaluate(rule)['status'] == 'fail'
    ctx = context(training_start='2026-05-11', training_end='2026-05-13')
    check = Evaluation([doc], ctx).evaluate(rule)
    assert check['status'] == 'pass'
    assert check['values']['overlapping_dates'] == ['2026-05-13']
    result = verify_application([doc], ctx)
    assert result['result'] != 'sufficient'
    assert result['automatic_approval'] is False
    assert all(check['id'] != rule['id'] for check in result['checks'])


def test_months_are_not_days():
    rule = rules_catalog()['types']['policy.long_illness']['checks'][1]
    for text, expected in [('179일 치료가 필요함', 'fail'), ('180일 치료가 필요함', 'pass'), ('6개월 치료가 필요함', 'review')]:
        doc = document('policy.long_illness', {'treatment_opinion': text})
        assert Evaluation([doc], {}).evaluate(rule)['status'] == expected


def test_conflicting_documents_and_unreadable_pages():
    assert verify_application([illness(), document('postponement.illness', {'subject_name': '다른 사람'}, 'second')], context())['result'] == 'review_required'
    doc = illness(); doc['pdf']['status'] = 'partial'
    assert verify_application([doc], context())['result'] == 'review_required'


def test_document_consistency_flag_requires_review_even_when_rules_pass():
    doc = illness()
    doc['consistency_issues'] = [{'id': 'diagnosis_narrative_difference',
        'label': '병명과 치료 소견의 표현 차이', 'message': '담당자가 확인해야 합니다.',
        'evidence': doc['fields']['inpatient_status']['evidence']}]
    result = verify_application([doc], context())
    assert result['result'] == 'review_required'
    check = next(c for c in result['checks'] if c['id'] == 'diagnosis_narrative_difference')
    assert check['status'] == 'review'
    assert check['evidence']


def test_scanned_document_for_illness_is_insufficient_evidence():
    doc = document('postponement.illness', {})
    doc['pdf']['status'] = 'no_text'
    result = verify_application([doc], context())
    assert result['result'] == 'insufficient'
    assert result['result_label'] == '근거 부족'
    assert next(c for c in result['checks'] if c['id'] == 'document_completeness')['status'] == 'missing'


def test_all_types_have_references_and_no_default_pass():
    rules = rules_catalog()
    assert rules['types']
    for kind, rule in rules['types'].items():
        assert rule['citation']['page_text']
        assert verify_application([document(kind, {})], {})['result'] != 'sufficient'


def test_api_references_and_bad_inputs():
    client = TestClient(app)
    assert client.get('/verification-rules').status_code == 200
    response = client.post('/verify', json={'documents': [illness()], 'context': context()})
    assert response.status_code == 200 and response.json()['result'] == 'sufficient'
    assert client.get('/verification-sources/7').headers['content-type'] == 'application/pdf'
    assert client.get('/verification-sources/8').status_code == 404
    assert client.post('/verify', json={'documents': []}).status_code == 422
    assert client.post('/verify', json={'documents': [illness(), illness()]}).status_code == 422
    assert client.post('/verify', json={'documents': [illness()], 'context': {'x': {'value': True, 'source': ''}}}).status_code == 422


def test_source_change_blocks_conclusion(monkeypatch):
    from backend.classifier_agent import verification
    actual = verification.rules_catalog()
    actual['types']['postponement.illness']['citation']['sha256'] = 'changed'
    monkeypatch.setattr(verification, 'rules_catalog', lambda: actual)
    assert verification.verify_application([illness()], context())['result'] == 'review_required'


def test_age_uses_calendar_year_and_context_boolean_is_strict():
    rule = {'id': 'age', 'label': '41세', 'op': 'year_age',
            'fields': ['context.applicant_birth_date', 'context.assessment_date'], 'years': 41}
    assert Evaluation([], context(applicant_birth_date='1985-12-31', assessment_date='2026-01-01')).evaluate(rule)['status'] == 'pass'
    assert Evaluation([], context(applicant_birth_date='1986-01-01', assessment_date='2026-12-31')).evaluate(rule)['status'] == 'fail'
    rule = {'id': 'checked', 'label': '확인', 'op': 'equals', 'fields': ['context.checked'], 'value': True}
    assert Evaluation([], context(checked='true')).evaluate(rule)['status'] == 'review'
    rule = {'id': 'wedding', 'label': '결혼', 'op': 'point_window',
            'fields': ['event_date', 'context.training_start'], 'days': 14}
    for day, state in [('2026-05-24', 'pass'), ('2026-05-25', 'fail'), ('2026-04-26', 'pass'), ('2026-04-25', 'fail')]:
        assert Evaluation([document('postponement.family_event', {'event_date': day})], context()).evaluate(rule)['status'] == state


def test_duration_rules_work_for_nonmedical_training_schedule():
    settings = dict(duration_pattern=r'교육기간 (?P<count>\d+) (?P<unit>weeks|days)',
                    unit_days={'weeks': 7, 'days': 1}, split_pattern=r'\n')
    doc = document('policy.vocational_student', {'course_duration': '교육기간 2 weeks', 'event_start': '2026-05-01'})
    limit = dict(id='length', label='교육 기간', op='days_at_least', fields=['course_duration'], days=14, **settings)
    assert Evaluation([doc], {}).evaluate(limit)['status'] == 'pass'
    period = dict(id='period', label='교육 일정', op='overlap',
                  fields=['event_start', 'course_duration', 'context.training_start', 'context.training_end'], **settings)
    for day, state in [('2026-05-14', 'pass'), ('2026-05-15', 'fail')]:
        result = Evaluation([doc], context(training_start=day, training_end=day)).evaluate(period)
        assert result['status'] == state
        assert result['values']['calculated_end'] == '2026-05-14'
    for text in ['교육기간 2 months', '교육기간 2 weeks\n교육기간 4 weeks']:
        unknown = document('policy.vocational_student', {'course_duration': text})
        assert Evaluation([unknown], {}).evaluate(limit)['status'] == 'review'


def test_enum_clauses_are_generic_and_conflicts_do_not_pass():
    rule = dict(id='status', label='학적', op='enum', fields=['academic_status'],
                accepted=['재학'], rejected=['휴학'], split_pattern=r'\n')
    for text, status in [('확인서\n재학', 'pass'), ('재학\n휴학', 'review'), ('재학 예정', 'review'), ('휴학', 'fail')]:
        doc = document('policy.school_student', {'academic_status': text})
        assert Evaluation([doc], {}).evaluate(rule)['status'] == status


def test_rule_catalog_uses_only_shared_operations():
    allowed = {'all', 'any', 'manual', 'present', 'equal_fields', 'equals', 'enum',
               'less_than', 'days_at_least', 'overlap', 'window', 'not_after', 'point_window', 'year_age'}
    def inspect(nodes):
        for node in nodes:
            assert node['op'] in allowed
            inspect(node.get('children', []))
    rules = rules_catalog()
    inspect(rules['common'])
    for entry in rules['types'].values():
        inspect(entry.get('common', []) + entry['checks'])


def test_business_api_reads_db_identity_without_guessing_history(monkeypatch):
    from user.app.api import postponements as api
    person = SimpleNamespace(name='DB 이름', military_number='db-id')
    education = SimpleNamespace(id=1, person_id='db-id', scheduled_date=date(2026, 5, 10))
    class DB:
        def get(self, model, key):
            return person if model is api.Person else education
    recorded = {}
    def verify(documents, facts):
        recorded.update(facts)
        return {'result': 'insufficient'}
    monkeypatch.setattr(api, 'verify_documents', verify)
    payload = api.VerificationInput(person_id='db-id', education_id=1, documents=[illness()],
                                    context={'applicant_name': {'value': 'tampered', 'source': 'caller'}})
    assert api.verify_postponement(payload, DB())['result'] == 'insufficient'
    assert recorded['applicant_name']['value'] == 'DB 이름'
    assert recorded['training_start']['value'] == '2026-05-10'
    assert 'training_end' not in recorded and 'exam_lifetime_count' not in recorded
    education.person_id = 'other'
    with pytest.raises(api.HTTPException) as exc:
        api.verify_postponement(payload, DB())
    assert exc.value.status_code == 404


@pytest.mark.parametrize('upstream_status,expected_status,expected_detail', [
    (409, 409, '새 검증 요청이나 문서 변경으로 검증이 취소되었습니다. 최신 상태를 확인하세요.'),
    (422, 422, '검증 입력 형식이나 외부 확인값을 확인하세요.'),
    (503, 502, '검증 서비스를 사용할 수 없습니다.'),
    ('connection_error', 502, '검증 서비스를 사용할 수 없습니다.'),
    ('invalid_json', 502, '검증 서비스를 사용할 수 없습니다.'),
])
def test_business_verification_preserves_conflicts_and_sanitizes_service_errors(
    monkeypatch, upstream_status, expected_status, expected_detail,
):
    import httpx
    from fastapi import FastAPI
    from user.app.api import postponements as api

    submission_id = 'qwen_' + 'a' * 32
    person = SimpleNamespace(name='테스트 대상자', military_number='db-id')

    def get_person(model, key):
        assert model is api.Person and key == person.military_number
        return person

    def classifier_response(url, **kwargs):
        assert url.endswith(f'/submissions/{submission_id}/verify')
        request = httpx.Request('POST', url)
        if upstream_status == 'connection_error':
            raise httpx.ConnectError('sensitive upstream detail', request=request)
        if upstream_status == 'invalid_json':
            return httpx.Response(200, text='sensitive upstream detail', request=request)
        return httpx.Response(
            upstream_status, json={'detail': 'sensitive upstream detail'}, request=request,
        )

    monkeypatch.setattr(httpx, 'post', classifier_response)
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_db] = lambda: SimpleNamespace(get=get_person)
    with TestClient(app) as client:
        response = client.post('/postponements/verify', json={
            'person_id': person.military_number,
            'submission_id': submission_id,
            'documents': [illness()],
        })

    assert response.status_code == expected_status
    assert response.json() == {'detail': expected_detail}
