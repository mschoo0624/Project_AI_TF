"""Formation-card source selection and downloads use only isolated synthetic data."""

from contextlib import contextmanager
from dataclasses import asdict
from datetime import date
from importlib import import_module
from urllib.parse import unquote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app import models
from user.app.database import Base, get_db
from user.app.formation_card.data import build_card


TODAY = date(2026, 12, 6)
MILITARY_NUMBER = '26-990001'


@pytest.fixture
def engine():
    isolated = create_engine(
        'sqlite://', poolclass=StaticPool,
        connect_args={'check_same_thread': False},
    )
    Base.metadata.create_all(isolated)
    try:
        yield isolated
    finally:
        isolated.dispose()


@pytest.fixture
def db(engine):
    with Session(engine) as session:
        yield session


def person(db, **changes):
    values = {
        'military_number': MILITARY_NUMBER,
        'name': '가상 편성카드 대상자',
        'branch': '육군',
        'rank': '병장',
        'unit': '가상 예비군 중대',
        'service_year': 3,
        'mobilization_status': '동원미지정',
        'position': '소총수',
    }
    values.update(changes)
    saved = models.Person(**values)
    db.add(saved)
    db.commit()
    return saved


def education(db, *, year=1, hours=8, **changes):
    values = {
        'person_id': MILITARY_NUMBER,
        'education_year': year,
        'training_year': 2026,
        'training_type': '기본훈련',
        'training_round': 1,
        'attendance_status': 'completed',
        'training_hours': hours,
        'source_kind': 'manual',
    }
    values.update(changes)
    row = models.Education(**values)
    db.add(row)
    return row


def summary(db, *, year=1, hours=8, training_type='기본훈련', **changes):
    values = {
        'person_id': MILITARY_NUMBER,
        'service_year': year,
        'training_type': training_type,
        'required_hours': 32,
        'counted_hours': hours,
        'credited_hours': 0,
    }
    values.update(changes)
    row = models.TrainingYearResult(**values)
    db.add(row)
    return row


@contextmanager
def forbid_writes(engine):
    """Reject both emitted mutation SQL and commits, including empty commits."""
    def reject_mutation(connection, cursor, statement, parameters, context, executemany):
        keyword = statement.lstrip().split(None, 1)[0].upper()
        assert keyword not in {
            'INSERT', 'UPDATE', 'DELETE', 'REPLACE', 'CREATE', 'ALTER', 'DROP',
            'TRUNCATE', 'VACUUM', 'REINDEX', 'ATTACH', 'DETACH',
        }, f'Formation-card reads must not mutate data: {keyword}'

    def reject_commit(session):
        pytest.fail('Formation-card reads must not commit or recalculate stored results.')

    event.listen(engine, 'before_cursor_execute', reject_mutation)
    event.listen(Session, 'before_commit', reject_commit)
    try:
        yield
    finally:
        event.remove(Session, 'before_commit', reject_commit)
        event.remove(engine, 'before_cursor_execute', reject_mutation)


def test_known_person_fields_and_empty_years_need_no_recalculation(db, engine):
    saved = person(
        db, address='가상시 테스트로 123', callup_unit='가상 소집부대',
        discharge_date=date(2023, 2, 15),
    )
    with forbid_writes(engine):
        card = build_card(db, saved, today=TODAY)
    assert card.printed_on == TODAY
    assert card.fields['name'] == saved.name
    assert card.fields['military_number'] == MILITARY_NUMBER
    assert card.fields['address'] == '가상시 테스트로 123'
    assert card.fields['callup_unit'] == '가상 소집부대'
    assert card.fields['branch'] == '육군'
    assert card.fields['rank'] == '병장'
    assert card.fields['discharge_date'] == '2023.02.15'
    assert [year.service_year for year in card.years] == [1, 2, 3]
    assert all(year.records == [] for year in card.years)
    for unknown in ('birth_date', 'resident_number', 'phone', 'enlistment_date'):
        assert not card.fields.get(unknown)
    assert not db.new and not db.dirty and not db.deleted


@pytest.mark.parametrize('service_year', [None, 0])
def test_missing_or_zero_service_year_does_not_invent_training_years(db, service_year):
    saved = person(db, service_year=service_year)
    education(db, year=1, hours=8)
    db.commit()
    assert build_card(db, saved, today=TODAY).years == []


def test_assignment_and_current_approved_excusal_sources(db, engine):
    squad = models.Squad(name='1분대')
    db.add(squad)
    db.flush()
    unit = models.OrganizationNode(name='가상동대', kind='company')
    db.add(unit)
    db.flush()
    db.add(models.OrganizationNode(name='1분대', kind='squad', parent_id=unit.id, squad_id=squad.id))
    saved = person(db, squad_id=squad.id)
    db.add(models.Assignment(person_id=MILITARY_NUMBER, squad_id=squad.id,
                             assigned_date=date(2026, 1, 2), status='assigned'))
    record = education(db, hours=0, attendance_status='postponed')
    db.flush()
    db.add_all([
        models.Postponement(person_id=MILITARY_NUMBER, type='delay', status='approved',
                            reason='확인된 시험', education_record_id=record.id,
                            start_date=date(2026, 12, 1), end_date=date(2026, 12, 31)),
        models.Postponement(person_id=MILITARY_NUMBER, type='법규보류', status='approved',
                            reason='직업이 확인되지 않은 사유', start_date=date(2026, 1, 1),
                            end_date=date(2026, 12, 31)),
        models.Postponement(person_id=MILITARY_NUMBER, type='delay', status='pending', reason='미승인 사유'),
        models.Postponement(person_id=MILITARY_NUMBER, type='delay', status='approved',
                            reason='종료된 사유', end_date=date(2026, 12, 5)),
    ])
    db.commit()
    with forbid_writes(engine):
        card = build_card(db, saved, today=TODAY)
    assert card.fields['formation_unit'] == '가상동대 > 1분대'
    assert card.fields['assigned_on'] == '2026.01.02'
    assert card.fields['delay_type'] == '기본훈련'
    assert card.fields['delay_reason'] == '확인된 시험'
    assert card.fields['hold_kind'] == '법규보류'
    assert not card.fields.get('hold_occupation')
    assert card.years[0].records == []


def test_current_service_year_comes_from_verified_date_and_filters_record_years(db):
    saved = person(db, service_year=99, discharge_date=date(2024, 12, 31))
    for year in (0, 1, 2, 3, 99):
        education(db, year=year, hours=year + 1)
    db.commit()
    card = build_card(db, saved, today=TODAY)
    assert [year.service_year for year in card.years] == [1, 2]
    assert [[row.completed_hours for row in year.records] for year in card.years] == [['2'], ['3']]
    assert saved.service_year == 99, 'Printing must not persist a service-year recalculation.'


def test_service_year_above_eight_is_preserved_and_release_date_uses_existing_rule(db):
    saved = person(
        db, service_year=1, origin_type='상근예비역',
        discharge_date=date(2020, 1, 1), callup_release_date=date(2017, 5, 1),
    )
    card = build_card(db, saved, today=TODAY)
    assert [year.service_year for year in card.years] == list(range(1, 10))
    assert saved.service_year == 1


def test_each_positive_record_is_one_row_and_summary_does_not_duplicate_it(db):
    saved = person(db, service_year=2)
    education(db, hours=4, scheduled_date=date(2026, 3, 1), attendance_status='조기퇴소')
    education(db, hours=8, scheduled_date=date(2026, 7, 1), training_round=2)
    summary(db, hours=12)
    summary(db, year=2, hours=6, training_type='작계훈련', credited_hours=8)
    db.commit()
    card = build_card(db, saved, today=TODAY)
    rows = card.years[0].records
    assert len(rows) == 2
    assert [row.completed_hours for row in rows] == ['4', '8']
    assert [row.dates for row in rows] == ['2026.03.01', '2026.07.01']
    fallback = card.years[1].records
    assert len(fallback) == 1
    assert asdict(fallback[0]) == {
        'training_type': '작계훈련', 'completed_hours': '6',
        'dates': '', 'progress': '', 'planned_hours': '', 'remaining_hours': '',
        'result': '', 'location': '',
    }


def test_normalized_type_and_zero_hour_record_block_stale_summary(db):
    saved = person(db, service_year=2)
    education(db, hours=8, training_type='동원훈련II형')
    summary(db, hours=8, training_type='동원훈련Ⅱ형')
    education(db, year=2, hours=0, attendance_status='scheduled')
    summary(db, year=2, hours=32)
    db.commit()
    card = build_card(db, saved, today=TODAY)
    assert len(card.years[0].records) == 1
    assert card.years[0].records[0].completed_hours == '8'
    assert card.years[1].records == []


def test_only_positive_counted_summary_hours_can_create_fallback(db):
    saved = person(db, service_year=3)
    summary(db, year=1, hours=0, credited_hours=28, required_hours=28)
    summary(db, year=2, hours=7, credited_hours=21, required_hours=28)
    summary(db, year=3, hours=0, credited_hours=0, required_hours=32)
    db.commit()
    card = build_card(db, saved, today=TODAY)
    assert card.years[0].records == []
    assert card.years[2].records == []
    assert [row.completed_hours for row in card.years[1].records] == ['7']
    assert card.years[1].records[0].planned_hours == ''
    assert card.years[1].records[0].remaining_hours == ''


def test_estimated_hours_print_no_synthetic_details_and_suppress_annual_duplicates(db):
    saved = person(db, service_year=2)
    education(
        db, hours=22, source_kind='estimated', training_year=1,
        scheduled_date=date(2025, 1, 1), training_round=1,
        notes='타 부대 전입 이수 훈련시간 (1년차)',
    )
    summary(db, hours=22)
    summary(db, hours=28, training_type='동원훈련Ⅰ형')
    education(db, year=2, hours=8, source_kind='transfer', scheduled_date=None)
    db.commit()
    card = build_card(db, saved, today=TODAY)
    assert len(card.years[0].records) == 1
    assert asdict(card.years[0].records[0]) == {
        'training_type': '', 'dates': '', 'progress': '', 'planned_hours': '',
        'completed_hours': '22', 'remaining_hours': '', 'result': '', 'location': '',
    }
    transfer = card.years[1].records[0]
    assert transfer.training_type == '기본훈련'
    assert transfer.completed_hours == '8'
    assert transfer.dates == ''


@pytest.mark.parametrize(
    'training_type,days,status,display',
    [
        ('기본훈련', [1, 2, 3], 'completed', '2026.05.01 ~ 2026.05.03'),
        ('기본훈련', [1, 3, 4], 'completed', '2026.05.01, 2026.05.03 ~ 2026.05.04'),
        ('동원훈련Ⅰ형', [1, 3, 4], 'completed', '2026.05.01 ~ 2026.05.04'),
        ('동원훈련Ⅱ형', [4, 1, 3], '무단불참', '2026.05.01 ~ 2026.05.04'),
        ('동원훈련I형', [1, 3, 4], 'completed', '2026.05.01 ~ 2026.05.04'),
        ('동원훈련II형', [1, 3, 4], '무단불참', '2026.05.01 ~ 2026.05.04'),
        ('동원훈련1형', [1, 3, 4], 'completed', '2026.05.01 ~ 2026.05.04'),
        ('동원훈련2형', [1, 3, 4], '무단불참', '2026.05.01 ~ 2026.05.04'),
        ('동원 훈련 Ⅱ 형', [1, 3, 4], 'completed', '2026.05.01 ~ 2026.05.04'),
        ('동원훈련Ⅰ형', [1], 'completed', '2026.05.01 ~ 2026.05.01'),
        ('동원훈련Ⅱ형', [], '무단불참', ''),
    ],
)
def test_training_period_uses_type_and_full_schedule_dates(db, training_type, days, status, display):
    saved = person(db, service_year=1)
    schedule = models.TrainingSchedule(
        title='가상 다일 훈련', location='가상 예비군훈련장', training_type=training_type, training_round=1,
        service_year=1, sessions=[
            models.TrainingSession(day_number=index + 1, session_date=date(2026, 5, day), credited_hours=8)
            for index, day in enumerate(days)
        ],
    )
    db.add(schedule)
    db.flush()
    hours = 0 if status == '무단불참' else 8
    education(db, hours=hours, schedule_id=schedule.id, training_type=training_type,
              attendance_status=status, scheduled_date=date(2026, 5, min(days)) if days else None)
    db.commit()
    rows = build_card(db, saved, today=TODAY).years[0].records
    assert len(rows) == 1
    assert rows[0].dates == display
    assert rows[0].location == '가상 예비군훈련장'
    planned = len(days) * 8
    assert rows[0].planned_hours == (str(planned) if planned else '')
    assert rows[0].completed_hours == str(hours)
    assert rows[0].remaining_hours == (str(planned - hours) if planned else '')
    assert rows[0].progress == (f'{hours}/{planned}' if planned else '')
    assert rows[0].result == ('무단불참' if status == '무단불참' else '이수')


def test_zero_hour_records_without_absence_do_not_create_training_rows(db):
    saved = person(db, service_year=1)
    for status in ('scheduled', 'postponed', 'round_hold', 'unknown'):
        education(db, hours=0, attendance_status=status)
    education(db, hours=0, source_kind='estimated', attendance_status='unexcused_absence')
    db.commit()
    assert build_card(db, saved, today=TODAY).years[0].records == []


def test_all_absence_rounds_are_printed_in_their_year_without_replacing_prior_completion(db, engine):
    saved = person(db, service_year=5)
    education(db, year=4, hours=32, training_type='동원훈련Ⅱ형', scheduled_date=date(2025, 6, 2))
    statuses = {1: '무단불참', 2: '무단_불참', 3: 'unexcused_absence'}
    for round_number in (3, 1, 2):
        when = date(2026, round_number * 3, 2)
        schedule = models.TrainingSchedule(
            title=f'가상 기본훈련 {round_number}차', training_type='기본훈련',
            training_round=round_number, service_year=5,
            sessions=[models.TrainingSession(day_number=1, session_date=when, credited_hours=8)],
        )
        db.add(schedule)
        db.flush()
        education(db, year=5, hours=0, training_round=round_number,
                  scheduled_date=when, schedule_id=schedule.id,
                  attendance_status=statuses[round_number], source_kind='attendance')
    summary(db, year=5, hours=8)
    db.commit()
    with forbid_writes(engine):
        card = build_card(db, saved, today=TODAY)
    assert [year.service_year for year in card.years] == [1, 2, 3, 4, 5]
    assert card.years[3].records[0].completed_hours == '32'
    assert card.years[3].records[0].result == '이수'
    rows = card.years[4].records
    assert len(rows) == 3
    assert [row.dates for row in rows] == ['2026.03.02', '2026.06.02', '2026.09.02']
    for row in rows:
        assert row.training_type == '기본훈련'
        assert row.result == '무단불참'
        assert row.progress == '0/8'
        assert row.planned_hours == row.remaining_hours == '8'
        assert row.completed_hours == '0'
    assert not db.new and not db.dirty and not db.deleted


@pytest.mark.parametrize('hours,status', [(8, 'completed'), (0, 'unexcused_absence')])
def test_missing_schedule_does_not_invent_total_hours(db, hours, status):
    saved = person(db, service_year=1)
    education(db, hours=hours, attendance_status=status, scheduled_date=date(2026, 5, 1))
    db.commit()
    rows = build_card(db, saved, today=TODAY).years[0].records
    assert len(rows) == 1
    assert rows[0].completed_hours == str(hours)
    assert rows[0].progress == rows[0].planned_hours == rows[0].remaining_hours == ''


def test_download_route_uses_read_only_data_returns_pdf_and_reports_missing_person(engine, monkeypatch):
    router_module = import_module('user.app.formation_card.router')
    with Session(engine) as session:
        person(session, service_year=1)
        education(session, hours=8, source_kind='transfer', scheduled_date=None)
        session.commit()

    rendered = []
    pdf_bytes = b'%PDF-1.4\n% isolated renderer stub; renderer tests cover the real PDF\n%%EOF\n'

    def render(card):
        rendered.append(card)
        return pdf_bytes

    monkeypatch.setattr(router_module, 'render_card', render)
    app = FastAPI()
    app.include_router(router_module.router)
    operation = app.openapi()['paths']['/reservists/{military_number}/formation-card.pdf']['get']
    assert set(operation['responses']['200']['content']) == {'application/pdf'}

    def database():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = database
    path = f'/reservists/{MILITARY_NUMBER}/formation-card.pdf'
    with TestClient(app) as client, forbid_writes(engine):
        inline = client.get(path)
        download = client.get(path, params={'download': 'true'})
        missing = client.get('/reservists/26-000000/formation-card.pdf')
    for response, disposition in ((inline, 'inline'), (download, 'attachment')):
        assert response.status_code == 200, response.text
        assert response.content == pdf_bytes
        assert response.headers['content-type'] == 'application/pdf'
        assert response.headers['cache-control'] == 'no-store'
        header = response.headers['content-disposition']
        assert header.startswith(disposition + ';')
        assert "filename*=UTF-8''" in header
        assert '편성카드' in unquote(header)
        assert MILITARY_NUMBER in unquote(header)
    assert missing.status_code == 404
    assert len(rendered) == 2
    assert rendered[0].fields['military_number'] == MILITARY_NUMBER
    assert rendered[0].years[0].records[0].completed_hours == '8'
