"""Digital-log projections use only synthetic in-memory business records."""
from copy import deepcopy
from datetime import date

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from user.app import models
from user.app.worklog.digital import (
    DigitalContent, MAX_CONTENT_LENGTH, SECTION_TITLES, build_digital, collect_population,
    merge_digital, validate_content,
)


@pytest.fixture
def population_db():
    engine = create_engine('sqlite:///:memory:')
    models.Person.metadata.create_all(engine)
    with Session(engine) as db:
        people = [models.Person(military_number=f'synthetic-{number}', name=f'가상인원{number}',
                                branch='육군', rank='병장', service_year=3, position='소총수') for number in range(9)]
        people[4].branch, people[4].rank, people[4].status = '공군', '하사', 'inactive'
        people[5].branch, people[5].status = '해군', 'overseas'
        people[7].mobilization_status = '학생예비군'
        people[8].rank, people[8].position, people[8].service_year = None, None, None
        db.add_all(people)
        db.flush()
        db.add_all([
            models.Postponement(person_id='synthetic-1', type='hold', reason='공무', status='approved',
                                start_date=date(2026, 12, 1), end_date=date(2026, 12, 31)),
            models.Postponement(person_id='synthetic-1', type='hold', reason='공무 중복', status='approved',
                                start_date=date(2026, 12, 1), end_date=date(2026, 12, 31)),
            models.Postponement(person_id='synthetic-2', type='hold', reason='지난 보류', status='approved',
                                start_date=date(2026, 11, 1), end_date=date(2026, 11, 30)),
            models.Postponement(person_id='synthetic-3', type='delay', reason='미래 연기', status='approved',
                                start_date=date(2026, 12, 10), end_date=date(2026, 12, 20)),
            models.Postponement(person_id='synthetic-5', type='delay', reason='국외', status='approved',
                                start_date=date(2026, 12, 1), end_date=date(2026, 12, 31)),
            models.Postponement(person_id='synthetic-8', type='hold', reason='검토중', status='pending',
                                start_date=date(2026, 12, 1), end_date=date(2026, 12, 31)),
            models.AnnualStatus(person_id='synthetic-6', service_year=3, mobilization_status='일부보류'),
        ])
        db.commit()
        yield db, engine
    engine.dispose()


def section(document, key):
    return next(value for value in document['sections'] if value['key'] == key)


def source_event(identifier, category, action, **changes):
    return {'id': identifier, 'category': category, 'action': f'{category}.{action}',
            'occurred_at': '2026-12-08T15:00:00+09:00', 'summary': f'{category} 처리',
            'people': [{'name': '가상인원', 'military_number': 'synthetic-1', 'branch': '육군', 'rank': '병장'}],
            'details': {}, **changes}


def test_population_counts_share_active_review_rules_without_training_recalculation(population_db):
    db, engine = population_db
    statements = []
    listener = lambda _conn, _cursor, statement, *_: statements.append(statement)
    event.listen(engine, 'before_cursor_execute', listener)
    try:
        captured = collect_population(db, '2026-12-08')
    finally:
        event.remove(engine, 'before_cursor_execute', listener)
    assert len(statements) == 4
    assert all(statement.lstrip().upper().startswith('SELECT') for statement in statements)
    assert captured['total_people'] == 9
    assert sum(row['count'] for row in captured['resource_status']) == 9
    assert captured['unavailable'] == [
        {'branch': '공군', 'status': '비활성', 'count': 1},
        {'branch': '육군', 'status': '보류', 'count': 2},
        {'branch': '해군', 'status': '국외 체류', 'count': 1},
        {'branch': '해군', 'status': '연기', 'count': 1},
    ]
    assert {'branch': '육군', 'rank': '미등록', 'count': 1} in captured['resource_status']
    assert not db.new and not db.dirty and not db.deleted
    assert len(list(db.scalars(select(models.Person)))) == 9
    assert collect_population(db, '2026-12-08') == captured


def test_annual_and_historical_partial_hold_match_roster_rules(population_db):
    db, _ = population_db
    person = db.get(models.Person, 'synthetic-0')
    db.add(models.FormationHistoryStatus(person_id=person.military_number, service_year=3, mobilization_status='partial_hold'))
    db.commit()
    assert next(row['count'] for row in collect_population(db, '2026-12-08')['unavailable']
                if row['branch'] == '육군' and row['status'] == '보류') == 3


def test_registered_leave_is_counted_without_treating_missing_information_as_unavailable(population_db):
    db, _ = population_db
    db.get(models.Person, 'synthetic-0').status = 'on_leave'
    db.commit()
    rows = collect_population(db, '2026-12-08')['unavailable']
    assert {'branch': '육군', 'status': '휴가 중', 'count': 1} in rows
    assert not {'연차 미등록', '직책 미등록', '학생예비군'} & {row['status'] for row in rows}


def test_empty_business_database_is_not_replaced_with_invented_people():
    engine = create_engine('sqlite:///:memory:')
    models.Person.metadata.create_all(engine)
    with Session(engine) as db:
        assert collect_population(db, '2026-12-08') == {'total_people': 0, 'resource_status': [], 'unavailable': []}
    engine.dispose()


def test_old_date_without_population_has_no_fabricated_counts():
    content = build_digital('2025-01-01', [], None)
    assert list(SECTION_TITLES) == [value['key'] for value in content['sections']]
    assert all(not value['rows'] for value in content['sections'])
    assert DigitalContent.model_validate(content).model_dump() == content


def test_population_row_identifiers_stay_stable_when_counts_change(population_db):
    db, _ = population_db
    counts = collect_population(db, '2026-12-08')
    first = build_digital('2026-12-08', [], counts)
    counts['resource_status'][0]['count'] += 1
    second = build_digital('2026-12-08', [], counts)
    left, right = section(first, 'resource_status')['rows'][0], section(second, 'resource_status')['rows'][0]
    assert left['id'] == right['id'] and left['content'] != right['content']


def test_only_actual_resource_changes_and_result_operations_enter_their_sections():
    events = [source_event(1, 'personnel', 'create'), source_event(2, 'personnel', 'delete'),
              source_event(3, 'transfer_in', 'submit'), source_event(4, 'transfer_in', 'confirm'),
              source_event(5, 'transfer_in', 'reject'), source_event(6, 'training', 'schedule_create'),
              source_event(7, 'training', 'results'), source_event(8, 'postponement', 'approve'),
              source_event(9, 'travel', 'update')]
    content = build_digital('2026-12-08', events, None)
    assert [row['id'] for row in section(content, 'resource_changes')['rows']] == ['event:1', 'event:2', 'event:4']
    assert [row['id'] for row in section(content, 'training')['rows']] == ['event:7']
    assert [row['id'] for row in section(content, 'references')['rows']] == ['event:3', 'event:5', 'event:6', 'event:8', 'event:9']
    assert '가상인원 · synthetic-1 · 육군 · 병장' in section(content, 'training')['rows'][0]['content']


def test_manual_or_scheduled_training_record_edits_remain_reference_work_without_claiming_execution():
    events = [source_event(1, 'training', 'record_create'), source_event(2, 'training', 'record_update'),
              source_event(3, 'training', 'record_delete'), source_event(4, 'training', 'schedule_complete'),
              source_event(5, 'training', 'results')]
    content = build_digital('2026-12-08', events, None)
    assert [row['id'] for row in section(content, 'references')['rows']] == ['event:1', 'event:2', 'event:3']
    assert [row['id'] for row in section(content, 'training')['rows']] == ['event:4', 'event:5']


def test_carried_event_keeps_actual_occurrence_date_and_recorded_training_dates():
    source = source_event(1, 'training', 'results', occurred_at='2026-12-08T15:30:00Z', details={
        '처리 내용': '훈련 결과 확정', '변경 항목': [
            {'대상': '훈련 기록 7', '항목': '훈련 날짜', '이전': None, '이후': '2026-12-07'},
            {'대상': '훈련 기록 7', '항목': '참석 상태', '이전': '훈련 예정', '이후': '무단불참'},
            {'대상': '훈련 기록 7', '항목': '이수 시간', '이전': 0, '이후': 0},
            {'대상': '훈련 기록 7', '항목': '저장 버전', '이전': 1, '이후': 2},
        ],
    })
    row = section(build_digital('2026-12-10', [source], None), 'training')['rows'][0]
    assert row['item'].startswith('2026-12-09 00:30')
    assert '2026-12-07' in row['content'] and '훈련 예정 → 무단불참' in row['content']
    assert '저장 버전' not in row['content']


def test_long_event_content_is_split_without_losing_source_characters():
    long_note = '긴 내용 ' * 3000
    content = build_digital('2026-12-08', [source_event(1, 'postponement', 'approve', people=[], summary='',
                            details={'처리 내용': '보류 승인', '담당자 기록': long_note})], None)
    rows = section(content, 'references')['rows']
    assert len(rows) > 1
    assert ''.join(row['content'] for row in rows) == '담당자 기록: ' + long_note
    assert all(len(row['content']) <= MAX_CONTENT_LENGTH for row in rows)
    assert len({row['id'] for row in rows}) == len(rows)


def test_merge_refreshes_only_untouched_rows_and_keeps_deletions_and_custom_input():
    previous = build_digital('2026-12-08', [source_event(index, 'postponement', 'approve') for index in range(1, 5)], None)
    edited = deepcopy(previous)
    written = section(edited, 'references')['rows']
    written[0]['content'] = '담당자 정정'
    written[1]['content'] = ''
    written.pop(2)
    written.append({'id': 'manual:one', 'item': '직접 기록', 'content': '추가 내용'})
    current = deepcopy(previous)
    latest = section(current, 'references')['rows']
    for row in latest:
        row['content'] = '변경된 원본'
    latest.append({'id': 'event:5', 'item': '새 업무', 'content': '새 처리 내용'})
    expected_previous, expected_edited, expected_current = deepcopy(previous), deepcopy(edited), deepcopy(current)
    merged = section(merge_digital(edited, previous, current), 'references')['rows']
    assert [(row['id'], row['content']) for row in merged] == [
        ('event:1', '담당자 정정'), ('event:2', ''), ('event:4', '변경된 원본'),
        ('manual:one', '추가 내용'), ('event:5', '새 처리 내용'),
    ]
    assert previous == expected_previous and edited == expected_edited and current == expected_current


def test_merge_drops_removed_untouched_source_but_preserves_edited_source():
    previous = build_digital('2026-12-08', [source_event(1, 'travel', 'create'), source_event(2, 'travel', 'create')], None)
    edited = deepcopy(previous)
    section(edited, 'references')['rows'][0]['item'] = '직접 정정 제목'
    empty = build_digital('2026-12-08', [], None)
    merged = merge_digital(edited, previous, empty)
    assert [row['id'] for row in section(merged, 'references')['rows']] == ['event:1']
    copy = merge_digital(None, None, previous)
    section(copy, 'references')['rows'].clear()
    assert len(section(previous, 'references')['rows']) == 2


@pytest.mark.parametrize('modify', [
    lambda value: value.update(schema_version=2),
    lambda value: value.update(extra='not allowed'),
    lambda value: value['sections'].pop(),
    lambda value: value['sections'].__setitem__(1, deepcopy(value['sections'][0])),
    lambda value: value['sections'][0].update(key='logistics'),
    lambda value: value['sections'][0].update(title='다른 제목'),
    lambda value: value['sections'][0].update(rows=[{'id': 'a', 'item': 3, 'content': ''}]),
    lambda value: value['sections'][0].update(rows=[{'id': '', 'item': '', 'content': ''}]),
    lambda value: value['sections'][0].update(rows=[{'id': 'a', 'item': '', 'content': 'x' * 6001}]),
    lambda value: value['sections'][0].update(rows=[{'id': 'a', 'item': '', 'content': ''}] * 2),
    lambda value: value['sections'][0].update(rows=[{'id': str(i), 'item': '', 'content': ''} for i in range(301)]),
])
def test_digital_validation_rejects_unknown_or_oversized_structures(modify):
    value = build_digital('2026-12-08', [], None)
    modify(value)
    with pytest.raises(ValidationError):
        validate_content(value)


def test_validation_limits_total_utf8_size_and_normalizes_only_section_order():
    content = build_digital('2026-12-08', [], None)
    content['sections'].reverse()
    content['sections'][0]['rows'] = [{'id': 'manual:a', 'item': '  제목  ', 'content': ''}]
    normalized = validate_content(content)
    assert [row['key'] for row in normalized['sections']] == list(SECTION_TITLES)
    assert section(normalized, 'references')['rows'][0]['item'] == '  제목  '
    section(normalized, 'references')['rows'] = [{'id': str(index), 'item': '', 'content': '가' * 6000} for index in range(31)]
    with pytest.raises(ValidationError, match='500 KiB'):
        validate_content(normalized)
