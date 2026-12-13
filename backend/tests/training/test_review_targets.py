"""Training review keeps incomplete and unconfirmed records separate from prosecution."""

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from user.app.database import Base
from user.app.models.person import Person
from user.app.models.education import Education
from user.app.models.postpoment import Postponement
from user.app.api.reservists import list_prosecution_targets, list_training_review_targets
from user.app.services.training import all_training_progress
from datetime import date, timedelta


def test_missing_records_and_undated_approval_remain_in_training_review():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            Person(military_number='review', name='미이수', branch='육군', rank='병장',
                     service_year=1, position='소총수', mobilization_status='동원미지정', status='active'),
            Person(military_number='postponed', name='연기', branch='육군', rank='병장',
                     service_year=1, position='소총수', mobilization_status='동원미지정', status='active'),
        ])
        db.add(Postponement(
            person_id='postponed', reason='훈련 연기',
            training_year=date.today().year, status='approved',
        ))
        db.commit()

        targets = list_training_review_targets(db)

        assert len(targets) == 2
        assert {target['military_number'] for target in targets} == {'review', 'postponed'}
        assert all(target['review_years'] == [1] for target in targets)
        assert all(target['remaining_hours'] == 32 for target in targets)


def test_training_review_list_excludes_future_scheduled_session():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        person = Person(
            military_number='future-session', name='훈련 예정', branch='육군', rank='병장',
            service_year=1, position='소총수', mobilization_status='동원미지정', status='active',
        )
        db.add(person)
        db.add(Education(
            person_id=person.military_number,
            education_year=1,
            training_year=date.today().year,
            scheduled_date=date.today() + timedelta(days=1),
            training_type='동원훈련Ⅱ형',
            training_round=1,
            attendance_status='scheduled',
            training_hours=0,
        ))
        db.commit()

        assert list_training_review_targets(db) == []


def test_outstanding_overdue_and_missing_records_only_appear_in_review_list():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        people = [
            Person(
                military_number=number, name=number, branch='육군', rank='병장',
                service_year=1, position='소총수',
                mobilization_status='동원미지정', status='active',
            )
            for number in ('review-outstanding', 'review-overdue', 'review-no-record')
        ]
        db.add_all(people)
        db.add_all([
            Education(
                person_id='review-outstanding',
                education_year=1,
                training_year=date.today().year,
                training_type='동원훈련Ⅰ형',
                training_round=1,
                attendance_status='참석',
                training_hours=8,
            ),
            Education(
                person_id='review-overdue',
                education_year=1,
                training_year=date.today().year,
                scheduled_date=date.today() - timedelta(days=30),
                training_type='동원훈련Ⅱ형',
                training_round=1,
                attendance_status='scheduled',
                training_hours=0,
            ),
        ])
        db.commit()

        review = list_training_review_targets(db)
        prosecution = list_prosecution_targets(db)

        assert {row['military_number'] for row in review} == {
            'review-outstanding', 'review-overdue', 'review-no-record',
        }
        assert all(row['military_number'] not in {
            'review-outstanding', 'review-overdue', 'review-no-record',
        } for row in prosecution)
        overdue = next(row for row in review if row['military_number'] == 'review-overdue')
        assert any(item['reason'] == 'overdue_result_not_entered' for item in overdue['review_rows'])


def test_no_show_without_confirmer_metadata_stays_in_review_not_prosecution():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        person = Person(
            military_number='unconfirmed-no-show', name='확인자 미등록', branch='육군', rank='병장',
            service_year=3, position='소총수', mobilization_status='동원지정', status='active',
        )
        db.add(person)
        db.add(Education(
            person_id=person.military_number,
            education_year=3,
            training_year=date.today().year,
            training_type='동원훈련Ⅰ형',
            training_round=1,
            attendance_status='무단불참',
            training_hours=0,
        ))
        db.commit()

        progress = all_training_progress(db, person)[3]
        review = list_training_review_targets(db)

        assert progress['absence_recorded'] is False
        assert progress['prosecution_risk'] is False
        assert any('확인자 정보 누락' in hint for hint in progress['review_hints'])
        person_review = next(row for row in review if row['military_number'] == person.military_number)
        assert any(row['reason'] == 'confirming_user_metadata_missing' for row in person_review['review_rows'])
        assert all(row['military_number'] != person.military_number for row in list_prosecution_targets(db))


def test_training_review_hours_do_not_double_count_carryover():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Person(
            military_number='carryover-review', name='이월 검토', branch='육군', rank='병장',
            service_year=2, position='소총수', mobilization_status='동원미지정', status='active',
        ))
        db.commit()

        target = list_training_review_targets(db)[0]

        assert target['review_years'] == [1, 2]
        assert target['remaining_hours'] == 64
