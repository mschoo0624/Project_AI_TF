"""Synthetic records in an in-memory DB; no production data is changed."""
from datetime import date, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app import models
from user.app.api.reservists import router
from user.app.database import ensure_training_complaint_columns, get_db
from user.app.models.education import Education
from user.app.models.annual_status import AnnualStatus
from user.app.models.person import Person
from user.app.models.organization import OrganizationNode
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.models.training_schedule import TrainingNotification, TrainingSchedule, TrainingSession
from user.app.schemas.prosecution_document import TrainingSnapshot
from user.app.services.prosecution_draft import draft_sources
from user.app.services.auth import get_current_user


@pytest.fixture
def db():
    engine = create_engine('sqlite://', poolclass=StaticPool,
                           connect_args={'check_same_thread': False})
    models.Person.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def target(db):
    person = Person(military_number='test-001', name='가상대상자', branch='육군',
                    rank='병장', service_year=3, mobilization_status='동원미지정')
    db.add(person)
    db.flush()
    records = [Education(person_id=person.military_number, education_year=3,
                         training_year=2026, scheduled_date=date(2026, month, 1),
                         training_type='동원훈련Ⅱ형', training_round=month,
                         attendance_status='무단불참', confirmed_by='test-reviewer')
               for month in (1, 2, 3)]
    db.add_all(records)
    db.commit()
    return person, records


def test_sources_use_confirmed_records_without_inventing_private_details(db):
    person, records = target(db)
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert result['is_target'] is True
    assert result['repeat'] == 'first'
    assert [row['id'] for row in result['records']] == [row.id for row in records]
    assert result['records'][0]['dates'] == ['2026-01-01']
    assert result['person']['reserve_unit'] == ''
    assert result['person']['address'] == ''
    assert 'birth_digits' not in result['person']
    assert result['records'][0]['schedule_title'] == ''
    assert result['records'][0]['training_year'] == 2026
    assert result['records'][0]['scheduled_hours'] is None
    assert result['records'][0]['completed_hours'] == 0
    assert result['records'][0]['confirmed_at'] is None
    assert result['records'][0]['location'] == ''
    assert result['records'][0]['delivered_at'] is None
    assert result['records'][0]['recipient'] == ''
    assert result['records'][0]['deliverer'] == ''
    assert result['records'][0]['absence_reason'] == ''
    assert result['records'][0]['postponement_approved'] is False
    assert not db.new and not db.dirty and not db.deleted


def test_person_unit_uses_organization_path_and_squad_fallback(db):
    person, _ = target(db)
    squad = Squad(name='1분대')
    root = OrganizationNode(name='가상동대', kind='root')
    db.add_all([squad, root])
    db.flush()
    person.squad = squad
    db.commit()
    assert draft_sources(db, person)['person']['reserve_unit'] == '1분대'
    platoon = OrganizationNode(name='2소대', kind='platoon', parent_id=root.id)
    db.add(platoon)
    db.flush()
    db.add(OrganizationNode(name='1분대', kind='squad', parent_id=platoon.id, squad_id=squad.id))
    db.commit()
    result = draft_sources(db, person)
    assert result['person'] == {
        'military_number': person.military_number, 'name': person.name,
        'rank': '병장', 'address': '', 'reserve_unit': '가상동대 > 2소대 > 1분대',
    }
    assert not db.new and not db.dirty and not db.deleted


def test_sources_use_registered_address_and_only_causative_training_types(db):
    person, records = target(db)
    person.address = '서울시 시험주소 123'
    unrelated = Education(person_id=person.military_number, education_year=3,
                          training_year=2026, scheduled_date=date(2026, 2, 2),
                          training_type='작계훈련', training_round=1,
                          attendance_status='무단불참', confirmed_by='reviewer')
    db.add(unrelated)
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert result['person']['address'] == person.address
    assert [row['id'] for row in result['records']] == [row.id for row in records]
    db.add(Education(person_id=person.military_number, education_year=3,
                     training_year=2026, scheduled_date=date(2026, 3, 2),
                     training_type='작계훈련', training_round=3,
                     attendance_status='무단불참', confirmed_by='reviewer'))
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert {row['training_type'] for row in result['records']} == {'동원훈련Ⅱ형', '작계훈련'}
    assert unrelated.id in {row['id'] for row in result['records']}


def test_excludes_unconfirmed_excused_future_and_other_people(db):
    person, records = target(db)
    other = Person(military_number='other', name='다른사람')
    db.add(other)
    db.flush()
    extra = []
    for owner, confirmed, day in [(person.military_number, None, date(2026, 1, 2)),
                                   (person.military_number, 'tester', date(2027, 1, 1)),
                                   ('other', 'tester', date(2026, 1, 2)),
                                   (person.military_number, 'tester', date(2026, 1, 3))]:
        extra.append(Education(person_id=owner, education_year=3, training_year=2026,
                               training_type='작계훈련', training_round=1,
                               attendance_status='무단불참', confirmed_by=confirmed, scheduled_date=day))
    db.add_all(extra)
    db.flush()
    db.add(Postponement(person_id=person.military_number, type='delay', reason='시험',
                        status='approved', education_record_id=extra[-1].id))
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert {row['id'] for row in result['records']} == {row.id for row in records}


def test_uses_session_dates_and_does_not_offer_non_target(db):
    person, records = target(db)
    schedule = TrainingSchedule(title='시험용 일정', training_type='동원훈련Ⅱ형', training_round=1, service_year=3)
    schedule.sessions = [TrainingSession(day_number=1, session_date=date(2026, 1, 1), credited_hours=8),
                         TrainingSession(day_number=2, session_date=date(2026, 1, 2), credited_hours=4)]
    db.add(schedule)
    db.flush()
    records[0].schedule_id = schedule.id
    records[0].confirmed_at = datetime(2026, 1, 3, 2, 30)
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert result['records'][0]['dates'] == ['2026-01-01', '2026-01-02']
    assert result['records'][0]['schedule_title'] == '시험용 일정'
    assert result['records'][0]['scheduled_hours'] == 12
    assert result['records'][0]['completed_hours'] == 0
    assert result['records'][0]['confirmed_at'] == '2026-01-03T02:30:00+00:00'
    for record in records:
        record.attendance_status = 'completed'
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert not result['is_target'] and not result['records']


def test_sources_read_recorded_notice_facts_once_without_using_issue_time_or_notes(db):
    person, records = target(db)
    schedule = TrainingSchedule(title='기본 장소 확인', location='○○예비군훈련장',
                                training_type='동원훈련Ⅱ형', training_round=1, service_year=3)
    db.add(schedule)
    db.flush()
    records[0].schedule_id = schedule.id
    records[0].absence_reason = '제출한 불참 사유'
    records[1].notes = '이 내용은 별도 운영 메모'
    db.add_all([
        TrainingNotification(education_id=records[0].id, status='sent',
                             issued_at=datetime(2025, 12, 1, 2), delivered_at=datetime(2025, 12, 10, 5, 30),
                             recipient='가상대상자(본인)', deliverer='전달 담당자'),
        TrainingNotification(education_id=records[1].id, status='sent',
                             issued_at=datetime(2026, 1, 1, 2)),
    ])
    db.commit()
    notification_queries = []

    def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        if 'FROM training_notification' in statement:
            notification_queries.append(statement)

    event.listen(db.bind, 'before_cursor_execute', capture)
    try:
        result = draft_sources(db, person, today=date(2026, 11, 23))
    finally:
        event.remove(db.bind, 'before_cursor_execute', capture)
    first, second, third = result['records']
    assert first['location'] == '○○예비군훈련장'
    assert first['delivered_at'] == '2025-12-10T05:30:00+00:00'
    assert first['recipient'] == '가상대상자(본인)' and first['deliverer'] == '전달 담당자'
    assert first['absence_reason'] == '제출한 불참 사유'
    assert second['delivered_at'] is None and second['absence_reason'] == ''
    assert third['recipient'] == '' and third['location'] == ''
    assert len(notification_queries) == 1
    assert all(TrainingSnapshot.model_validate(row).model_dump() == row for row in result['records'])
    assert not db.new and not db.dirty and not db.deleted


def test_training_complaint_migration_preserves_existing_rows_and_is_repeatable():
    engine = create_engine('sqlite://')
    with engine.begin() as connection:
        connection.execute(text('CREATE TABLE training_schedule (id INTEGER PRIMARY KEY, title TEXT)'))
        connection.execute(text('CREATE TABLE education (id INTEGER PRIMARY KEY, notes TEXT)'))
        connection.execute(text('CREATE TABLE training_notification (education_id INTEGER PRIMARY KEY, issued_at DATETIME)'))
        connection.execute(text("INSERT INTO training_schedule VALUES (1, '기존 일정')"))
        connection.execute(text("INSERT INTO education VALUES (1, '기존 메모')"))
        connection.execute(text("INSERT INTO training_notification VALUES (1, '2026-01-01 02:00:00')"))
        ensure_training_complaint_columns(connection)
        assert connection.execute(text('SELECT * FROM training_schedule')).one() == (1, '기존 일정', None)
        assert connection.execute(text('SELECT * FROM education')).one() == (1, '기존 메모', None)
        assert connection.execute(text('SELECT * FROM training_notification')).one() == (
            1, '2026-01-01 02:00:00', None, None, None)
        connection.execute(text("UPDATE training_notification SET recipient='등록 수령자' WHERE education_id=1"))
        ensure_training_complaint_columns(connection)
        assert connection.execute(text('SELECT recipient FROM training_notification')).scalar_one() == '등록 수령자'
        assert all(column['nullable'] for column in inspect(connection).get_columns('training_notification')
                   if column['name'] in {'delivered_at', 'recipient', 'deliverer'})
    engine.dispose()


def test_endpoint_handles_missing_person(db):
    person, _ = target(db)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: models.User(
        id=1, username='tester', unit_code='1234', is_active=True,
    )
    with TestClient(app) as client:
        assert client.get('/reservists/missing/prosecution-draft').status_code == 404
        response = client.get(f'/reservists/{person.military_number}/prosecution-draft')
        assert response.status_code == 200
        assert response.json()['person']['name'] == '가상대상자'


def test_future_third_absence_cannot_make_first_two_absences_complaint_facts(db):
    person, records = target(db)
    records[-1].scheduled_date = date(2027, 1, 1)
    db.commit()
    assert draft_sources(db, person, today=date(2026, 11, 23))['records'] == []


def test_type_two_distinguishes_new_year_first_round_from_carried_third_round(db):
    person, records = target(db)
    for row, day, year, round_number in zip(records,
            [date(2025, 5, 1), date(2025, 10, 1), date(2026, 2, 1)], [2, 2, 3], [1, 2, 1]):
        row.scheduled_date, row.training_year = day, day.year
        row.education_year, row.training_round = year, round_number
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert result['is_target'] is False and result['records'] == []
    assert not db.new and not db.dirty and not db.deleted
    # The prior obligation retains its year and third round across calendar years.
    records[-1].education_year, records[-1].training_round = 2, 3
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert result['is_target'] is True
    assert [row['id'] for row in result['records']] == [row.id for row in records]
    assert [row['training_year'] for row in result['records']] == [2025, 2025, 2026]
    assert any('3차' in reason for reason in result['reasons'])
    assert not db.new and not db.dirty and not db.deleted


def test_completed_prior_obligation_does_not_enter_new_third_round_evidence(db):
    person, old = target(db)
    db.add(Education(person_id=person.military_number, education_year=1,
                          training_year=2024, scheduled_date=date(2024, 1, 1),
                          training_type='동원훈련Ⅱ형', training_round=1, attendance_status='이수',
                          training_hours=32, confirmed_by='reviewer'))
    for month, row in enumerate(old, 1):
        row.education_year, row.training_year = 2, 2025
        row.scheduled_date = date(2025, month, 1)
    old[-1].attendance_status = '이수'
    old[-1].training_hours = 32
    new = [Education(person_id=person.military_number, education_year=3, training_year=2026,
                     scheduled_date=date(2026, month, 1), training_type='동원훈련Ⅱ형',
                     training_round=round_number, attendance_status='무단불참', confirmed_by='reviewer')
           for month, round_number in [(4, 1), (5, 2), (6, 3)]]
    db.add_all(new[:2])
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert not result['is_target'] and result['records'] == []
    db.add(new[-1])
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert result['is_target'] is True
    assert [row['id'] for row in result['records']] == [row.id for row in new]


def test_later_completion_does_not_remove_already_triggered_complaint_evidence(db):
    person, records = target(db)
    db.add(Education(person_id=person.military_number, education_year=3, training_year=2026,
                     scheduled_date=date(2026, 4, 1), training_type='동원훈련Ⅱ형',
                     training_round=3, attendance_status='이수', training_hours=32,
                     confirmed_by='reviewer'))
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert result['is_target'] is True
    assert [row['id'] for row in result['records']] == [row.id for row in records]


def test_excusing_prior_record_does_not_erase_a_separately_confirmed_third_round(db):
    person, records = target(db)
    db.add(Postponement(person_id=person.military_number, type='delay', reason='승인된 신청',
                        status='approved', education_record_id=records[0].id))
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert result['is_target'] is True
    assert [row['id'] for row in result['records']] == [row.id for row in records[1:]]
    db.add(Postponement(person_id=person.military_number, type='delay', reason='3차 승인',
                        status='approved', education_record_id=records[-1].id))
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert result['is_target'] is False and result['records'] == []


def test_converted_type_one_debt_prevents_premature_type_two_absence_reset(db):
    person = Person(military_number='converted', name='전환이월', branch='육군', rank='병장',
                    service_year=2, mobilization_status='동원미지정')
    db.add(person)
    db.flush()
    db.add_all([AnnualStatus(person_id=person.military_number, service_year=year, mobilization_status=status)
                for year, status in [(1, '동원지정'), (2, '동원미지정')]])
    old = Education(person_id=person.military_number, education_year=1, training_year=2025,
                    scheduled_date=date(2025, 5, 1), training_type='동원훈련Ⅰ형', training_round=1,
                    attendance_status='연기', training_hours=0)
    db.add(old)
    db.flush()
    db.add(Postponement(person_id=person.military_number, type='delay', reason='승인 연기',
                        status='approved', education_record_id=old.id))
    absences = [Education(person_id=person.military_number, education_year=2, training_year=2026,
                           scheduled_date=date(2026, month, 1), training_type='동원훈련Ⅱ형',
                           training_round=number, attendance_status='무단불참', confirmed_by='reviewer')
                for month, number in [(1, 1), (2, 2), (4, 3)]]
    db.add_all(absences)
    db.add(Education(person_id=person.military_number, education_year=2, training_year=2026,
                     scheduled_date=date(2026, 3, 1), training_type='동원훈련Ⅱ형', training_round=2,
                     attendance_status='이수', training_hours=32, confirmed_by='reviewer'))
    db.commit()
    result = draft_sources(db, person, today=date(2026, 11, 23))
    assert result['is_target'] is True
    assert [row['id'] for row in result['records']] == [row.id for row in absences]
