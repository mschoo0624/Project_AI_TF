"""Shared training assessments and unit labels must agree with the roster without N+1 reads."""
from contextlib import contextmanager
from datetime import date

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from user.app import models
from user.app.api.reservists import list_prosecution_targets
from user.app.copilot.filters import PersonFilter, resolve_people, squad_scope
from user.app.copilot.insights import collect_status, person_summary, PersonSummaryArgs
from user.app.models.education import Education
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.services.organization_labels import squad_labels


@pytest.fixture
def db():
    engine = create_engine('sqlite://')
    models.Person.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


@contextmanager
def reads(db):
    queries = []
    def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith('SELECT'):
            queries.append(statement)
    event.listen(db.bind, 'before_cursor_execute', capture)
    try:
        yield queries
    finally:
        event.remove(db.bind, 'before_cursor_execute', capture)


def person(db, number, year=1):
    row = Person(military_number=number, name=number, branch='육군', rank='병장',
                 service_year=year, position='소총수', mobilization_status='동원지정', status='active')
    db.add(row)
    db.flush()
    return row


def absence(db, owner, *, kind='동원훈련Ⅰ형', round=1, year=1):
    row = Education(person_id=owner.military_number, education_year=year, training_year=2020,
                    training_type=kind, training_round=round, attendance_status='무단불참',
                    scheduled_date=date(2020, 1, round), training_hours=0, confirmed_by='tester')
    db.add(row)
    db.flush()
    return row


def test_chat_and_roster_use_same_incidents_for_first_year_and_past_obligations(db):
    absence(db, person(db, 'first-year'))
    absence(db, person(db, 'older', 7))
    absence(db, person(db, 'third-round'), kind='동원훈련Ⅱ형', round=3)
    absence(db, person(db, 'not-third'), kind='동원훈련Ⅱ형', round=2)
    excused = absence(db, person(db, 'excused'))
    db.add(Postponement(person_id='excused', type='delay', status='approved', reason='test',
                        education_record_id=excused.id))
    person(db, 'missing-hours', 5)
    db.commit()
    expected = {item['military_number']: item['prosecution_reason'] for item in list_prosecution_targets(db)}
    assert set(expected) == {'first-year', 'older', 'third-round'}
    filtered = resolve_people(db, PersonFilter(training='prosecution'))
    assert filtered.reasons == expected
    assert {row.military_number for row in filtered.people} == set(expected)
    assert collect_status(db).prosecution == expected
    assert '고발 검토 대상' in person_summary(db, PersonSummaryArgs(military_number='older')).message


def test_status_snapshot_reads_training_rows_once_and_does_not_cache_between_requests(db):
    sizes = []
    for size in (1, 25):
        for index in range(0 if size == 1 else 1, size):
            absence(db, person(db, f'person-{index}'))
        db.commit()
        with reads(db) as queries:
            snapshot = collect_status(db)
        sizes.append(len(queries))
        assert len(snapshot.prosecution) == size
        assert sum('FROM education ' in query for query in queries) == 1
    assert sizes[0] == sizes[1]
    row = db.scalar(select(Education).where(Education.person_id == 'person-0'))
    row.attendance_status = '이수'
    row.training_hours = 28
    db.commit()
    assert 'person-0' not in collect_status(db).prosecution


def test_squad_labels_preserve_short_and_full_names_with_constant_queries(db):
    db.add(OrganizationNode(id=1, name='동대', kind='root'))
    db.add(OrganizationNode(id=2, name='1소대', kind='platoon', parent_id=1))
    for index in range(1, 31):
        db.add(Squad(id=index, name=f'저장 분대 {index}'))
        db.add(OrganizationNode(id=10 + index, name=f'{index}분대', kind='squad', parent_id=2, squad_id=index))
    db.add(Squad(id=99, name='트리 없는 분대'))
    db.commit()
    for count in (1, 30):
        with reads(db) as queries:
            names = squad_labels(db, range(1, count + 1))
        assert len(queries) == 2
        assert names[1] == '1소대 1분대'
    assert squad_labels(db, [1], full_path=True) == {1: '동대 > 1소대 > 1분대'}
    assert squad_labels(db, [99, 100]) == {99: '트리 없는 분대', 100: '100번 분대'}
    assert squad_labels(db, [99, 100], full_path=True) == {99: '트리 없는 분대'}
    with reads(db) as queries:
        assert squad_labels(db, []) == {}
    assert queries == []


def test_full_unit_path_stops_at_cycles(db):
    db.add(Squad(id=1, name='1분대'))
    db.add_all([OrganizationNode(id=1, kind='platoon', name='1소대', parent_id=2),
                OrganizationNode(id=2, kind='squad', name='1분대', parent_id=1, squad_id=1)])
    db.commit()
    assert squad_labels(db, [1], full_path=True) == {1: '1소대 > 1분대'}


def test_ambiguous_squad_lookup_batches_parent_reads(db):
    for index in range(1, 31):
        db.add(Squad(id=index, name='1분대'))
        db.add(OrganizationNode(id=index, kind='platoon', name=f'{index}소대'))
        db.add(OrganizationNode(id=100 + index, kind='squad', name='1분대', parent_id=index, squad_id=index))
    db.commit()
    with reads(db) as queries:
        message = squad_scope(db, None, '1분대')
    assert '여러 소대' in message
    assert len(queries) == 2
    assert squad_scope(db, '30소대', '1분대') == ([30], '30소대 1분대')
