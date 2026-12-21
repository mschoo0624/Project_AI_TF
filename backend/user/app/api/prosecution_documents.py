from io import BytesIO
from typing import Annotated
from uuid import UUID
from urllib.parse import quote
from zipfile import ZIP_STORED, ZipFile

import pymupdf
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from user.app.database import get_db
from user.app.models.user import User
from user.app.schemas.prosecution_document import DraftCreate, DraftFields, DraftUpdate
from user.app.services import prosecution_attachments, prosecution_documents
from user.app.services.prosecution_pdf import render_document
from user.app.services.prosecution_defaults import document_defaults, require_document_actor
from user.app.services.prosecution_draft import repeat_status


router = APIRouter(prefix='/prosecution-documents', tags=['prosecution-documents'],
                   dependencies=[Depends(require_document_actor)])

MAX_BUNDLE_PDF_BYTES = 10 * 1024 * 1024


async def _read_bundle_pdf(upload: UploadFile, label: str) -> bytes:
    content = await upload.read(MAX_BUNDLE_PDF_BYTES + 1)
    if len(content) > MAX_BUNDLE_PDF_BYTES:
        raise HTTPException(413, f'{label} PDF는 10 MiB 이하여야 합니다.')
    if not content:
        raise HTTPException(422, f'{label} PDF가 비어 있습니다.')
    invalid = f'{label} 파일이 올바른 PDF가 아니거나 손상되었습니다.'
    if not content.startswith(b'%PDF-') or not content.rstrip().endswith(b'%%EOF'):
        raise HTTPException(422, invalid)
    try:
        with pymupdf.open(stream=content, filetype='pdf') as document:
            if document.needs_pass or document.is_repaired or document.page_count < 1:
                raise HTTPException(422, invalid)
    except (pymupdf.FileDataError, RuntimeError, ValueError) as error:
        raise HTTPException(422, invalid) from error
    return content


def _pdf_response(fields: dict[str, str]) -> Response:
    filename = quote(f"고발장_{fields.get('number') or '미리보기'}.pdf", safe='')
    return Response(render_document(fields), media_type='application/pdf', headers={
        'Content-Disposition': f"inline; filename=prosecution.pdf; filename*=UTF-8''{filename}",
        'Cache-Control': 'no-store',
    })


@router.post('/preview')
def preview_document(payload: DraftFields):
    return _pdf_response(payload.fields)


@router.post('/download-bundle')
async def download_bundle(complaint: UploadFile = File(...),
                          formation_card: Annotated[UploadFile | None, File()] = None,
                          attachments: Annotated[list[UploadFile] | None, File()] = None):
    """Bundle the current complaint and original attachments without rendering or saving."""
    uploads = attachments or []
    all_uploads = [complaint, *([formation_card] if formation_card else []), *uploads]
    entries = []
    try:
        if len(uploads) + bool(formation_card) > prosecution_attachments.MAX_ATTACHMENT_COUNT:
            raise HTTPException(413, '첨부자료는 최대 20개까지 내려받을 수 있습니다.')
        entries.append(('고발장.pdf', await _read_bundle_pdf(complaint, '고발장')))
        total = 0
        if formation_card:
            content = await _read_bundle_pdf(formation_card, '예비군 편성카드')
            total += len(content)
            entries.append(('예비군 편성카드.pdf', content))
        for upload in uploads:
            content = await upload.read(prosecution_attachments.MAX_ATTACHMENT_BYTES + 1)
            if len(content) > prosecution_attachments.MAX_ATTACHMENT_BYTES:
                raise HTTPException(413, '첨부자료는 파일별 10 MiB 이하여야 합니다.')
            if not content:
                raise HTTPException(422, '비어 있는 첨부자료는 내려받을 수 없습니다.')
            total += len(content)
            if total > prosecution_attachments.MAX_TOTAL_ATTACHMENT_BYTES:
                raise HTTPException(413, '첨부자료의 전체 크기는 50 MiB 이하여야 합니다.')
            entries.append((prosecution_attachments.safe_filename(upload.filename), content))
    finally:
        for upload in all_uploads:
            await upload.close()
    archive = BytesIO()
    used_names: set[str] = set()
    with ZipFile(archive, 'w', compression=ZIP_STORED) as bundle:
        for name, content in entries:
            candidate = name
            stem, dot, extension = name.rpartition('.')
            if not dot or len(extension) > 20:
                stem, extension = name, ''
            else:
                extension = '.' + extension
            number = 2
            while candidate.casefold() in used_names:
                suffix = f' ({number})'
                candidate = stem[:200 - len(suffix) - len(extension)] + suffix + extension
                number += 1
            used_names.add(candidate.casefold())
            bundle.writestr(candidate, content)
    filename = quote('고발장_첨부자료.zip', safe='')
    return Response(archive.getvalue(), media_type='application/zip', headers={
        'Content-Disposition': f"attachment; filename=prosecution-documents.zip; filename*=UTF-8''{filename}",
        'Cache-Control': 'no-store',
    })


@router.get('')
def list_documents(db: Session = Depends(get_db), actor: User = Depends(require_document_actor)):
    return prosecution_documents.list_documents(db, unit_code=actor.unit_code)


@router.get('/defaults')
def get_defaults(military_number: str = Query(default='', max_length=200),
                 db: Session = Depends(get_db), actor: User = Depends(require_document_actor)):
    return {'fields': {**document_defaults(db, unit_code=actor.unit_code),
                       'repeat': repeat_status(db, military_number)}}


@router.get('/{identifier}')
def get_document(identifier: UUID, db: Session = Depends(get_db), actor: User = Depends(require_document_actor)):
    return prosecution_documents.get_document(db, identifier, unit_code=actor.unit_code)


@router.get('/{identifier}/pdf')
def document_pdf(identifier: UUID, db: Session = Depends(get_db), actor: User = Depends(require_document_actor)):
    return _pdf_response(prosecution_documents.get_document(db, identifier, unit_code=actor.unit_code)['fields'])


@router.post('', status_code=201)
def create_document(payload: DraftCreate, db: Session = Depends(get_db),
                    actor: User = Depends(require_document_actor)):
    return prosecution_documents.create_document(db, payload, actor.username, unit_code=actor.unit_code)


@router.put('/{identifier}')
def update_document(identifier: UUID, payload: DraftUpdate, db: Session = Depends(get_db),
                    actor: User = Depends(require_document_actor)):
    return prosecution_documents.update_document(db, identifier, payload, actor.username, unit_code=actor.unit_code)


@router.delete('/{identifier}')
def delete_document(identifier: UUID, version: int = Query(ge=1), db: Session = Depends(get_db),
                    actor: User = Depends(require_document_actor)):
    return prosecution_documents.delete_document(db, identifier, version, unit_code=actor.unit_code)
