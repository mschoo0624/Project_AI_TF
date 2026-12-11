"""Install one pending illness application from a recorded, matching PDF extraction."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from user.app.models.person import Person
from user.app.models.postpoment import Postponement


BACKEND = Path(__file__).resolve().parents[3]
FIXTURE_PATH = BACKEND / 'demo_data' / 'illness_application.json'
SOURCE_PDF = BACKEND.parent / 'frontend' / 'public' / 'pdfs' / '홍길동.pdf'
SEED_KEY = 'hong-illness-application-v1'
PERSON_ID = 'DEMO-HONG-ILLNESS'
SUBMISSION_ID = 'qwen_' + uuid5(NAMESPACE_URL, 'aitf:' + SEED_KEY).hex


def _fixture() -> dict:
    # Build-only assets must not be read merely by importing the runtime code.
    item = json.loads(FIXTURE_PATH.read_text(encoding='utf-8'))
    extraction = item['extraction']
    if (item['schema_version'] != 1 or item['application_type'] != 'postponement.illness'
            or item['applicant_name'] != '홍길동'
            or extraction['application_type'] != item['application_type']
            or extraction['document_id'] != item['document_sha256']
            or extraction['fields']['subject_name'].get('value') != item['applicant_name']):
        raise ValueError('홍길동 연기 신청 예시의 추출 자료와 원본 정보를 확인하세요.')
    return item


def _ensure_pdf(destination: Path, source: Path, digest: str) -> bool:
    """Return whether this call created the file; never replace another original."""
    if destination.is_file():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise ValueError('기존 홍길동 예시 제출 원본이 추출 자료와 다릅니다.')
        return False
    payload = source.read_bytes()
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError('홍길동.pdf가 저장된 추출 자료와 다릅니다. 예시 분석 자료를 다시 준비하세요.')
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


def seed_demo_illness_application(
    bind: Engine, *, pdf_dir: Path | None = None, source_pdf: Path | None = None,
) -> dict[str, object]:
    """Seed once in a prepared schema, preserving later checks and decisions."""
    from classifier_agent.extraction import selected_fields
    from classifier_agent.verification import verify_application

    fixture = _fixture()
    destination = (Path(pdf_dir) if pdf_dir is not None else Path(os.getenv(
        'CLASSIFIER_DATA_DIR', str(BACKEND / 'classifier_agent' / 'data'),
    ))) / (SUBMISSION_ID + '.pdf')
    source = Path(source_pdf) if source_pdf is not None else SOURCE_PDF
    created_pdf = False
    try:
        with Session(bind) as db, db.begin():
            if bind.dialect.name == 'sqlite':
                db.execute(text('BEGIN IMMEDIATE'))
            existing = db.scalar(text('SELECT payload FROM submissions WHERE id=:id'), {'id': SUBMISSION_ID})
            if existing is not None:
                item = json.loads(existing)
                if item.get('example_seed') != SEED_KEY:
                    raise ValueError('홍길동 예시 제출 ID가 다른 기록에서 사용되고 있습니다.')
                # Reanalysis, an identity edit, or a final decision belongs to the user.
                created_pdf = _ensure_pdf(destination, source, item['extraction']['document_id'])
                return {'created': False, 'submission_id': SUBMISSION_ID, 'person_id': item.get('military_number')}

            person = db.get(Person, PERSON_ID)
            if person is not None and (person.name != fixture['applicant_name'] or not person.is_test_data):
                raise ValueError('홍길동 예시 인원 ID가 다른 인원에서 사용되고 있습니다.')
            if person is None:
                if db.scalar(select(Person.military_number).where(Person.name == fixture['applicant_name']).limit(1)):
                    raise ValueError('홍길동 이름의 기존 인원이 있습니다. 예시 인원과의 연결을 먼저 확인하세요.')
                person = Person(military_number=PERSON_ID, name=fixture['applicant_name'], branch='',
                                is_test_data=True, status='active')
                db.add(person)
                db.flush()
            if db.scalar(select(Postponement.id).where(Postponement.classifier_submission_id == SUBMISSION_ID)):
                raise ValueError('홍길동 예시 신청의 제출 기록이 누락되었습니다. 기존 신청을 확인하세요.')

            application, _ = selected_fields(fixture['application_type'])
            context = {
                'applicant_name': {'value': person.name, 'source': f'person:{PERSON_ID}'},
                'applicant_service_number': {'value': PERSON_ID, 'source': f'person:{PERSON_ID}'},
            }
            verification = verify_application([fixture['extraction']], context)
            item = {
                'id': SUBMISSION_ID, 'filename': fixture['filename'],
                'saved_path': f'/submissions/{SUBMISSION_ID}/pdf',
                'military_number': PERSON_ID, 'applicant_name': person.name,
                'application_type': fixture['application_type'], 'reason_category': application['label'],
                'extraction': fixture['extraction'], 'analysis_state': 'completed', 'analysis_error': None,
                'review_checks': {}, 'review_revision': 0, 'review_rules_version': verification['rules_version'],
                'verification': verification, 'context': context, 'status': 'pending', 'note': None,
                'confirmation_requested': False, 'decided_at': None,
                'created_at': fixture['provenance']['submitted_at'],
                'analysis_completed_at': fixture['provenance']['analysis_completed_at'],
                'example_seed': SEED_KEY,
            }
            created_pdf = _ensure_pdf(destination, source, fixture['document_sha256'])
            db.execute(text('INSERT INTO submissions (id, payload) VALUES (:id, :payload)'),
                       {'id': SUBMISSION_ID, 'payload': json.dumps(item, ensure_ascii=False)})
            db.add(Postponement(person_id=PERSON_ID, type='delay', reason=application['label'], status='pending',
                                category=fixture['application_type'], source_file=fixture['filename'],
                                classifier_submission_id=SUBMISSION_ID))
        return {'created': True, 'submission_id': SUBMISSION_ID, 'person_id': PERSON_ID}
    except Exception:
        if created_pdf:
            destination.unlink(missing_ok=True)
        raise
