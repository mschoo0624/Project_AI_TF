"""Dashboard headcounts and composition use current personnel and training facts."""

from contextlib import closing
from datetime import date, datetime
import sqlite3

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from user.app.database import Base
from user.app.models.person import Person
from user.app.models.education import Education
from user.app.models.annual_status import AnnualStatus
from user.app.models.postpoment import Postponement
from user.app.models.squad import Squad
from user.app.models.transfer_intake import TransferIntake
from user.app.models.travel_record import TravelRecord
from user.app.api.dashboard import dashboard_daily, dashboard_summary
from user.app.services.training import all_training_progress
from user.app.services.dashboard import daily_counts, composition_counts
from user.app.worklog import repository


def test_summary_uses_unique_people_and_current_service_year():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        people = [Person(military_number=str(i), name='Test', branch='육군', rank='병장',
                         service_year=1, mobilization_status='동원지정', status='active') for i in range(6)]
        people[3].service_year = 7
        people[4].service_year = 2
        people[4].mobilization_status = '학생예비군'
        people[5].mobilization_status = '일부보류'
        people[0].squad = Squad(name='4분대')
        people[1].squad = Squad(name='4분대')
        db.add_all(people)
        db.add(AnnualStatus(person_id='4', service_year=1, mobilization_status='동원미지정'))
        db.add_all([
            Education(person_id='0', education_year=1, training_hours=28, attendance_status='completed'),
            Education(person_id='1', education_year=1, training_hours=0, attendance_status='unexcused_absence', training_round=1, confirmed_by='unit-test'),
            Education(person_id='1', education_year=1, training_hours=0, attendance_status='unexcused_absence', training_round=3, confirmed_by='unit-test'),
            Education(person_id='4', education_year=2, training_hours=8, attendance_status='completed'),
            Postponement(person_id='2', reason='test', training_year=date.today().year, status='approved'),
            Postponement(person_id='2', reason='duplicate', training_year=date.today().year, status='approved'),
            Postponement(person_id='0', reason='pending', training_year=date.today().year, status='pending'),
            Postponement(person_id='4', reason='past', training_year=date.today().year - 1, status='approved'),
        ])
        db.commit()
        result = dashboard_summary(db)
        assert result['total_people'] == 6
        assert result['by_squad'] == {'4분대': 2}
        assert result['held_or_delayed'] == 2
        assert result['prosecution_people'] == 1
        assert result['absent_people'] == 1
        assert result['training_targets'] == 4
        assert result['training_completed'] == 2
        # Completion is current-year only; historical debt stays in detailed progress.
        progress = [all_training_progress(db, person)[person.service_year] for person in people]
        assert result['training_targets'] == sum(p['required_hours'] > 0 for p in progress)
        assert result['training_completed'] == sum(p['required_hours'] > 0 and p['unmet_required_hours'] == 0
                                                  and p['training_status'] != 'NEEDS_REVIEW' for p in progress)
        assert result['prosecution_people'] == sum(p['prosecution_risk'] for p in progress)


def test_empty_database_summary():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        summary = dashboard_summary(db)
        for key in ('total_people', 'held_or_delayed', 'prosecution_people', 'training_targets', 'training_completed', 'absent_people'):
            assert summary[key] == 0
        assert summary['composition']['positions'] == []
        assert sum(summary['composition']['service_years'].values()) == 0


def test_overlapping_badges_count_once_per_metric_not_as_disjoint_populations():
    from user.app.services.person_status import operational_statuses

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        person = Person(military_number='overlap', name='Test', branch='육군', rank='병장',
                        service_year=2, position='소총수', mobilization_status='동원미지정', status='active')
        db.add(person)
        db.add_all([
            Postponement(person_id='overlap', reason='test', type=kind,
                         training_year=date.today().year, status='approved')
            for kind in ('hold', 'delay')
        ])
        db.add(Education(person_id='overlap', education_year=1, training_year=date.today().year - 1,
                         training_type='동원훈련Ⅰ형', attendance_status='무단불참',
                         training_hours=0, confirmed_by='unit-test'))
        db.commit()
        assert {'보류', '연기', '동원미지정', '고발대상자'} <= set(operational_statuses(db, [person])['overlap'])
        counts = dashboard_summary(db)
        assert counts['total_people'] == counts['held_or_delayed'] == counts['prosecution_people'] == 1


def test_dashboard_completes_officer_type_two_at_28_hours():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        person = Person(
            military_number='officer-makeup', name='간부 보충훈련', branch='육군',
            rank='하사', service_year=1, position='분대장',
            mobilization_status='동원미지정', status='active',
        )
        db.add(person)
        db.add(Education(
                person_id=person.military_number, education_year=1, training_year=2026,
                training_type='동원훈련Ⅱ형', training_round=2,
                attendance_status='completed', training_hours=28,
            ))
        db.commit()

        result = dashboard_summary(db)

        assert result['training_targets'] == 1
        assert result['training_completed'] == 1


def test_composition_counts_existing_fields_and_refreshes_after_edit():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for index, (rank, year, position) in enumerate([
            ('병장', 1, '통신병'), ('일병', 5, '통신병'), ('병장', 8, None),
            ('병장', 0, ''), ('하사', 2, '행정병'), ('대위', 3, ' 행정병 '), (None, None, '보충'),
        ]):
            db.add(Person(military_number=str(index), name='Test', branch='육군', rank=rank, service_year=year, position=position))
        db.commit()
        result = dashboard_summary(db)['composition']
        assert (result['officers'], result['soldiers'], result['other']) == (2, 4, 1)
        assert list(result['service_years'].values()) == [1, 1, 1, 1]
        assert {row['label']: row['count'] for row in result['positions']} == {'통신병': 2, '행정병': 2, '미등록': 2, '보충': 1}
        assert sum(row['count'] for row in result['positions']) == 7
        person = db.get(Person, '0')
        person.service_year = 6
        person.position = '의무병'
        db.commit()
        updated = composition_counts(db)
        assert updated['service_years']['1~4년차'] == 0
        assert updated['service_years']['5~6년차'] == 2
        assert {row['label']: row['count'] for row in updated['positions']}['의무병'] == 1


def test_daily_counts_korean_day_boundaries_and_unique_approvals():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Person(military_number='1', name='Test', branch='육군'))
        db.add_all([
            Postponement(person_id='1', type='hold', reason='test', status='approved', approved_at=datetime(2026, 9, 21, 15)),
            Postponement(person_id='1', type='hold', reason='duplicate', status='approved', approved_at=datetime(2026, 9, 22, 14, 59)),
            Postponement(person_id='1', type='delay', reason='next day', status='approved', approved_at=datetime(2026, 9, 22, 15)),
            Postponement(person_id='1', type='delay', reason='undated', status='approved'),
        ])
        db.commit()
        assert daily_counts(db, date(2026, 9, 22))['counts'] == dict(
            hold=1, delay=0, departure=0, arrival=0, transfer_in=0, transfer_out=0,
        )


def test_daily_travel_counts_actual_movements_once_and_refreshes_after_correction():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    day = date(2026, 9, 22)
    previous = date(2026, 9, 21)
    with Session(engine) as db:
        db.add_all(Person(military_number=str(i), name='Test') for i in range(5))
        pending = TravelRecord(person_id='2', departure_date=previous, expected_return_date=day)
        db.add_all([
            TravelRecord(person_id='0', departure_date=previous, actual_return_date=day),
            TravelRecord(person_id='0', departure_date=day),
            TravelRecord(person_id='0', departure_date=day),
            TravelRecord(person_id='1', departure_date=previous, actual_return_date=day),
            pending,
            TravelRecord(person_id='3', kind='seaman', departure_date=day, actual_return_date=day),
            TravelRecord(person_id='4', kind='aircrew', departure_date=day, actual_return_date=day),
        ])
        db.commit()

        assert dashboard_daily(day, db) == {
            'date': '2026-09-22',
            'counts': dict(hold=0, delay=0, departure=1, arrival=2, transfer_in=0, transfer_out=0),
        }
        pending.actual_return_date = day
        db.commit()
        assert daily_counts(db, day)['counts']['arrival'] == 3
        assert daily_counts(db, previous)['counts']['departure'] == 3


@pytest.mark.parametrize('shared_store', [True, False])
def test_daily_transfers_use_confirmation_and_occurrence_day_not_submission_or_report_day(shared_store):
    archive = repository.db_path()
    engine = create_engine(f'sqlite:///{archive.as_posix()}' if shared_store else 'sqlite://')
    Base.metadata.create_all(engine)
    day = date(2026, 9, 22)
    with Session(engine) as db:
        for number, status, reviewed in (
            ('1', 'confirmed', datetime(2026, 9, 21, 15)),
            ('2', 'confirmed', datetime(2026, 9, 22, 14, 59)),
            ('3', 'confirmed', datetime(2026, 9, 22, 15)),
            ('4', 'pending', None),
            ('5', 'rejected', datetime(2026, 9, 22, 9)),
        ):
            db.add(TransferIntake(military_number=number, status=status, reviewed_at=reviewed,
                                  person_details={}, training_records=[], submitted_at=datetime(2026, 9, 21)))
        db.commit()
        assert daily_counts(db, day)['counts']['transfer_in'] == 2
        if shared_store:
            assert not db.connection().exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE name='worklog_event'"
            ).first()
        else:
            assert not archive.exists()

        def record(category, action, number, registration=None):
            repository.append_event(
                category=category, action=f'{category}.{action}', summary='처리', actor='test',
                occurred_at='2026-09-22T10:00:00+09:00', people=[{'military_number': number}],
                details={'변경 항목': [{'항목': '등록 구분', '이후': registration}]},
            )

        record('personnel', 'create', '1', '예비군 전입')
        record('personnel', 'create', '6', '예비군 전입')
        record('personnel', 'create', '7', '신규')
        record('personnel', 'delete', '8')
        record('transfer_out', 'reject', '8')
        with closing(sqlite3.connect(repository.db_path())) as log:
            log.execute('UPDATE worklog_day SET approved_revision=1 WHERE date=?', (day.isoformat(),))
            log.commit()
        record('transfer_out', 'confirm', '9')
        record('transfer_out', 'confirm', '9')
        counts = daily_counts(db, day)['counts']
        assert counts['transfer_in'] == 3
        assert counts['transfer_out'] == 1
        following = daily_counts(db, date(2026, 9, 23))['counts']
        assert following['transfer_in'] == 1
        assert following['transfer_out'] == 0
    engine.dispose()
