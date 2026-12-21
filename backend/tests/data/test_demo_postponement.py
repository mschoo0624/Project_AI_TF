"""Recorded PDF examples start pending and preserve subsequent operator decisions."""

import hashlib
import json
from copy import deepcopy
from datetime import date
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
from user.app.seeds.demo_personnel import APPLICATION_PEOPLE, profile
from user.app.services.training_recalculation import _today_korea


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


def payload(engine, submission_id=example.SUBMISSION_ID):
    with engine.connect() as connection:
        return json.loads(connection.execute(text('SELECT payload FROM submissions WHERE id=:id'),
                                             {'id': submission_id}).scalar_one())


def recorded_upload(engine, *, status='pending', military_number='', review_checks=None,
                    seed=example.ILLNESS):
    from classifier_agent.extraction import selected_fields

    fixture = json.loads(seed.fixture_path.read_text(encoding='utf-8'))
    application, _ = selected_fields(seed.application_type)
    submission_id = 'qwen_' + 'a' * 32
    item = {
        'id': submission_id, 'filename': fixture['filename'],
        'saved_path': f'/submissions/{submission_id}/pdf',
        'application_type': fixture['application_type'], 'applicant_name': fixture['applicant_name'],
        'reason_category': application['label'],
        'military_number': military_number, 'extraction': fixture['extraction'],
        'analysis_state': 'completed', 'status': status, 'context': {},
        'review_checks': review_checks or {}, 'review_revision': 3,
        'created_at': fixture['provenance']['submitted_at'],
        'analysis_completed_at': fixture['provenance']['analysis_completed_at'],
        'note': '기존 제출 의견', 'decided_at': None,
    }
    with engine.begin() as connection:
        connection.execute(text('INSERT INTO submissions (id, payload) VALUES (:id, :payload)'),
                           {'id': submission_id, 'payload': json.dumps(item, ensure_ascii=False)})
    return item


def assert_empty_example(engine):
    with Session(engine) as db:
        assert db.get(Person, example.PERSON_ID) is None
        assert not db.scalars(select(Postponement)).all()
        assert db.execute(text('SELECT id FROM submissions')).scalars().all() == ['qwen_existing']


def test_seed_connects_pdf_to_pending_application_with_explicit_demo_career(store):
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
        assert person.name == '홍길동' and person.branch == '육군' and person.is_test_data
        for field, value in profile(example.PERSON_ID, _today_korea()).items():
            assert getattr(person, field) == value
        for field in ('unit', 'specialty', 'position',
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


def test_init_reuses_matching_uploaded_pdf_and_connects_person_instead_of_adding_submission(store):
    engine, folder = store
    uploaded = recorded_upload(engine, review_checks={'identity': True, 'issuer': True})

    result = install(store)

    assert result['created'] is False
    assert result['submission_id'] == uploaded['id']
    item = payload(engine, uploaded['id'])
    assert item['status'] == 'pending' and item['analysis_state'] == 'completed'
    assert item['military_number'] == example.PERSON_ID
    assert item['context']['applicant_name']['value'] == '홍길동'
    assert item['context']['applicant_service_number']['value'] == example.PERSON_ID
    assert item['review_checks'] == {}
    assert item['review_revision'] == uploaded['review_revision'] + 1
    assert item['extraction'] == uploaded['extraction'] and item['note'] == uploaded['note']
    assert (folder / (uploaded['id'] + '.pdf')).read_bytes() == example.SOURCE_PDF.read_bytes()
    with Session(engine) as db:
        assert db.get(Person, example.PERSON_ID).name == '홍길동'
        assert db.execute(text('SELECT COUNT(*) FROM submissions WHERE id=:id'),
                          {'id': example.SUBMISSION_ID}).scalar_one() == 0
        application = db.scalar(select(Postponement))
        assert application.classifier_submission_id == uploaded['id']
        assert application.person_id == example.PERSON_ID and application.status == 'pending'
        assert len(db.scalars(select(Person).where(Person.name == '홍길동')).all()) == 1
        assert not db.execute(text('PRAGMA foreign_key_check')).all()
    assert install(store)['submission_id'] == uploaded['id']
    assert payload(engine, uploaded['id']) == item
    with Session(engine) as db:
        assert len(db.scalars(select(Postponement)).all()) == 1


def test_pending_seed_repairs_missing_person_and_application_without_resetting_review(store):
    engine, _ = store
    install(store)
    item = payload(engine)
    item.update(review_checks={'issuer': True}, review_revision=7, note='담당자가 입력한 검토')
    with Session(engine) as db, db.begin():
        db.execute(text('DELETE FROM postponement WHERE classifier_submission_id=:id'),
                   {'id': example.SUBMISSION_ID})
        db.execute(text('DELETE FROM person WHERE military_number=:id'), {'id': example.PERSON_ID})
        db.execute(text('UPDATE submissions SET payload=:payload WHERE id=:id'),
                   {'id': example.SUBMISSION_ID, 'payload': json.dumps(item, ensure_ascii=False)})

    assert install(store)['created'] is False

    assert payload(engine) == item
    with Session(engine) as db:
        assert db.get(Person, example.PERSON_ID).name == '홍길동'
        application = db.scalar(select(Postponement))
        assert application.person_id == example.PERSON_ID
        assert application.classifier_submission_id == example.SUBMISSION_ID
        assert application.status == 'pending'


def test_matching_document_with_explicit_existing_person_keeps_that_identity(store):
    engine, _ = store
    with Session(engine) as db, db.begin():
        db.add(Person(military_number='existing-hong', name='홍길동', is_test_data=False))
    uploaded = recorded_upload(engine, military_number='existing-hong')

    assert install(store)['submission_id'] == uploaded['id']

    assert payload(engine, uploaded['id'])['military_number'] == 'existing-hong'
    with Session(engine) as db:
        assert db.get(Person, example.PERSON_ID) is None
        assert db.get(Person, 'existing-hong').is_test_data is False
        application = db.scalar(select(Postponement))
        assert application.person_id == 'existing-hong'
        assert application.classifier_submission_id == uploaded['id']


def test_existing_uploaded_pdf_mismatch_rolls_back_new_identity_and_linkage(store):
    engine, folder = store
    uploaded = recorded_upload(engine)
    folder.mkdir()
    original = folder / (uploaded['id'] + '.pdf')
    original.write_bytes(b'different original')

    with pytest.raises(ValueError, match='추출 자료와 다릅니다'):
        install(store)

    assert original.read_bytes() == b'different original'
    assert payload(engine, uploaded['id']) == uploaded
    with Session(engine) as db:
        assert db.get(Person, example.PERSON_ID) is None
        assert not db.scalars(select(Postponement)).all()


def test_init_does_not_reopen_a_matching_completed_submission(store):
    engine, _ = store
    uploaded = recorded_upload(engine, status='declined')
    uploaded.update(decided_at='2026-12-11T01:00:00+00:00',
                    decision_history=[{'action': 'decision', 'after': {'status': 'declined'}}])
    with engine.begin() as connection:
        connection.execute(text('UPDATE submissions SET payload=:payload WHERE id=:id'),
                           {'id': uploaded['id'], 'payload': json.dumps(uploaded, ensure_ascii=False)})

    assert install(store)['submission_id'] == uploaded['id']

    current = payload(engine, uploaded['id'])
    for key in ('status', 'decided_at', 'decision_history', 'note'):
        assert current[key] == uploaded[key]
    with Session(engine) as db:
        assert db.execute(text('SELECT COUNT(*) FROM submissions WHERE id=:id'),
                          {'id': example.SUBMISSION_ID}).scalar_one() == 0
        assert not db.scalars(select(Postponement).where(Postponement.status == 'pending')).all()
    assert install(store)['created'] is False
    assert payload(engine, uploaded['id']) == current


@pytest.mark.parametrize('mismatch', ['hash', 'application_type', 'applicant_name'])
def test_only_the_same_pdf_and_application_identity_can_be_reused(store, mismatch):
    engine, _ = store
    uploaded = recorded_upload(engine)
    if mismatch == 'hash':
        uploaded['extraction']['document_id'] = '0' * 64
    elif mismatch == 'application_type':
        uploaded['application_type'] = 'postponement.exam'
    else:
        uploaded['applicant_name'] = '다른 신청자'
    with engine.begin() as connection:
        connection.execute(text('UPDATE submissions SET payload=:payload WHERE id=:id'),
                           {'id': uploaded['id'], 'payload': json.dumps(uploaded, ensure_ascii=False)})

    assert install(store)['created'] is True

    assert payload(engine, uploaded['id']) == uploaded
    assert payload(engine)['military_number'] == example.PERSON_ID


def test_legacy_initialization_keeps_demo_career_and_unknown_position(store, monkeypatch):
    engine, _ = store
    install(store)
    monkeypatch.setattr(database, 'engine', engine)
    database.init_db()
    install(store)
    with Session(engine) as db:
        person = db.get(Person, example.PERSON_ID)
        assert person.service_year == _today_korea().year - 2022
        assert person.position is None and person.branch == '육군'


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
            assert person['name'] == '홍길동' and person['service_year'] == _today_korea().year - 2022
            assert person['position'] is None and person['mobilization_status'] is None
            assert '연차 미등록' not in person['operational_statuses']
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
    with pytest.raises(ValueError, match='기존 예시'):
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


def test_shared_seed_registers_each_document_once_and_preserves_later_decisions(store):
    engine, folder = store
    first = example.seed_demo_applications(engine, pdf_dir=folder)
    assert set(first) == {
        'postponement.illness', 'postponement.exam', 'statutory.police', 'statutory.firefighter',
        'policy.basic_livelihood', 'policy.school_teacher', 'policy.long_illness', 'postponement.family_event',
    }
    assert all(result['created'] for result in first.values())
    assert {seed.source_pdf for seed in example.EXAMPLES} == set(example.SOURCE_PDF.parent.glob('*.pdf'))
    for seed in example.EXAMPLES:
        item = payload(engine, seed.submission_id)
        fixture = json.loads(seed.fixture_path.read_text(encoding='utf-8'))
        assert item['applicant_name'] == seed.applicant_name
        assert item['application_type'] == seed.application_type
        assert item['military_number'] == seed.person_id
        assert item['received_on'] == {'홍길동': '2026-12-10', '홍진호': '2026-12-11'}.get(
            seed.applicant_name, '2026-12-14')
        assert item['created_at'] == fixture['provenance']['submitted_at']
        assert item['extraction'] == fixture['extraction']
        assert item['status'] == 'pending' and item['analysis_state'] == 'completed'
        assert item['review_checks'] == {} and item['decided_at'] is None
        assert set(item['context']) == {'applicant_name', 'applicant_service_number'}
        assert hashlib.sha256((folder / f'{seed.submission_id}.pdf').read_bytes()).hexdigest() == fixture['document_sha256']

    exam = payload(engine, example.EXAM.submission_id)
    exam.update(status='declined', review_revision=8, note='담당자가 확인한 반려 사유',
                decided_at='2026-12-11T00:00:00+00:00')
    with Session(engine) as db, db.begin():
        db.execute(text('UPDATE submissions SET payload=:payload WHERE id=:id'),
                   {'id': exam['id'], 'payload': json.dumps(exam, ensure_ascii=False)})
        application = db.scalar(select(Postponement).where(
            Postponement.classifier_submission_id == exam['id']))
        application.status = 'declined'
    second = example.seed_demo_applications(engine, pdf_dir=folder)
    assert all(not result['created'] for result in second.values())
    assert payload(engine, exam['id']) == exam
    assert payload(engine)['status'] == 'pending'
    with Session(engine) as db:
        assert len(db.scalars(select(Person)).all()) == len(first)
        for _, number, name, enlisted, discharged in APPLICATION_PEOPLE:
            person = db.get(Person, number)
            assert person.name == name and number[:2] == enlisted[2:4]
            assert date.fromisoformat(enlisted) < person.discharge_date == date.fromisoformat(discharged)
            assert person.service_year == _today_korea().year - person.discharge_date.year
            assert person.branch == '육군' and person.rank == '병장'
        applications = db.scalars(select(Postponement)).all()
        assert len(applications) == len(first)
        assert {row.category for row in applications if row.type == 'delay'} == {
            'postponement.illness', 'postponement.exam', 'postponement.family_event'}
        assert {row.category for row in applications if row.type == 'hold'} == {
            'statutory.police', 'statutory.firefighter', 'policy.basic_livelihood',
            'policy.school_teacher', 'policy.long_illness'}
        assert {item.person_id for item in applications} == {seed.person_id for seed in example.EXAMPLES}
        assert db.scalar(text('SELECT COUNT(*) FROM submissions')) == len(first) + 1
        assert not db.execute(text('PRAGMA foreign_key_check')).all()


def test_matching_exam_upload_is_reused_without_changing_illness_application(store):
    engine, folder = store
    install(store)
    illness = payload(engine)
    uploaded = recorded_upload(engine, seed=example.EXAM)
    result = example.seed_demo_applications(engine, pdf_dir=folder)
    assert result['postponement.exam']['submission_id'] == uploaded['id']
    exam = payload(engine, uploaded['id'])
    assert exam['military_number'] == example.EXAM.person_id
    assert exam['example_seed'] == example.EXAM.key
    assert exam['context']['applicant_name']['value'] == '홍진호'
    assert payload(engine) == illness
    with Session(engine) as db:
        assert db.scalar(text('SELECT COUNT(*) FROM submissions WHERE id=:id'),
                         {'id': example.EXAM.submission_id}) == 0
        person = db.get(Person, example.EXAM.person_id)
        assert person.name == '홍진호' and person.service_year == _today_korea().year - 2023
        application = db.scalar(select(Postponement).where(
            Postponement.classifier_submission_id == uploaded['id']))
        assert application.person_id == example.EXAM.person_id
        assert application.category == 'postponement.exam' and application.status == 'pending'


@pytest.fixture
def revised_example(store, tmp_path, monkeypatch):
    """Synthetic source revisions exercise seeding, without a model or PDF parser."""
    source = tmp_path / 'revised-example.pdf'
    original_bytes, revised_bytes = b'original example PDF', b'revised example PDF'
    original_digest = hashlib.sha256(original_bytes).hexdigest()
    revised_digest = hashlib.sha256(revised_bytes).hexdigest()
    original = json.loads(example.FIXTURE_PATH.read_text(encoding='utf-8'))
    original = json.loads(json.dumps(original).replace(original['document_sha256'], original_digest))
    current = {'fixture': original}
    monkeypatch.setattr(example, '_fixture', lambda _: deepcopy(current['fixture']))
    source.write_bytes(original_bytes)
    install(store, source_pdf=source)
    revised = json.loads(json.dumps(original).replace(original_digest, revised_digest))
    revised['provenance'].update(replaces_document_sha256=[original_digest],
                                 submitted_at='2026-12-20T00:00:00+00:00',
                                 analysis_completed_at='2026-12-20T00:01:00+00:00')
    current['fixture'] = revised
    source.write_bytes(revised_bytes)
    return source, original_bytes, revised_bytes, revised


@pytest.mark.parametrize('stored_pdf', ['old', 'new', 'missing'])
def test_known_pending_example_revision_updates_once_and_keeps_user_values(store, revised_example, stored_pdf):
    engine, folder = store
    source, original_bytes, revised_bytes, revised = revised_example
    target = folder / f'{example.SUBMISSION_ID}.pdf'
    if stored_pdf == 'new':
        target.write_bytes(revised_bytes)
    elif stored_pdf == 'missing':
        target.unlink()
    before = payload(engine)
    before.update(note='담당자가 입력한 비고', review_checks={'identity': True}, review_revision=4)
    before['context']['documents_acceptable'] = {'value': True, 'source': '담당자 확인'}
    with Session(engine) as db, db.begin():
        application = db.scalar(select(Postponement))
        application.start_date, application.end_date = date(2027, 1, 3), date(2027, 1, 8)
        db.execute(text('UPDATE submissions SET payload=:payload WHERE id=:id'),
                   {'id': before['id'], 'payload': json.dumps(before, ensure_ascii=False)})
    result = install(store, source_pdf=source)
    after = payload(engine)
    assert result['updated'] is True and result['created'] is False
    assert after['created_at'] == before['created_at']
    assert after['note'] == before['note'] and after['context'] == before['context']
    assert after['review_checks'] == {} and after['review_revision'] == 5
    assert after['extraction'] == revised['extraction']
    assert after['analysis_completed_at'] == revised['provenance']['analysis_completed_at']
    assert target.read_bytes() == revised_bytes
    with Session(engine) as db:
        application = db.scalar(select(Postponement))
        assert (application.start_date, application.end_date) == (date(2027, 1, 3), date(2027, 1, 8))
        assert application.status == 'pending'
    assert install(store, source_pdf=source)['updated'] is False
    assert payload(engine) == after


@pytest.mark.parametrize('status', ['approved', 'declined', 'revoked'])
def test_fixture_revision_does_not_replace_completed_decision_or_original(store, revised_example, status):
    engine, folder = store
    source, original_bytes, _, _ = revised_example
    before = payload(engine)
    before['status'] = status
    with engine.begin() as connection:
        connection.execute(text('UPDATE submissions SET payload=:payload WHERE id=:id'),
                           {'id': before['id'], 'payload': json.dumps(before, ensure_ascii=False)})
    install(store, source_pdf=source)
    assert payload(engine) == before
    assert (folder / f'{example.SUBMISSION_ID}.pdf').read_bytes() == original_bytes


def test_unknown_source_revision_is_not_silently_replaced(store, revised_example, monkeypatch):
    engine, folder = store
    source, original_bytes, _, revised = revised_example
    revised['provenance']['replaces_document_sha256'] = ['not-the-stored-document']
    monkeypatch.setattr(example, '_fixture', lambda _: deepcopy(revised))
    before = payload(engine)
    assert install(store, source_pdf=source)['updated'] is False
    assert payload(engine) == before
    assert (folder / f'{example.SUBMISSION_ID}.pdf').read_bytes() == original_bytes


def test_source_revision_database_failure_restores_original_pdf_and_payload(store, revised_example):
    engine, folder = store
    source, original_bytes, _, _ = revised_example
    before = payload(engine)

    def reject_update(_connection, _cursor, statement, _parameters, _context, _many):
        if statement.startswith('UPDATE submissions'):
            raise RuntimeError('simulated update failure')

    event.listen(engine, 'before_cursor_execute', reject_update)
    try:
        with pytest.raises(RuntimeError, match='simulated update'):
            install(store, source_pdf=source)
    finally:
        event.remove(engine, 'before_cursor_execute', reject_update)
    assert payload(engine) == before
    assert (folder / f'{example.SUBMISSION_ID}.pdf').read_bytes() == original_bytes
    assert not list(folder.glob('*.tmp'))
