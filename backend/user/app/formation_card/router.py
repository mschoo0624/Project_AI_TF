"""Generate a formation-card PDF from the current stored personnel information."""

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from user.app.database import get_db
from user.app.models.person import Person
from user.app.services.auth import require_viewer

from .data import build_card
from .pdf import render_card


router = APIRouter(prefix='/reservists', tags=['formation-card'],
                   dependencies=[Depends(require_viewer)])


@router.get('/{military_number}/formation-card.pdf', response_class=Response, responses={
    200: {'content': {'application/pdf': {'schema': {'type': 'string', 'format': 'binary'}}}},
})
def formation_card_pdf(military_number: str, download: bool = False,
                       db: Session = Depends(get_db)) -> Response:
    person = db.get(Person, military_number)
    if person is None:
        raise HTTPException(404, '대상자를 찾을 수 없습니다.')
    content = render_card(build_card(db, person))
    filename = quote(f'예비군 편성카드_{person.name}_{person.military_number}.pdf', safe='')
    disposition = 'attachment' if download else 'inline'
    return Response(content, media_type='application/pdf', headers={
        'Content-Disposition': f"{disposition}; filename=formation-card.pdf; filename*=UTF-8''{filename}",
        'Cache-Control': 'no-store',
    })
