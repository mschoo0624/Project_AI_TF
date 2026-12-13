"""Synthetic complaint text; no model, database or account mutation."""
from datetime import date

import pytest

from user.app.copilot.prosecution import _training_line, build_fields


def record(identifier=3, kind='기본훈련', days=None, hours=8, **extra):
    return {
        'id': identifier, 'training_type': kind, 'training_round': identifier,
        'service_year': 5, 'dates': ['2026-09-15'] if days is None else days, 'scheduled_hours': hours,
        'attendance_status': '무단불참', 'confirmed_by': '가상 확인자',
        'location': '○○예비군훈련장', 'delivered_at': '2026-08-28T05:30:00+00:00',
        'recipient': '가상대상자(본인)', 'postponement_approved': False, **extra,
    }


def source(records):
    return {
        'person': {'name': '가상대상자', 'military_number': 'test-001', 'rank': '병장',
                   'address': '', 'reserve_unit': '○○동대'},
        'document_defaults': {'number': '2026-01호', 'police': '가상경찰서', 'commander': '가상부대장',
                              'complainant_address': '가상 주소', 'office_phone': '', 'mobile_phone': ''},
        'repeat': 'first', 'records': records,
    }


def test_basic_complaint_uses_requested_exact_phrasing_and_registered_defaults():
    fields = build_fields(source([record()]), date(2026, 12, 8))
    assert fields['offense'] == '예비군법 위반'
    assert fields['law'] == '예비군법 제6조 제1항, 제15조 제9항 제1호'
    assert fields['period'] == '2026. 9. 15. (8시간)'
    assert fields['location'] == '○○예비군훈련장'
    assert fields['delivered_at'] == '2026. 8. 28. 14:30'
    assert fields['recipient'] == '가상대상자(본인)'
    assert fields['summary'] == '피고발인은 ○○동대 소속 예비군대원으로, 2026. 9. 15. 실시하는 기본훈련 3차(8시간)의 소집통지서를 수령하였으나 해당 훈련에 불참하였음.'
    assert 'notice_received' not in fields
    assert fields['repeat_source'] == 'suggested'
    assert fields['reason'] == ' '.join([
        '피고발인은 소집통지서를 수령하고도 기본훈련 3차(2026. 9. 15.)에 불참하였음.',
        '보류·연기 승인 내역은 없음.',
        '위 적용법조 및 예비군 교육훈련 훈령 제18조 제4항 제2호에 따라 고발함.',
    ])
    assert fields['number'] == '2026-01호' and fields['commander'] == '가상부대장'
    assert fields['police'] == '가상경찰서' and fields['repeat'] == 'first'


@pytest.mark.parametrize('kind,hours,end_day,law,offense,clause', [
    ('동원훈련Ⅰ형', 28, 16, '병역법 제50조 제3항, 제90조 제1항 제1호', '병역법 위반', '제1호'),
    ('동원훈련Ⅱ형', 32, 17, '예비군법 제6조 제1항, 제15조 제9항 제1호', '예비군법 위반', '제2호'),
])
def test_mobilization_periods_and_type_one_jurisdiction(kind, hours, end_day, law, offense, clause):
    item = record(1, kind, [f'2026-09-{day}' for day in range(14, end_day + 1)], hours)
    fields = build_fields(source([item]))
    assert fields['period'] == f'2026. 9. 14. ~ 9. {end_day}. ({hours}시간)'
    assert fields['law'] == law and fields['offense'] == offense
    assert f'제18조 제4항 {clause}' in fields['reason']
    assert _training_line(item) == f'2026. 9. 14. ~ 9. {end_day}. ({hours}시간) / {kind} 1차 / 5년차'


def test_compact_reason_keeps_every_attempt_and_only_latest_period_is_summarized():
    rows = [record(1, days=['2026-04-20'], delivered_at='2026-02-20T01:00:00+00:00'),
            record(2, days=['2026-07-20'], delivered_at='2026-05-20T02:00:00+00:00'),
            record(3, days=['2026-10-19'], delivered_at='2026-08-20T03:00:00+00:00', absence_reason='개인 일정')]
    fields = build_fields(source(list(reversed(rows))))
    assert fields['period'] == '2026. 10. 19. (8시간)'
    assert fields['delivered_at'] == '2026. 8. 20. 12:00'
    assert fields['reason'] == (
        '피고발인은 소집통지서를 수령하고도 기본훈련 1차(2026. 4. 20.), 2차(2026. 7. 20.), 3차(2026. 10. 19.)에 불참하였음. '
        '보류·연기 승인 내역은 없으며, 불참 사유는 개인 일정임. '
        '위 적용법조 및 예비군 교육훈련 훈령 제18조 제4항 제2호에 따라 고발함.'
    )
    for redundant in ('○○동대', '○○예비군훈련장', '8시간', '가상대상자(본인)', '14:30', fields['law']):
        assert redundant not in fields['reason']
    assert '3차' in fields['summary'] and '1차' not in fields['summary']


def test_unknown_or_missing_facts_are_not_invented():
    item = record(kind='알 수 없는 훈련', delivered_at=None, recipient='', location='',
                  postponement_approved=None, scheduled_hours=None)
    fields = build_fields(source([item]))
    assert fields['law'] == fields['offense'] == fields['delivered_at'] == fields['recipient'] == ''
    assert fields['period'] == '2026. 9. 15.'
    assert '제18조' not in fields['reason']
    assert '수령하였음' not in fields['reason'] and '수령하였으나' not in fields['summary']
    assert '보류·연기' not in fields['reason'] and '불참 사유' not in fields['reason']
    assert '소집통지서' not in fields['reason']
    assert fields['reason'] == '피고발인은 알 수 없는 훈련 3차(2026. 9. 15.)에 불참하였음. 이에 고발함.'


def test_partial_delivery_facts_are_not_combined_or_asserted():
    rows = [record(1, days=['2026-03-15'], recipient=''),
            record(2, days=['2026-06-15'], delivered_at=None),
            record(3, days=['2026-09-15'], recipient='확인 대상자')]
    fields = build_fields(source(rows))
    assert '소집통지서' not in fields['reason']
    assert fields['reason'].startswith('피고발인은 기본훈련 1차(2026. 3. 15.), 2차(2026. 6. 15.), 3차(2026. 9. 15.)에 불참하였음.')
    assert '수령하였으나' in fields['summary']
    assert 'notice_received' not in fields


@pytest.mark.parametrize('delivery', [
    {'delivered_at': None}, {'delivered_at': 'invalid'}, {'recipient': ''}, {'recipient': '   '},
])
def test_receipt_text_requires_both_delivery_date_and_recipient(delivery):
    fields = build_fields(source([record(**delivery)]))
    assert '수령하였' not in fields['summary'] and '수령하였' not in fields['reason']
    assert '소집통지서' not in fields['reason']


def test_missing_unit_and_personal_fields_remain_blank_without_incomplete_labels():
    data = source([record(location='', delivered_at=None, recipient='', postponement_approved=None)])
    data['person']['reserve_unit'] = ''
    fields = build_fields(data)
    for key in ('reserve_unit', 'address', 'birth_digits', 'phone', 'home_phone', 'work_phone', 'evidence', 'repeat_note'):
        assert fields[key] == ''
    assert fields['reason'].startswith('피고발인은 기본훈련 3차(2026. 9. 15.)에 불참하였음.')
    for marker in ('소속', '수령 여부:', '승인 여부:', '불참 사유:', '미입력', '확인 필요'):
        assert marker not in fields['reason']
    assert '\n' not in fields['reason']


def test_mixed_approvals_are_qualified_and_empty_history_has_no_reason():
    rows = [record(1, postponement_approved=False), record(2, postponement_approved=True, absence_reason='등록 사유')]
    fields = build_fields(source(rows))
    assert '일부 훈련에 보류·연기 승인 내역이 있으며, 불참 사유는 등록 사유임.' in fields['reason']
    assert '승인 내역은 없음' not in fields['reason']
    assert build_fields(source([]))['reason'] == ''


def test_reason_groups_training_types_and_does_not_invent_missing_dates():
    rows = [record(3, '동원훈련2형', ['2026-10-12', '2026-10-15'], 32),
            record(1, '동원훈련Ⅱ형', ['2026-04-13', '2026-04-16'], 32),
            record(2, '기본훈련', [], 8)]
    fields = build_fields(source(rows))
    assert fields['reason'].startswith(
        '피고발인은 소집통지서를 수령하고도 기본훈련 2차; '
        '동원훈련Ⅱ형 1차(2026. 4. 13. ~ 4. 16.), 3차(2026. 10. 12. ~ 10. 15.)에 불참하였음.'
    )
    assert '2차()' not in fields['reason']


def test_reason_preserves_long_registered_absence_reason_without_shortening():
    explanation = '등록한 불참 사유와 확인 내용 ' * 100
    rows = [record(1, postponement_approved=None, absence_reason=explanation),
            record(2, postponement_approved=None, absence_reason=explanation)]
    fields = build_fields(source(rows))
    assert fields['reason'].count(explanation.strip()) == 1
    assert f'불참 사유는 {explanation.strip()}임.' in fields['reason']
    assert '보류·연기 승인' not in fields['reason']
