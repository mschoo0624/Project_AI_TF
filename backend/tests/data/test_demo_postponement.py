"""The illness example is a pending application, not an automatic approval."""

import hashlib
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session

from classifier_agent.submissions import SCHEMA
from user.app import database, models  # noqa: F401
from user.app.database import Base
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.schemas.person import PersonCreate, PersonRead
from user.app.seeds import demo_postponement as example


@pytest.fixture
def store(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "seed.sqlite3"}')

    @event.listens_for(engine, 'connect')
    def foreign_keys(connection, _):
        connection.execute('PRAGMA foreign_keys=ON')

    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text(SCHEMA))
        connection.execute(text('INSERT INTO submissions (id, payload) VALUES (:id, :payload)'), {
            'id': 'qwen_existing', 'payload': '{"status":"declined","applicant_name":"다른 기록"}',
        })
    yield engine, tmp_path / 'pdfs'
    engine.dispose()


def install(store, **kwargs):
    engine, folder = store
    return example.seed_demo_illness_application(engine, pdf_dir=folder, **kwargs)


def payload(engine):
    with engine.connect() as connection:
        return json.loads(connection.execute(text('SELECT payload FROM submissions WHERE id=:id'),
                                             {'id': example.SUBMISSION_ID}).scalar_one())


def assert_empty_example(engine):
    with Session(engine) as db:
        assert db.get(Person, example.PERSON_ID) is None
        assert not db.scalars(select(Postponement)).all()
        assert db.execute(text('SELECT id FROM submissions')).scalars().all() == ['qwen_existing']


def test_seed_connects_real_pdf_extraction_to_pending_application_without_unknown_facts(store):
    engine, folder = store
    assert install(store)['created'] is True
    item = payload(engine)
    fixture = json.loads(example.FIXTURE_PATH.read_text(encoding='utf-8'))
    assert hashlib.sha256((folder / (example.SUBMISSION_ID + '.pdf')).read_bytes()).hexdigest() == fixture['document_sha256']
    assert item['extraction'] == fixture['extraction']
    assert item['extraction']['consistency_issues']
    assert item['status'] == 'pending' and item['analysis_state'] == 'completed'
    assert item['review_checks'] == {} and item['decided_at'] is None
    assert item['military_number'] == example.PERSON_ID and item['applicant_name'] == '홍길동'
    assert item['verification']['automatic_approval'] is False
    assert item['verification']['application_type'] == 'postponement.illness'
    assert item['context']['applicant_service_number']['value'] == example.PERSON_ID
    with Session(engine) as db:
        person = db.get(Person, example.PERSON_ID)
        assert person.name == '홍길동' and person.branch == '' and person.is_test_data
        for field in ('rank', 'unit', 'specialty', 'service_year', 'discharge_date', 'position',
                      'mobilization_status', 'squad_id', 'address', 'assembly_time', 'response_time'):
            assert getattr(person, field) is None
        application = db.scalar(select(Postponement))
        assert (application.person_id, application.type, application.category, application.status) == (
            example.PERSON_ID, 'delay', 'postponement.illness', 'pending')
        assert application.classifier_submission_id == example.SUBMISSION_ID
        assert application.source_file == '홍길동.pdf'
        assert application.start_date is None and application.end_date is None
        assert application.training_year is None and application.education_record_id is None
        assert application.approved_at is None and application.decided_by is None
        assert not db.execute(text('PRAGMA foreign_key_check')).all()
        assert db.execute(text('SELECT payload FROM submissions WHERE id="qwen_existing"')).scalar_one() == '{"status":"declined","applicant_name":"다른 기록"}'


def test_repeated_seed_preserves_review_decisions_and_user_changes(store):
    engine, folder = store
    install(store)
    item = payload(engine)
    item.update(status='approved', review_checks={'identity': True}, note='사용자가 확인한 비고',
                review_revision=9, approved_at='2026-12-11T00:00:00+00:00')
    encoded = json.dumps(item, ensure_ascii=False)
    with Session(engine) as db, db.begin():
        db.get(Person, example.PERSON_ID).position = '사용자 입력 직책'
        application = db.scalar(select(Postponement))
        application.status = 'approved'
        application.decided_by = '담당자'
        db.execute(text('UPDATE submissions SET payload=:payload WHERE id=:id'),
                   {'id': example.SUBMISSION_ID, 'payload': encoded})
    before_pdf = (folder / (example.SUBMISSION_ID + '.pdf')).read_bytes()
    assert install(store, source_pdf=Path('source-no-longer-needed.pdf'))['created'] is False
    with Session(engine) as db:
        assert db.get(Person, example.PERSON_ID).position == '사용자 입력 직책'
        assert db.scalar(select(Postponement)).status == 'approved'
        assert db.execute(text('SELECT payload FROM submissions WHERE id=:id'),
                          {'id': example.SUBMISSION_ID}).scalar_one() == encoded
    assert (folder / (example.SUBMISSION_ID + '.pdf')).read_bytes() == before_pdf


def test_legacy_initialization_keeps_intentionally_unknown_example_details(store, monkeypatch):
    engine, _ = store
    install(store)
    monkeypatch.setattr(database, 'engine', engine)
    database.init_db()
    install(store)
    with Session(engine) as db:
        person = db.get(Person, example.PERSON_ID)
        assert person.service_year is None and person.position is None and person.branch == ''


def test_seed_is_visible_as_completed_pending_review_with_pdf_evidence(store, monkeypatch):
    from classifier_agent import API, submissions
    from user.app.api.reservists import persons_router
    from user.app.api.postponements import router as postponements_router
    from user.app.services.auth import require_viewer

    engine, folder = store
    install(store)
    monkeypatch.setenv('CLASSIFIER_DB_PATH', engine.url.database)
    monkeypatch.setattr(submissions, 'root', lambda: folder)
    app = FastAPI()
    app.include_router(persons_router)
    app.include_router(postponements_router)
    app.include_router(API.router, prefix='/classifier-api')

    def session():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[database.get_db] = session
    app.dependency_overrides[require_viewer] = lambda: object()
    with TestClient(app) as client:
        for route in ('/persons', '/persons/roster'):
            response = client.get(route)
            assert response.status_code == 200, response.text
            person = next(row for row in response.json() if row['military_number'] == example.PERSON_ID)
            assert person['name'] == '홍길동' and person['service_year'] is None
            assert person['position'] is None and person['mobilization_status'] is None
            assert '연차 미등록' in person['operational_statuses']
        base = f'/classifier-api/submissions/{example.SUBMISSION_ID}'
        response = client.get(base)
        assert response.status_code == 200, response.text
        item = response.json()
        assert item['review_items'] and all(not item['review_checks'].get(row['id']) for row in item['review_items'])
        assert item['extraction']['fields']['subject_name']['value'] == '홍길동'
        assert item['extraction']['fields']['subject_name']['evidence']
        rows = client.get('/classifier-api/submissions?summary=true').json()
        summary = next(row for row in rows if row['id'] == example.SUBMISSION_ID)
        assert summary['analysis_state'] == 'completed' and summary['status'] == 'pending'
        assert summary['approved_at'] is None and summary['decided_at'] is None
        comparison = client.get(f'/postponements/submissions/{example.SUBMISSION_ID}/review-context').json()
        assert comparison['person']['name'] == '홍길동'
        assert comparison['trainings'] == []
        assert comparison['application']['status'] == 'pending'
        assert comparison['application']['start_date'] is None and comparison['application']['end_date'] is None
        assert client.get(base + '/pdf').content == example.SOURCE_PDF.read_bytes()


@pytest.mark.parametrize('invalid', [
    {'service_year': None}, {'position': None}, {'mobilization_status': None},
    {'mobilization_status': '미확인'},
])
def test_reading_missing_information_does_not_relax_person_creation_validation(invalid):
    values = {'military_number': 'test-person', 'name': '검증 인원', 'branch': '육군',
              'service_year': 1, 'position': '행정병', 'mobilization_status': '동원미지정', **invalid}
    read = PersonRead.model_validate(values)
    for key, expected in invalid.items():
        assert getattr(read, key) == expected
    with pytest.raises(ValidationError):
        PersonCreate.model_validate(values)


def test_existing_same_name_is_not_automatically_claimed_as_the_fixture(store):
    engine, folder = store
    with Session(engine) as db, db.begin():
        db.add(Person(military_number='existing-hong', name='홍길동', is_test_data=False))
    with pytest.raises(ValueError, match='기존 인원'):
        install(store)
    with Session(engine) as db:
        assert db.get(Person, 'existing-hong').is_test_data is False
        assert db.get(Person, example.PERSON_ID) is None
        assert not db.scalars(select(Postponement)).all()
    assert not (folder / (example.SUBMISSION_ID + '.pdf')).exists()


def test_pdf_mismatch_rolls_back_person_and_application(store, tmp_path):
    engine, folder = store
    wrong = tmp_path / 'wrong.pdf'
    wrong.write_bytes(b'not the analyzed document')
    with pytest.raises(ValueError, match='추출 자료와 다릅니다'):
        install(store, source_pdf=wrong)
    assert_empty_example(engine)
    assert not (folder / (example.SUBMISSION_ID + '.pdf')).exists()


def test_existing_pdf_is_never_replaced_on_collision(store):
    engine, folder = store
    folder.mkdir()
    original = folder / (example.SUBMISSION_ID + '.pdf')
    original.write_bytes(b'existing other PDF')
    with pytest.raises(ValueError, match='기존 홍길동'):
        install(store)
    assert original.read_bytes() == b'existing other PDF'
    assert_empty_example(engine)


@pytest.mark.parametrize('collision', ['person', 'submission'])
def test_reserved_id_collision_preserves_existing_rows(store, collision):
    engine, folder = store
    with Session(engine) as db, db.begin():
        if collision == 'person':
            db.add(Person(military_number=example.PERSON_ID, name='다른 사람', is_test_data=False))
        else:
            db.execute(text('INSERT INTO submissions (id, payload) VALUES (:id, :payload)'),
                       {'id': example.SUBMISSION_ID, 'payload': '{"status":"declined"}'})
    with pytest.raises(ValueError, match='다른'):
        install(store)
    assert not (folder / (example.SUBMISSION_ID + '.pdf')).exists()
    with Session(engine) as db:
        assert not db.scalars(select(Postponement)).all()
        if collision == 'person':
            assert db.get(Person, example.PERSON_ID).name == '다른 사람'
        else:
            assert db.get(Person, example.PERSON_ID) is None
            assert payload(engine) == {'status': 'declined'}


def test_database_failure_removes_only_new_file_and_rolls_back(store):
    engine, folder = store

    def reject_application(_connection, _cursor, statement, _parameters, _context, _many):
        if statement.startswith('INSERT INTO postponement'):
            raise RuntimeError('simulated application failure')

    event.listen(engine, 'before_cursor_execute', reject_application)
    try:
        with pytest.raises(RuntimeError, match='simulated'):
            install(store)
    finally:
        event.remove(engine, 'before_cursor_execute', reject_application)
    assert_empty_example(engine)
    assert not (folder / (example.SUBMISSION_ID + '.pdf')).exists()
    assert install(store)['created'] is True
