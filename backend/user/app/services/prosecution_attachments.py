"""Store a complete attachment set atomically, using the document's edit version."""
from dataclasses import dataclass
import re
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from user.app.models.prosecution_attachment import ProsecutionAttachment
from user.app.models.prosecution_document import ProsecutionDocument
from user.app.services.prosecution_documents import _stored, _timestamp


MAX_ATTACHMENT_COUNT = 20
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_TOTAL_ATTACHMENT_BYTES = 50 * 1024 * 1024
ATTACHMENT_KINDS = {'manual', 'formation_card'}


@dataclass(frozen=True)
class NewAttachment:
    filename: str
    content_type: str
    kind: str
    content: bytes


def safe_filename(value: str | None) -> str:
    """Keep recognizable names without paths, controls, or Windows separators."""
    name = (value or '').replace('\\', '/').rsplit('/', 1)[-1]
    name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', '_', name).strip(' .')
    if not name:
        return '첨부자료'
    if len(name) > 200:
        stem, dot, extension = name.rpartition('.')
        suffix = dot + extension if dot and len(extension) <= 20 else ''
        name = name[:200 - len(suffix)] + suffix
    return name


def safe_content_type(value: str | None) -> str:
    media_type = (value or '').split(';', 1)[0].strip().lower()
    if len(media_type) <= 200 and re.fullmatch(r'[a-z0-9!#$&^_.+\-]+/[a-z0-9!#$&^_.+\-]+', media_type):
        return media_type
    return 'application/octet-stream'


def _rows(db: Session, document_id: str) -> list[ProsecutionAttachment]:
    return list(db.scalars(select(ProsecutionAttachment).where(
        ProsecutionAttachment.document_id == document_id,
    ).order_by(ProsecutionAttachment.position, ProsecutionAttachment.id)))


def _metadata(row: ProsecutionAttachment) -> dict:
    return {'id': row.id, 'filename': row.filename, 'content_type': row.content_type,
            'kind': row.kind, 'size': row.size}


def list_attachments(db: Session, identifier: UUID, *, unit_code: str) -> list[dict]:
    document = _stored(db, identifier, unit_code=unit_code)
    return [_metadata(row) for row in _rows(db, document.id)]


def get_attachment(db: Session, identifier: UUID, attachment_id: UUID, *, unit_code: str) -> ProsecutionAttachment:
    document = _stored(db, identifier, unit_code=unit_code)
    attachment = db.get(ProsecutionAttachment, str(attachment_id))
    if attachment is None or attachment.document_id != document.id:
        raise HTTPException(404, '저장된 첨부자료를 찾을 수 없습니다.')
    return attachment


def replace_attachments(db: Session, identifier: UUID, *, version: int, keep_ids: list[str],
                        files: list[NewAttachment], username: str, unit_code: str) -> dict:
    document = _stored(db, identifier, unit_code=unit_code)
    if len(keep_ids) != len(set(keep_ids)):
        raise HTTPException(422, '유지할 첨부자료가 중복되었습니다.')
    if len(keep_ids) + len(files) > MAX_ATTACHMENT_COUNT:
        raise HTTPException(413, '첨부자료는 최대 20개까지 저장할 수 있습니다.')
    existing = {row.id: row for row in _rows(db, document.id)}
    if not set(keep_ids) <= existing.keys():
        raise HTTPException(422, '유지할 첨부자료가 이 고발장에 없습니다. 저장된 문서를 다시 불러오세요.')
    total = sum(existing[key].size for key in keep_ids)
    for attachment in files:
        if attachment.kind not in ATTACHMENT_KINDS:
            raise HTTPException(422, '첨부자료 종류가 올바르지 않습니다.')
        if not attachment.content:
            raise HTTPException(422, '비어 있는 파일은 첨부할 수 없습니다.')
        if len(attachment.content) > MAX_ATTACHMENT_BYTES:
            raise HTTPException(413, '첨부자료는 파일별 10 MiB 이하여야 합니다.')
        total += len(attachment.content)
    if total > MAX_TOTAL_ATTACHMENT_BYTES:
        raise HTTPException(413, '첨부자료의 전체 크기는 50 MiB 이하여야 합니다.')
    try:
        # The shared version rejects attachment edits after either the document
        # fields or another attachment set has changed in a different screen.
        result = db.execute(update(ProsecutionDocument).where(
            ProsecutionDocument.id == document.id, ProsecutionDocument.version == version,
        ).values(version=version + 1, updated_at=_timestamp(), updated_by=username[:100]))
        if result.rowcount != 1:
            raise HTTPException(409, '다른 화면에서 고발장이 변경되었습니다. 저장된 문서를 다시 불러오세요.')
        removed = set(existing) - set(keep_ids)
        if removed:
            db.execute(delete(ProsecutionAttachment).where(ProsecutionAttachment.id.in_(removed)))
        for position, key in enumerate(keep_ids):
            existing[key].position = position
        for position, attachment in enumerate(files, start=len(keep_ids)):
            db.add(ProsecutionAttachment(
                id=str(uuid4()), document_id=document.id,
                filename=safe_filename(attachment.filename),
                content_type=safe_content_type(attachment.content_type),
                kind=attachment.kind, size=len(attachment.content), position=position,
                content=attachment.content,
            ))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {'attachments': [_metadata(row) for row in _rows(db, document.id)], 'version': version + 1}
