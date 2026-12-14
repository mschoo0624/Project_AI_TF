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
    FormationPreviewChanged, confirm_formation_preview, create_unit, delete_unit,
    expand_formation, formation_overview, hierarchy, move_unit, release_members, rename_unit,
    save_cadre_priority, set_squad_category, undo_formation_auto_fill, validate_formation_plan,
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


class Placement(BaseModel):
    military_number: str = Field(min_length=1, max_length=50)
    squad_id: int


class FormationPreviewRequest(BaseModel):
    # 부사관·장교 1/2/3순위 기준 순서 (보병/운전병/기타). 없으면 동대 저장값, 그다음 기본값.
    cadre_priority: list[str] | None = Field(default=None, min_length=3, max_length=3)


class FormationPlanValidation(BaseModel):
    placements: list[Placement] = Field(default_factory=list, max_length=5000)
    # 교체로 빠지는 기존 편성 인원 (확정 전까지는 가상으로만 제외).
    releases: list[str] = Field(default_factory=list, max_length=5000)
    focus_person: str | None = Field(default=None, min_length=1, max_length=50)
    # 이 분대에 배치·교체 가능한 인원 목록을 함께 반환 (정원이 찬 분대도 포함).
    focus_squad: int | None = Field(default=None, ge=1)
    cadre_priority: list[str] | None = Field(default=None, min_length=3, max_length=3)


class FormationPlanConfirmation(BaseModel):
    snapshot_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    placements: list[Placement] | None = Field(default=None, max_length=5000)
    releases: list[str] = Field(default_factory=list, max_length=5000)
    cadre_priority: list[str] | None = Field(default=None, min_length=3, max_length=3)


class SquadCategoryUpdate(BaseModel):
    category: str | None = Field(default=None, max_length=16)


class CadrePriorityUpdate(BaseModel):
    cadre_priority: list[str] | None = Field(default=None, min_length=3, max_length=3)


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


BUSY = "다른 편성 작업이 진행 중입니다. 잠시 후 다시 시도하세요."


@router.get("/{node_id}/formation-overview", dependencies=[Depends(require_viewer)])
def get_formation_overview(node_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
    try:
        return formation_overview(db, node_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/{node_id}/auto-fill/preview", dependencies=[Depends(require_viewer)])
def preview_auto_fill(
    node_id: int, payload: FormationPreviewRequest | None = None, db: Session = Depends(get_db),
) -> dict[str, object]:
    """Dry run: nothing is saved until the reviewed plan is confirmed."""
    try:
        return formation_overview(db, node_id, payload.cadre_priority if payload else None)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post("/{node_id}/auto-fill/validate", dependencies=[Depends(require_viewer)])
def validate_auto_fill(
    node_id: int, payload: FormationPlanValidation, db: Session = Depends(get_db),
) -> dict[str, object]:
    """Validate a drag-swapped plan and list the valid target squads for one person."""
    try:
        return validate_formation_plan(
            db, node_id, [(item.military_number, item.squad_id) for item in payload.placements],
            payload.focus_person, payload.focus_squad,
            releases=payload.releases, cadre_priority=payload.cadre_priority,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post("/{node_id}/auto-fill/confirm", dependencies=[Depends(require_authenticated_scheduler)])
def confirm_auto_fill(
    node_id: int,
    payload: FormationPlanConfirmation,
    db: Session = Depends(get_db),
    actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
    try:
        return confirm_formation_preview(
            db, node_id, payload.snapshot_id, actor.id, actor.username,
            placements=None if payload.placements is None else [
                (item.military_number, item.squad_id) for item in payload.placements
            ],
            cadre_priority=payload.cadre_priority,
            releases=payload.releases,
        )
    except FormationPreviewChanged as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except OperationalError as error:
        raise HTTPException(status_code=409, detail=BUSY) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.patch("/{node_id}/category", dependencies=[Depends(require_authenticated_scheduler)])
def change_squad_category(
    node_id: int, payload: SquadCategoryUpdate, db: Session = Depends(get_db),
    actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
    try:
        return set_squad_category(db, node_id, payload.category, actor.id, actor.username)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.put("/{node_id}/cadre-priority", dependencies=[Depends(require_authenticated_scheduler)])
def change_cadre_priority(
    node_id: int, payload: CadrePriorityUpdate, db: Session = Depends(get_db),
    actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
    try:
        return save_cadre_priority(db, node_id, payload.cadre_priority, actor.id, actor.username)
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


@router.post("/{node_id}/auto-fill", status_code=410)
def auto_fill_unit(node_id: int) -> None:
    """Retired: auto-fill is now preview → review/drag-swap → confirm."""
    raise HTTPException(status_code=410, detail="자동편성은 미리보기 후 확정 방식으로 바뀌었습니다. /auto-fill/preview 와 /auto-fill/confirm 을 사용하세요.")


@router.post("/{node_id}/expand", dependencies=[Depends(require_scheduler)])
def expand_unit(
    node_id: int, db: Session = Depends(get_db),
    actor: User = Depends(require_scheduler),
) -> dict[str, object]:
    try:
        return expand_formation(db, node_id, actor.id, actor.username)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
