"""Install pending example applications from recorded, matching PDF extractions."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.seeds.demo_personnel import profile


BACKEND = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class ApplicationExample:
    key: str
    person_id: str
    applicant_name: str
    application_type: str
    fixture_name: str

    @property
    def fixture_path(self) -> Path:
        return BACKEND / 'demo_data' / self.fixture_name

    @property
    def source_pdf(self) -> Path:
        return BACKEND.parent / 'frontend' / 'public' / 'pdfs' / '보류연기자예시' / f'{self.applicant_name}.pdf'

    @property
    def submission_id(self) -> str:
        return 'qwen_' + uuid5(NAMESPACE_URL, 'aitf:' + self.key).hex


ILLNESS = ApplicationExample('hong-illness-application-v1', '20-DEMO1001',
                             '홍길동', 'postponement.illness', 'illness_application.json')
EXAM = ApplicationExample('hong-jinho-exam-application-v1', '21-DEMO1002',
                          '홍진호', 'postponement.exam', 'exam_application.json')
EXAMPLES = (
    ILLNESS, EXAM,
    ApplicationExample('kang-police-v1', '17-DEMO1003', '강현우',
                       'statutory.police', 'police_application.json'),
    ApplicationExample('choi-firefighter-v1', '18-DEMO1004', '최도윤',
                       'statutory.firefighter', 'firefighter_application.json'),
    ApplicationExample('han-livelihood-v1', '18-DEMO1005', '한승민',
                       'policy.basic_livelihood', 'basic_livelihood_application.json'),
    ApplicationExample('yoon-teacher-v1', '17-DEMO1006', '윤지훈',
                       'policy.school_teacher', 'teacher_application.json'),
    ApplicationExample('seo-long-illness-v1', '16-DEMO1007', '서태경',
                       'policy.long_illness', 'long_illness_application.json'),
    ApplicationExample('park-parental-leave-v1', '18-DEMO1008', '박준서',
                       'postponement.family_event', 'parental_leave_application.json'),
)

# Existing callers that install only the illness example use the same definition.
FIXTURE_PATH = ILLNESS.fixture_path
SOURCE_PDF = ILLNESS.source_pdf
SEED_KEY = ILLNESS.key
PERSON_ID = ILLNESS.person_id
SUBMISSION_ID = ILLNESS.submission_id


def _fixture(example: ApplicationExample) -> dict:
    # Build-only assets must not be read merely by importing the runtime code.
    item = json.loads(example.fixture_path.read_text(encoding='utf-8'))
    extraction = item['extraction']
    if (item['schema_version'] != 1 or item['application_type'] != example.application_type
            or item['applicant_name'] != example.applicant_name
            or extraction['application_type'] != item['application_type']
            or extraction['document_id'] != item['document_sha256']
            or extraction['fields']['subject_name'].get('value') != item['applicant_name']):
        raise ValueError(f'{example.applicant_name} 신청 예시의 추출 자료와 원본 정보를 확인하세요.')
    return item


def _ensure_pdf(destination: Path, source: Path, digest: str) -> bool:
    """Return whether this call created the file; never replace another original."""
    if destination.is_file():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise ValueError('기존 예시 제출 원본이 추출 자료와 다릅니다.')
        return False
    payload = source.read_bytes()
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError(f'{source.name}가 저장된 추출 자료와 다릅니다. 예시 분석 자료를 다시 준비하세요.')
    destination.parent.mkdir(parents=True, exist_ok=True)
    opened = False
    try:
        with destination.open('xb') as stream:
            opened = True
            stream.write(payload)
    except FileExistsError:
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise ValueError('같은 제출 ID의 다른 PDF가 존재합니다.') from None
        return False
    except Exception:
        if opened:
            destination.unlink(missing_ok=True)
        raise
    return True


def _write_pdf(destination: Path, payload: bytes) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(dir=destination.parent, suffix='.pdf.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _upgrade_pdf(destination: Path, source: Path, old_digest: str,
                 new_digest: str) -> tuple[bool, bytes | None]:
    """Replace a declared previous example; retain bytes for transaction rollback."""
    if not destination.is_file():
        return _ensure_pdf(destination, source, new_digest), None
    original = destination.read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    if digest == new_digest:
        # Debug and demo databases can reference the same stored original.
        return False, None
    if digest != old_digest:
        raise ValueError('기존 예시 제출 원본이 추출 자료와 다릅니다.')
    payload = source.read_bytes()
    if hashlib.sha256(payload).hexdigest() != new_digest:
        raise ValueError(f'{source.name}가 저장된 추출 자료와 다릅니다. 예시 분석 자료를 다시 준비하세요.')
    _write_pdf(destination, payload)
    return False, original


def _can_upgrade(item: dict, fixture: dict, example: ApplicationExample) -> bool:
    previous = fixture['provenance'].get('replaces_document_sha256', [])
    return (isinstance(previous, list) and item.get('status') == 'pending'
            and item.get('analysis_state') == 'completed'
            and item.get('example_seed') == example.key
            and item.get('application_type') == example.application_type
            and item.get('applicant_name') == example.applicant_name
            and item['extraction']['document_id'] != fixture['document_sha256']
            and item['extraction']['document_id'] in previous)


def _existing_submission(db: Session, fixture: dict, example: ApplicationExample) -> dict | None:
    existing = db.scalar(text('SELECT payload FROM submissions WHERE id=:id'), {'id': example.submission_id})
    if existing is not None:
        item = json.loads(existing)
        if item.get('example_seed') != example.key:
            raise ValueError(f'{example.applicant_name} 예시 제출 ID가 다른 기록에서 사용되고 있습니다.')
        return item

    matches = []
    for encoded in db.execute(text('SELECT payload FROM submissions')).scalars():
        item = json.loads(encoded)
        if (item.get('example_seed') == example.key or (
                item.get('application_type') == fixture['application_type']
                and item.get('applicant_name') == fixture['applicant_name']
                and (item.get('extraction') or {}).get('document_id') == fixture['document_sha256'])):
            matches.append(item)
    # Reuse an already registered example, otherwise the latest matching pending
    # upload. Initializing the app never creates another copy of the same PDF.
    return max(matches, key=lambda item: (
        item.get('example_seed') == example.key, item.get('status') == 'pending',
        item.get('created_at') or '', item['id'],
    ), default=None)


def _person_for_submission(db: Session, fixture: dict, item: dict | None,
                           application: Postponement | None, example: ApplicationExample) -> Person:
    linked_id = (item or {}).get('military_number') or (application.person_id if application else None)
    if linked_id:
        linked = db.get(Person, linked_id)
        if linked is not None:
            return linked
        if linked_id != example.person_id:
            raise ValueError(f'{example.applicant_name} 제출에 연결된 인원을 찾을 수 없습니다. 대상자 연결을 확인하세요.')

    person = db.get(Person, example.person_id)
    if person is not None and (person.name != fixture['applicant_name'] or not person.is_test_data):
        raise ValueError(f'{example.applicant_name} 예시 인원 ID가 다른 인원에서 사용되고 있습니다.')
    if person is None:
        if db.scalar(select(Person.military_number).where(Person.name == fixture['applicant_name']).limit(1)):
            raise ValueError(f'{example.applicant_name} 이름의 기존 인원이 있습니다. 예시 인원과의 연결을 먼저 확인하세요.')
        from user.app.services.training_recalculation import _today_korea

        person = Person(military_number=example.person_id, name=fixture['applicant_name'],
                        is_test_data=True, status='active', **profile(example.person_id, _today_korea()))
        db.add(person)
        db.flush()
    return person


def _identity_context(person: Person) -> dict:
    return {
        'applicant_name': {'value': person.name, 'source': f'person:{person.military_number}'},
        'applicant_service_number': {'value': person.military_number, 'source': f'person:{person.military_number}'},
    }


def seed_demo_application(
    bind: Engine, example: ApplicationExample, *, pdf_dir: Path | None = None, source_pdf: Path | None = None,
) -> dict[str, object]:
    """Seed once in a prepared schema, preserving later checks and decisions."""
    from classifier_agent.extraction import selected_fields
    from classifier_agent.submissions import received_on, validate_receipt
    from classifier_agent.verification import verify_application

    fixture = _fixture(example)
    application_kind = 'delay' if example.application_type.startswith('postponement.') else 'hold'
    folder = Path(pdf_dir) if pdf_dir is not None else Path(os.getenv(
        'CLASSIFIER_DATA_DIR', str(BACKEND / 'classifier_agent' / 'data'),
    ))
    source = Path(source_pdf) if source_pdf is not None else example.source_pdf
    destination = None
    created_pdf = False
    replaced_pdf = None
    try:
        with Session(bind) as db, db.begin():
            if bind.dialect.name == 'sqlite':
                db.execute(text('BEGIN IMMEDIATE'))
            item = _existing_submission(db, fixture, example)
            if item is not None:
                from user.app.services.classifier_client import validate_submission_id

                validate_submission_id(item['id'])
                destination = folder / (item['id'] + '.pdf')
                upgrade = _can_upgrade(item, fixture, example)
                if upgrade:
                    created_pdf, replaced_pdf = _upgrade_pdf(
                        destination, source, item['extraction']['document_id'], fixture['document_sha256'])
                else:
                    created_pdf = _ensure_pdf(destination, source, item['extraction']['document_id'])
                # A final decision is not a request to reopen the application.
                if item.get('status') != 'pending':
                    return {'created': False, 'submission_id': item['id'], 'person_id': item.get('military_number')}
                before = json.dumps(item, ensure_ascii=False)
                if not item.get('received_on'):
                    item['received_on'] = received_on(item)
                existing_application = db.scalar(select(Postponement).where(
                    Postponement.classifier_submission_id == item['id']))
                person = _person_for_submission(db, fixture, item, existing_application, example)
                if existing_application is not None and (
                        existing_application.person_id != person.military_number
                        or existing_application.status != 'pending'):
                    raise ValueError(f'{example.applicant_name} 제출과 연결된 신청 정보가 일치하지 않습니다.')
                if upgrade:
                    item.update(extraction=fixture['extraction'], analysis_error=None,
                                analysis_completed_at=fixture['provenance']['analysis_completed_at'])
                if upgrade or item.get('military_number') != person.military_number:
                    context = {**item.get('context', {}), **_identity_context(person)}
                    verification = verify_application([item['extraction']], context)
                    item.update(military_number=person.military_number, applicant_name=person.name,
                                context=context, verification=verification,
                                review_checks={}, review_revision=item.get('review_revision', 0) + 1,
                                review_rules_version=verification['rules_version'])
                item['example_seed'] = example.key
                if existing_application is None:
                    db.add(Postponement(person_id=person.military_number, type=application_kind,
                                        reason=item['reason_category'], status='pending',
                                        category=item['application_type'], source_file=item['filename'],
                                        classifier_submission_id=item['id']))
                encoded = json.dumps(item, ensure_ascii=False)
                if encoded != before:
                    db.execute(text('UPDATE submissions SET payload=:payload WHERE id=:id'),
                               {'id': item['id'], 'payload': encoded})
                return {'created': False, 'updated': upgrade, 'submission_id': item['id'],
                        'person_id': person.military_number}

            person = _person_for_submission(db, fixture, None, None, example)
            submission_id = example.submission_id
            if db.scalar(select(Postponement.id).where(Postponement.classifier_submission_id == submission_id)):
                raise ValueError(f'{example.applicant_name} 예시 신청의 제출 기록이 누락되었습니다. 기존 신청을 확인하세요.')

            application, _ = selected_fields(fixture['application_type'])
            context = _identity_context(person)
            verification = verify_application([fixture['extraction']], context)
            item = {
                'id': submission_id, 'filename': fixture['filename'],
                'saved_path': f'/submissions/{submission_id}/pdf',
                'military_number': person.military_number, 'applicant_name': person.name,
                'application_type': fixture['application_type'], 'reason_category': application['label'],
                'extraction': fixture['extraction'], 'analysis_state': 'completed', 'analysis_error': None,
                'review_checks': {}, 'review_revision': 0, 'review_rules_version': verification['rules_version'],
                'verification': verification, 'context': context, 'status': 'pending', 'note': None,
                'confirmation_requested': False, 'decided_at': None,
                'created_at': fixture['provenance']['submitted_at'],
                'received_on': validate_receipt(fixture.get('received_on'), fixture['provenance']['submitted_at']),
                'analysis_completed_at': fixture['provenance']['analysis_completed_at'],
                'example_seed': example.key,
            }
            destination = folder / (submission_id + '.pdf')
            created_pdf = _ensure_pdf(destination, source, fixture['document_sha256'])
            db.execute(text('INSERT INTO submissions (id, payload) VALUES (:id, :payload)'),
                       {'id': submission_id, 'payload': json.dumps(item, ensure_ascii=False)})
            db.add(Postponement(person_id=person.military_number, type=application_kind, reason=application['label'], status='pending',
                                category=fixture['application_type'], source_file=fixture['filename'],
                                classifier_submission_id=submission_id))
        return {'created': True, 'submission_id': submission_id, 'person_id': example.person_id}
    except Exception:
        if replaced_pdf is not None:
            _write_pdf(destination, replaced_pdf)
        elif created_pdf:
            destination.unlink(missing_ok=True)
        raise


def seed_demo_illness_application(
    bind: Engine, *, pdf_dir: Path | None = None, source_pdf: Path | None = None,
) -> dict[str, object]:
    return seed_demo_application(bind, ILLNESS, pdf_dir=pdf_dir, source_pdf=source_pdf)


def seed_demo_applications(bind: Engine, *, pdf_dir: Path | None = None) -> dict[str, dict]:
    return {example.application_type: seed_demo_application(bind, example, pdf_dir=pdf_dir)
            for example in EXAMPLES}
