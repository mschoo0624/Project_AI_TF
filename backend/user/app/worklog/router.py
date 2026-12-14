from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from user.app.database import get_db
from user.app.models.user import User
from user.app.services.auth import get_current_user, require_authenticated_roles, require_viewer
from . import repository
from .digital import DigitalContent, collect_population
from .pdf import template_path


router = APIRouter(prefix='/worklogs', tags=['worklogs'])
require_writer = require_authenticated_roles('scheduler', 'approver')
require_signer = require_authenticated_roles('approver')


class ConfirmWorkLog(BaseModel):
    model_config = ConfigDict(extra='forbid')
    notes: str = Field(default='', max_length=20000)
    expected_event_id: int = Field(ge=0, strict=True)
    expected_version: int = Field(ge=0, strict=True)
    digital: DigitalContent | None = None


class ApproveWorkLog(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_event_id: int = Field(ge=0, strict=True)
    expected_version: int = Field(ge=0, strict=True)


def _with_permissions(detail: dict, actor: User) -> dict:
    active = actor.username != 'unauthenticated' and actor.is_active
    unlocked = detail.get('status') != 'approved'
    return {**detail, 'permissions': {
        'can_edit': bool(active and unlocked and actor.role in {'scheduler', 'approver'}),
        'can_approve': bool(active and unlocked and actor.role == 'approver' and detail['date'] <= repository.today()),
    }}


def _refresh_population(day: str, db: Session) -> None:
    if repository.needs_population(day):
        repository.sync_population(day, collect_population(db, day))


def _read_day(day: str, db: Session) -> dict:
    _refresh_population(day, db)
    result = repository.get_day(day)
    if result is None:
        raise HTTPException(404, '업무일지를 찾을 수 없습니다.')
    return result


def _error(error: Exception, *, saving: bool = False):
    if isinstance(error, KeyError):
        raise HTTPException(404, '업무일지를 찾을 수 없습니다.') from None
    if isinstance(error, repository.ChangedWorkLog):
        raise HTTPException(409, str(error)) from None
    if isinstance(error, FileNotFoundError):
        detail = '업무일지 양식 파일을 찾을 수 없습니다.' + (' 저장하지 않았습니다.' if saving else '')
        raise HTTPException(503, detail) from None
    if isinstance(error, ValidationError):
        raise HTTPException(422, '디지털 업무일지의 항목·행 수 또는 입력 길이를 확인하세요.') from None
    raise error


@router.get('/today', dependencies=[Depends(require_viewer)])
def today(db: Session = Depends(get_db), actor: User = Depends(get_current_user)):
    return _with_permissions(_read_day(repository.ensure_today(), db), actor)


@router.get('/template', dependencies=[Depends(require_viewer)])
def template():
    path = template_path()
    if not path.is_file():
        raise HTTPException(503, '업무일지 양식 파일을 찾을 수 없습니다.')
    return FileResponse(path, media_type='application/pdf', headers={'Cache-Control': 'no-store'})


@router.get('', dependencies=[Depends(require_viewer)])
def list_days():
    return repository.list_days()


@router.get('/{day}', dependencies=[Depends(require_viewer)])
def get_day(day: date, db: Session = Depends(get_db), actor: User = Depends(get_current_user)):
    return _with_permissions(_read_day(day.isoformat(), db), actor)


@router.post('/{day}/confirm')
def confirm(day: date, payload: ConfirmWorkLog, db: Session = Depends(get_db),
            actor: User = Depends(require_writer)):
    try:
        _refresh_population(day.isoformat(), db)
        detail = repository.confirm(day.isoformat(), notes=payload.notes, expected_event_id=payload.expected_event_id,
                                    expected_version=payload.expected_version, actor=actor.username,
                                    digital=payload.digital.model_dump() if payload.digital is not None else None)
        return _with_permissions(detail, actor)
    except (KeyError, repository.ChangedWorkLog, FileNotFoundError, ValidationError) as error:
        _error(error, saving=True)


@router.post('/{day}/approve')
def approve(day: date, payload: ApproveWorkLog, db: Session = Depends(get_db),
            actor: User = Depends(require_signer)):
    try:
        _refresh_population(day.isoformat(), db)
        detail = repository.approve(day.isoformat(), expected_event_id=payload.expected_event_id,
                                    expected_version=payload.expected_version, actor=actor.username)
        return _with_permissions(detail, actor)
    except (KeyError, repository.ChangedWorkLog) as error:
        _error(error)


@router.post('/{day}/preview', dependencies=[Depends(require_viewer)])
def preview(day: date, payload: ConfirmWorkLog):
    try:
        data = repository.preview(day.isoformat(), notes=payload.notes, expected_event_id=payload.expected_event_id,
                                  expected_version=payload.expected_version,
                                  digital=payload.digital.model_dump() if payload.digital is not None else None)
    except (KeyError, repository.ChangedWorkLog, FileNotFoundError, ValidationError) as error:
        _error(error)
    return Response(data, media_type='application/pdf', headers={
        'Content-Disposition': f'inline; filename="worklog-{day.isoformat()}-preview.pdf"',
        'Cache-Control': 'no-store',
    })


@router.get('/{day}/revisions/{revision}', dependencies=[Depends(require_viewer)])
def get_revision(day: date, revision: int):
    result = repository.get_revision(day.isoformat(), revision)
    if result is None:
        raise HTTPException(404, '저장된 업무일지를 찾을 수 없습니다.')
    return result


@router.get('/{day}/revisions/{revision}/pdf', dependencies=[Depends(require_viewer)])
def get_pdf(day: date, revision: int):
    data = repository.get_pdf(day.isoformat(), revision)
    if data is None:
        raise HTTPException(404, '저장된 PDF를 찾을 수 없습니다.')
    return Response(data, media_type='application/pdf', headers={
        'Content-Disposition': f'inline; filename="worklog-{day.isoformat()}-v{revision}.pdf"',
        'Cache-Control': 'no-store',
    })
