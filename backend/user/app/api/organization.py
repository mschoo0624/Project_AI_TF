"""Hierarchy editing and scoped automatic vacancy filling API."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from user.app.database import get_db
from user.app.models.user import User
from user.app.services.auth import require_authenticated_scheduler, require_scheduler, require_viewer
from user.app.services.formation_rollover import confirm_rollover, preview_rollover
from user.app.services.organization import (
    FormationPreviewChanged, assign_vacancies, confirm_formation_preview, create_unit, delete_unit,
    expand_formation, formation_overview, hierarchy, move_unit, release_members, rename_unit,
    undo_formation_auto_fill,
)

router = APIRouter(prefix="/organization", tags=["organization"])


class UnitCreate(BaseModel):
    parent_id: int
    kind: str
    name: str = Field(min_length=1, max_length=100)


class UnitMove(BaseModel):
    parent_id: int


class UnitRename(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class FormationPreviewConfirmation(BaseModel):
    preview_id: str = Field(pattern=r"^[a-f0-9]{64}$")


class FormationUndoRequest(BaseModel):
    trace_id: str = Field(pattern=r"^[a-f0-9]{32}$")


@router.get("/year-rollover/preview", dependencies=[Depends(require_viewer)])
def preview_year_rollover(db: Session = Depends(get_db)) -> dict[str, object]:
    return preview_rollover(db)


@router.post("/year-rollover/confirm", dependencies=[Depends(require_authenticated_scheduler)])
def confirm_year_rollover(
    payload: FormationPreviewConfirmation, db: Session = Depends(get_db),
    actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
    try:
        return confirm_rollover(db, payload.preview_id, actor.id, actor.username)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except OperationalError as error:
        raise HTTPException(status_code=409, detail="다른 작업이 진행 중입니다. 잠시 후 다시 시도하세요.") from error


@router.patch("/{node_id}/name", dependencies=[Depends(require_scheduler)])
def change_name(
    node_id: int, payload: UnitRename, db: Session = Depends(get_db),
    actor: User = Depends(require_scheduler),
) -> dict[str, bool]:
    try:
        rename_unit(db, node_id, payload.name, actor.id, actor.username)
        return {"ok": True}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


class MemberRelease(BaseModel):
    person_id: str | None = Field(default=None, min_length=1)
    person_ids: list[str] | None = Field(default=None, min_length=1)


@router.post("/{node_id}/release-members", dependencies=[Depends(require_authenticated_scheduler)])
def release_unit_members(
    node_id: int, payload: MemberRelease, db: Session = Depends(get_db),
    actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, int]:
    try:
        return release_members(db, node_id, payload.person_id, payload.person_ids, actor.id, actor.username)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except OperationalError as error:
        raise HTTPException(status_code=409, detail="다른 편성 작업이 진행 중입니다. 잠시 후 다시 시도하세요.") from error


@router.get("/{node_id}/formation-overview", dependencies=[Depends(require_viewer)])
def get_formation_overview(node_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
    try:
        return formation_overview(db, node_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/{node_id}/auto-fill/preview", dependencies=[Depends(require_viewer)])
def preview_auto_fill(node_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
    try:
        return formation_overview(db, node_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/{node_id}/auto-fill/confirm", dependencies=[Depends(require_authenticated_scheduler)])
def confirm_auto_fill(
    node_id: int,
    payload: FormationPreviewConfirmation,
    db: Session = Depends(get_db),
    actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
    try:
        return confirm_formation_preview(
            db, node_id, payload.preview_id, actor.id, actor.username,
        )
    except FormationPreviewChanged as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except OperationalError as error:
        raise HTTPException(status_code=409, detail="다른 편성 작업이 진행 중입니다. 잠시 후 다시 시도하세요.") from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post("/{node_id}/auto-fill/undo", dependencies=[Depends(require_authenticated_scheduler)])
def undo_auto_fill(
    node_id: int,
    payload: FormationUndoRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
    try:
        return undo_formation_auto_fill(
            db, node_id, payload.trace_id, actor.id, actor.username,
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except OperationalError as error:
        raise HTTPException(status_code=409, detail="다른 편성 작업이 진행 중입니다. 잠시 후 다시 시도하세요.") from error


@router.get("", dependencies=[Depends(require_viewer)])
def get_hierarchy(db: Session = Depends(get_db)) -> list[dict[str, object]]:
    return hierarchy(db)


@router.post("", status_code=201, dependencies=[Depends(require_scheduler)])
def add_unit(
    payload: UnitCreate, db: Session = Depends(get_db),
    actor: User = Depends(require_scheduler),
) -> dict[str, object]:
    try:
        node = create_unit(db, payload.parent_id, payload.kind, payload.name, actor.id, actor.username)
        return {"id": node.id}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.patch("/{node_id}/parent", dependencies=[Depends(require_scheduler)])
def change_parent(
    node_id: int, payload: UnitMove, db: Session = Depends(get_db),
    actor: User = Depends(require_scheduler),
) -> dict[str, bool]:
    try:
        move_unit(db, node_id, payload.parent_id, actor.id, actor.username)
        return {"ok": True}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.delete("/{node_id}", dependencies=[Depends(require_scheduler)])
def remove_unit(
    node_id: int, db: Session = Depends(get_db),
    actor: User = Depends(require_scheduler),
) -> dict[str, bool]:
    try:
        delete_unit(db, node_id, actor.id, actor.username)
        return {"ok": True}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post("/{node_id}/auto-fill", dependencies=[Depends(require_authenticated_scheduler)])
def auto_fill_unit(
    node_id: int, db: Session = Depends(get_db),
    actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
    try:
        return assign_vacancies(db, node_id, actor.id, actor.username)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except OperationalError as error:
        raise HTTPException(status_code=409, detail="다른 편성 작업이 진행 중입니다. 잠시 후 다시 시도하세요.") from error


@router.post("/{node_id}/expand", dependencies=[Depends(require_scheduler)])
def expand_unit(
    node_id: int, db: Session = Depends(get_db),
    actor: User = Depends(require_scheduler),
) -> dict[str, object]:
    try:
        return expand_formation(db, node_id, actor.id, actor.username)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
