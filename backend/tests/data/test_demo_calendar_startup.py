"""Example calendar preparation is atomic, scoped, and skipped after its first run."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from user.app import models  # noqa: F401
from user.app.database import Base
from user.app.database_setup import prepare_database, seed_initial_examples
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.training_schedule import TrainingSchedule, TrainingSession
from user.app.seeds.demo_training_calendar import SEED_ACTION, prepare_demo_training_calendar


@pytest.fixture
def store(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "calendar.sqlite3"}')
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def add_example(engine):
    start = date(2026, 12, 9)
    with Session(engine) as db, db.begin():
        db.add(Person(military_number='TEST-0001', name='가상훈련1', branch='육군', rank='병장',
                      position='소총수', service_year=2, unit='검증동대',
                      mobilization_status='동원미지정', is_test_data=True))
        schedule = TrainingSchedule(
            title='가상 편성완료 1', training_type='동원훈련Ⅱ형', training_round=1, service_year=2,
            sessions=[TrainingSession(day_number=n + 1, session_date=start + timedelta(days=n),
                                      credited_hours=8) for n in range(4)],
        )
        db.add(schedule)
        db.flush()
        db.add(Education(person_id='TEST-0001', education_year=2, training_year=2026,
                         scheduled_date=start, schedule=schedule, training_type='동원훈련Ⅱ형',
                         training_round=1, attendance_status='무단불참', training_hours=0,
                         notes='가상 테스트 자료'))
        manual = Education(person_id='TEST-0001', education_year=2, training_year=2026,
                           scheduled_date=date(2026, 2, 18), training_type='기본훈련',
                           attendance_status='scheduled', notes='사용자 추가 일정')
        db.add(manual)
        db.flush()
        return schedule.id, manual.id


def markers(engine):
    with engine.connect() as db:
        return db.execute(text('SELECT after_data FROM audit_log WHERE action=:action'),
                          {'action': SEED_ACTION}).scalars().all()


def test_calendar_preparation_preserves_manual_records_and_later_edits(store):
    schedule_id, manual_id = add_example(store)
    report = prepare_demo_training_calendar(store)
    assert report['applied'] is True and report['checked_education'] == 1
    assert json.loads(markers(store)[0])['checked_education'] == 1
    with Session(store) as db, db.begin():
        schedule = db.get(TrainingSchedule, schedule_id)
        assert [row.session_date.weekday() for row in schedule.sessions] == [0, 1, 2, 3]
        assert schedule.location == '가나다 예비군훈련장'
        manual = db.get(Education, manual_id)
        assert manual.scheduled_date == date(2026, 2, 18) and manual.schedule_id is None
        schedule.location = '담당자가 변경한 장소'

    assert prepare_demo_training_calendar(store) == {'applied': False, 'already_applied': True}
    assert len(markers(store)) == 1
    with Session(store) as db:
        assert db.get(TrainingSchedule, schedule_id).location == '담당자가 변경한 장소'


def test_empty_database_does_not_prevent_later_example_preparation(store):
    assert prepare_demo_training_calendar(store)['applied'] is False
    assert markers(store) == []
    add_example(store)
    assert prepare_demo_training_calendar(store)['applied'] is True
    assert len(markers(store)) == 1


def test_failed_preparation_rolls_back_changes_and_allows_retry(store, monkeypatch):
    import align_demo_training_dates

    schedule_id, _ = add_example(store)

    def fail(connection, *, strict_fixtures):
        assert strict_fixtures is True
        connection.execute('UPDATE training_schedule SET location=?', ('실패한 변경',))
        raise RuntimeError('calendar validation failed')

    with monkeypatch.context() as patch:
        patch.setattr(align_demo_training_dates, 'align_dates', fail)
        with pytest.raises(RuntimeError, match='calendar validation failed'):
            prepare_demo_training_calendar(store)
    assert markers(store) == []
    with Session(store) as db:
        assert db.get(TrainingSchedule, schedule_id).location is None
    assert prepare_demo_training_calendar(store)['applied'] is True


def test_simultaneous_preparations_only_apply_once(store):
    add_example(store)
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: prepare_demo_training_calendar(store), range(2)))
    assert sum(item['applied'] for item in results) == 1
    assert len(markers(store)) == 1


@pytest.mark.parametrize('entrypoint', ['development', 'build'])
def test_shared_example_preparation_aligns_calendar_before_application_seed(store, tmp_path, monkeypatch, entrypoint):
    from user.app.seeds import demo_postponement

    add_example(store)
    calls = []

    def application_seed(bind, *, pdf_dir):
        assert len(markers(bind)) == 1
        calls.append(pdf_dir)
        return {'created': False}

    monkeypatch.setattr(demo_postponement, 'seed_demo_illness_application', application_seed)
    folder = tmp_path / 'pdfs'
    if entrypoint == 'development':
        assert seed_initial_examples(store, classifier_data_dir=folder) == {'created': False}
    else:
        from pathlib import Path
        prepare_database(Path(store.url.database), classifier_data_dir=folder)
    assert calls == [folder]
    assert len(markers(store)) == 1
