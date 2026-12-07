from io import BytesIO
from uuid import UUID
from urllib.parse import quote
from zipfile import ZIP_STORED, ZipFile

import pymupdf
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from user.app.database import get_db
from user.app.models.user import User
from user.app.schemas.prosecution_document import DraftCreate, DraftFields, DraftUpdate
from user.app.services import prosecution_documents
from user.app.services.prosecution_pdf import render_document
from user.app.services.prosecution_defaults import require_document_actor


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
async def download_bundle(complaint: UploadFile = File(...), formation_card: UploadFile = File(...)):
    """Bundle two existing PDFs (at most 10 MiB each) without rendering or saving them."""
    try:
        complaint_pdf = await _read_bundle_pdf(complaint, '고발장')
        formation_card_pdf = await _read_bundle_pdf(formation_card, '예비군 편성카드')
    finally:
        try:
            await complaint.close()
        finally:
            await formation_card.close()
    archive = BytesIO()
    with ZipFile(archive, 'w', compression=ZIP_STORED) as bundle:
        bundle.writestr('고발장.pdf', complaint_pdf)
        bundle.writestr('예비군 편성카드.pdf', formation_card_pdf)
    filename = quote('고발장_첨부자료.zip', safe='')
    return Response(archive.getvalue(), media_type='application/zip', headers={
        'Content-Disposition': f"attachment; filename=prosecution-documents.zip; filename*=UTF-8''{filename}",
        'Cache-Control': 'no-store',
    })


@router.get('')
def list_documents(db: Session = Depends(get_db), actor: User = Depends(require_document_actor)):
    return prosecution_documents.list_documents(db, unit_code=actor.unit_code)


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
