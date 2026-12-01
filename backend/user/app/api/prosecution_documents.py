from uuid import UUID
from urllib.parse import quote

from fastapi import APIRouter, Depends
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


def _pdf_response(fields: dict[str, str]) -> Response:
    filename = quote(f"고발장_{fields.get('number') or '미리보기'}.pdf", safe='')
    return Response(render_document(fields), media_type='application/pdf', headers={
        'Content-Disposition': f"inline; filename=prosecution.pdf; filename*=UTF-8''{filename}",
        'Cache-Control': 'no-store',
    })


@router.post('/preview')
def preview_document(payload: DraftFields):
    return _pdf_response(payload.fields)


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
