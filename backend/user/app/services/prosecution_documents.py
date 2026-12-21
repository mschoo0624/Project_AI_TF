"""Persist complaint drafts without changing personnel or training state."""
from datetime import datetime, timezone
import hashlib
import json
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from user.app.models.person import Person
from user.app.models.prosecution_document import ProsecutionDocument
from user.app.models.prosecution_attachment import ProsecutionAttachment
from user.app.schemas.prosecution_document import FIELDS, DraftCreate, DraftUpdate
from user.app.services.prosecution_defaults import (
    SERVER_OWNED_FIELDS, UNIT_FIELDS, allocate_document_number, apply_document_defaults,
)
from user.app.services.prosecution_draft import draft_sources, repeat_status


def _encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stored_repeat(db: Session, row: ProsecutionDocument, fields: dict[str, str]) -> str:
    if fields.get('repeat_source') == 'manual':
        return fields.get('repeat', '')
    person_id = fields.get('military_number') if row.mode == 'manual' else row.person_id
    if not person_id or not person_id.strip():
        return ''
    value = fields.get('repeat')
    return value if value in {'first', 'repeat'} else repeat_status(db, person_id, exclude_id=row.id)


def _detail(db: Session, row: ProsecutionDocument) -> dict:
    snapshot = json.loads(row.training_snapshot_json)
    fields = {key: value for key, value in json.loads(row.fields_json).items() if key in FIELDS}
    fields['repeat'] = _stored_repeat(db, row, fields)
    fields.setdefault('repeat_source', '')
    fields.setdefault('repeat_note', '')
    return {
        'id': row.id, 'mode': row.mode, 'person_id': row.person_id, 'unit_code': row.unit_code,
        'fields': fields,
        'training_record_ids': [item['id'] for item in snapshot], 'training_snapshot': snapshot,
        'version': row.version, 'created_at': row.created_at, 'updated_at': row.updated_at,
    }


def _stored(db: Session, identifier: UUID, *, unit_code: str) -> ProsecutionDocument:
    row = db.get(ProsecutionDocument, str(identifier))
    if row is None or row.unit_code not in (None, unit_code):
        raise HTTPException(404, '저장된 고발장을 찾을 수 없습니다.')
    return row


def _check_identity(fields: dict[str, str], person_id: str) -> None:
    if fields['military_number'] != person_id:
        raise HTTPException(422, '고발장의 군번과 선택한 대상자가 다릅니다.')


def list_documents(db: Session, *, unit_code: str) -> list[dict]:
    doc = ProsecutionDocument
    rows = db.execute(select(
        doc.id, doc.mode, doc.person_id, doc.fields_json, doc.created_at, doc.updated_at, doc.version,
    ).where(or_(
        ProsecutionDocument.unit_code == unit_code, ProsecutionDocument.unit_code.is_(None),
    )).order_by(
        doc.updated_at.desc(), doc.id))
    result = []
    for row in rows:
        fields = json.loads(row.fields_json)
        result.append({
            'id': row.id, 'mode': row.mode, 'person_id': row.person_id, 'name': fields.get('name', ''),
            'military_number': fields.get('military_number', row.person_id or ''),
            'document_number': fields.get('number', ''), 'created_at': row.created_at,
            'updated_at': row.updated_at, 'version': row.version,
        })
    return result


def get_document(db: Session, identifier: UUID, *, unit_code: str) -> dict:
    return _detail(db, _stored(db, identifier, unit_code=unit_code))


def delete_document(db: Session, identifier: UUID, version: int, *, unit_code: str) -> dict:
    _stored(db, identifier, unit_code=unit_code)
    try:
        # Delete children explicitly for legacy SQLite connections without FK
        # enforcement. A stale parent version rolls the entire transaction back.
        db.execute(delete(ProsecutionAttachment).where(ProsecutionAttachment.document_id == str(identifier)))
        result = db.execute(delete(ProsecutionDocument).where(
            ProsecutionDocument.id == str(identifier), ProsecutionDocument.version == version,
        ))
        if result.rowcount != 1:
            raise HTTPException(409, '고발장 또는 첨부자료가 변경되었습니다. 새로고침 후 다시 확인하세요.')
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {'id': str(identifier), 'version': version, 'deleted': True}


def _existing_creation(db: Session, identifier: str, creation_hashes: set[str], unit_code: str,
                       mode: str) -> dict | None:
    existing = db.get(ProsecutionDocument, identifier)
    if existing is None:
        return None
    if (existing.creation_hash not in creation_hashes or existing.unit_code not in (None, unit_code)
            or existing.mode != mode):
        raise HTTPException(409, '동일한 저장 요청에 다른 내용이 있습니다. 저장된 문서를 다시 불러오세요.')
    return _detail(db, existing)


def create_document(db: Session, payload: DraftCreate, username: str, *, unit_code: str) -> dict:
    if not unit_code or not unit_code.strip():
        raise HTTPException(422, '계정에 부대코드가 등록되어 있지 않습니다.')
    identifier = str(payload.id)
    if payload.mode == 'linked':
        _check_identity(payload.fields, payload.person_id)
    requested_snapshot = sorted((item.model_dump() for item in payload.training_snapshot), key=lambda item: item['id'])
    creation_content = {
        'person_id': payload.person_id, 'fields': payload.fields,
        'training_record_ids': payload.training_record_ids,
        'training_snapshot': requested_snapshot,
    }
    # Keep linked hashes byte-for-byte compatible with saved requests. A manual
    # document has its own explicit mode and cannot be retried as a linked one.
    if payload.mode == 'manual':
        creation_content['mode'] = payload.mode
    # Older documents used the complete request hash. Keep exact legacy retries
    # readable while excluding server-owned values from all new request hashes.
    legacy_hash = hashlib.sha256(_encode(creation_content).encode('utf-8')).hexdigest()
    # Before unit settings existed, police remained a caller-owned field.
    creation_content['fields'] = {key: value for key, value in payload.fields.items()
                                  if key not in SERVER_OWNED_FIELDS or key in {'police', 'repeat'}}
    previous_hash = hashlib.sha256(_encode(creation_content).encode('utf-8')).hexdigest()
    # Unit defaults were server-owned before the repeat flag became automatic.
    creation_content['fields'] = {key: value for key, value in payload.fields.items()
                                  if key not in SERVER_OWNED_FIELDS or key == 'repeat'}
    unit_defaults_hash = hashlib.sha256(_encode(creation_content).encode('utf-8')).hexdigest()
    owned_fields = SERVER_OWNED_FIELDS - {'repeat'} if payload.fields.get('repeat_source') == 'manual' else SERVER_OWNED_FIELDS
    creation_content['fields'] = {key: value for key, value in payload.fields.items()
                                  if key not in owned_fields}
    creation_hash = hashlib.sha256(_encode(creation_content).encode('utf-8')).hexdigest()
    creation_hashes = {creation_hash} if payload.fields.get('repeat_source') == 'manual' else {
        creation_hash, unit_defaults_hash, previous_hash, legacy_hash,
    }
    # Older requests predate the optional notice and absence facts. Preserve
    # their committed retry hashes, but never discard explicitly supplied facts.
    added_facts = {'location', 'delivered_at', 'recipient', 'deliverer',
                   'absence_reason', 'postponement_approved'}
    old_snapshot = sorted((item.model_dump(exclude=added_facts - item.model_fields_set)
                           for item in payload.training_snapshot), key=lambda item: item['id'])
    if old_snapshot != requested_snapshot and payload.fields.get('repeat_source') != 'manual':
        for excluded in (set(), SERVER_OWNED_FIELDS - {'police', 'repeat'},
                         SERVER_OWNED_FIELDS - {'repeat'}, SERVER_OWNED_FIELDS):
            content = {**creation_content, 'training_snapshot': old_snapshot,
                       'fields': {key: value for key, value in payload.fields.items() if key not in excluded}}
            creation_hashes.add(hashlib.sha256(_encode(content).encode('utf-8')).hexdigest())
    # Empty newly introduced controls must not invalidate retries from older clients.
    controls = {'repeat_source', 'repeat_note'}
    if not any(payload.fields.get(key) for key in controls):
        for snapshot in (requested_snapshot, old_snapshot):
            for excluded in (set(), SERVER_OWNED_FIELDS - {'police', 'repeat'},
                             SERVER_OWNED_FIELDS - {'repeat'}, SERVER_OWNED_FIELDS):
                content = {**creation_content, 'training_snapshot': snapshot,
                           'fields': {key: value for key, value in payload.fields.items()
                                      if key not in excluded and key not in controls}}
                creation_hashes.add(hashlib.sha256(_encode(content).encode('utf-8')).hexdigest())
    # Retry committed requests before checking eligibility, which may have changed.
    if existing := _existing_creation(db, identifier, creation_hashes, unit_code, payload.mode):
        return existing
    current_snapshot = []
    if payload.mode == 'linked':
        person = db.get(Person, payload.person_id)
        if person is None:
            raise HTTPException(404, '대상자를 찾을 수 없습니다.')
        source = draft_sources(db, person, unit_code=unit_code)
        eligible = {item['id']: item for item in source['records']}
        if not source['is_target'] or not set(payload.training_record_ids) <= eligible.keys():
            raise HTTPException(409, '선택한 훈련의 고발 검토 대상 여부가 변경되었습니다. 대상자 정보를 다시 불러오세요.')
        current_snapshot = [eligible[key] for key in payload.training_record_ids]
        if _encode(requested_snapshot) != _encode(current_snapshot):
            raise HTTPException(409, '작성 근거가 변경되었습니다. 초안을 다시 작성하세요.')
    now = _timestamp()
    try:
        fields = apply_document_defaults(db, payload.fields, number=allocate_document_number(db), unit_code=unit_code)
        # Recheck automatic suggestions under the number allocation's write lock.
        if fields.get('repeat_source') != 'manual':
            fields['repeat'] = repeat_status(db, payload.fields['military_number'])
        row = ProsecutionDocument(
            id=identifier, mode=payload.mode, person_id=payload.person_id, unit_code=unit_code, fields_json=_encode(fields),
            training_snapshot_json=_encode(current_snapshot),
            creation_hash=creation_hash, version=1, created_at=now, updated_at=now,
            created_by=username[:100], updated_by=username[:100],
        )
        db.add(row)
        db.commit()
    except IntegrityError:
        db.rollback()
        if existing := _existing_creation(db, identifier, creation_hashes, unit_code, payload.mode):
            return existing
        raise
    except Exception:
        db.rollback()
        raise
    db.refresh(row)
    return _detail(db, row)


def update_document(db: Session, identifier: UUID, payload: DraftUpdate, username: str, *, unit_code: str) -> dict:
    row = _stored(db, identifier, unit_code=unit_code)
    if row.mode == 'linked':
        _check_identity(payload.fields, row.person_id)
    stored_fields = json.loads(row.fields_json)
    if row.unit_code:
        fields = apply_document_defaults(db, payload.fields, number=stored_fields.get('number', ''), unit_code=row.unit_code)
    else:
        # Older documents have no reliable unit association; retain their common
        # snapshot instead of assigning the editing account's unit to history.
        fields = {**payload.fields, 'number': stored_fields.get('number', ''),
                  **{key: stored_fields.get(key, '') for key in UNIT_FIELDS}}
    if fields.get('repeat_source') != 'manual':
        if stored_fields.get('repeat_source') == 'manual':
            fields['repeat'] = stored_fields.get('repeat', '')
            fields['repeat_source'] = 'manual'
        elif (row.mode == 'manual'
                and payload.fields['military_number'].strip() != stored_fields.get('military_number', '').strip()):
            fields['repeat'] = repeat_status(db, payload.fields['military_number'], exclude_id=row.id)
        else:
            fields['repeat'] = _stored_repeat(db, row, stored_fields)
    # Atomically reject stale edits instead of overwriting another screen.
    result = db.execute(update(ProsecutionDocument).where(
        ProsecutionDocument.id == str(identifier), ProsecutionDocument.version == payload.version,
    ).values(fields_json=_encode(fields), version=payload.version + 1,
             updated_at=_timestamp(), updated_by=username[:100]))
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, '다른 화면에서 고발장이 변경되었습니다. 저장된 문서를 다시 불러오세요.')
    db.commit()
    db.refresh(row)
    return _detail(db, row)
