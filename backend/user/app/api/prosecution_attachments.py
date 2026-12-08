"""Read and save attachment bytes without rendering or executing uploaded files."""
import json
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from user.app.database import get_db
from user.app.models.user import User
from user.app.services import prosecution_attachments as service
from user.app.services.prosecution_defaults import require_document_actor
from user.app.services.prosecution_documents import _stored


router = APIRouter(prefix='/prosecution-documents', tags=['prosecution-documents'],
                   dependencies=[Depends(require_document_actor)])


def _string_list(value: str, label: str) -> list[str]:
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError) as error:
        raise HTTPException(422, f'{label} 목록이 올바르지 않습니다.') from error
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise HTTPException(422, f'{label} 목록이 올바르지 않습니다.')
    return parsed


@router.get('/{identifier}/attachments')
def list_attachments(identifier: UUID, db: Session = Depends(get_db),
                     actor: User = Depends(require_document_actor)):
    return service.list_attachments(db, identifier, unit_code=actor.unit_code)


@router.get('/{identifier}/attachments/{attachment_id}')
def download_attachment(identifier: UUID, attachment_id: UUID, db: Session = Depends(get_db),
                        actor: User = Depends(require_document_actor)):
    attachment = service.get_attachment(db, identifier, attachment_id, unit_code=actor.unit_code)
    filename = quote(attachment.filename, safe='')
    return Response(attachment.content, media_type=attachment.content_type, headers={
        'Content-Disposition': f"attachment; filename=attachment; filename*=UTF-8''{filename}",
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
    })


@router.put('/{identifier}/attachments')
async def replace_attachments(identifier: UUID, version: int = Form(..., ge=1),
                              keep_ids: str = Form('[]'), kinds: str = Form('[]'),
                              files: list[UploadFile] | None = File(None),
                              db: Session = Depends(get_db), actor: User = Depends(require_document_actor)):
    uploads = files or []
    try:
        _stored(db, identifier, unit_code=actor.unit_code)
        retained = _string_list(keep_ids, '유지할 첨부자료')
        file_kinds = _string_list(kinds, '첨부자료 종류')
        if len(retained) + len(uploads) > service.MAX_ATTACHMENT_COUNT:
            raise HTTPException(413, '첨부자료는 최대 20개까지 저장할 수 있습니다.')
        if len(file_kinds) != len(uploads) or any(kind not in service.ATTACHMENT_KINDS for kind in file_kinds):
            raise HTTPException(422, '첨부자료 종류가 파일 목록과 일치하지 않습니다.')
        try:
            retained = [str(UUID(value)) for value in retained]
        except ValueError as error:
            raise HTTPException(422, '유지할 첨부자료 ID가 올바르지 않습니다.') from error
        incoming = []
        total = 0
        for upload, kind in zip(uploads, file_kinds):
            content = await upload.read(service.MAX_ATTACHMENT_BYTES + 1)
            if len(content) > service.MAX_ATTACHMENT_BYTES:
                raise HTTPException(413, '첨부자료는 파일별 10 MiB 이하여야 합니다.')
            if not content:
                raise HTTPException(422, '비어 있는 파일은 첨부할 수 없습니다.')
            total += len(content)
            if total > service.MAX_TOTAL_ATTACHMENT_BYTES:
                raise HTTPException(413, '첨부자료의 전체 크기는 50 MiB 이하여야 합니다.')
            incoming.append(service.NewAttachment(
                filename=upload.filename or '첨부자료', content_type=upload.content_type or '',
                kind=kind, content=content,
            ))
        return service.replace_attachments(db, identifier, version=version, keep_ids=retained,
                                           files=incoming, username=actor.username, unit_code=actor.unit_code)
    finally:
        for upload in uploads:
            await upload.close()
