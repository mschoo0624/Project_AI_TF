"""Hierarchy editing and scoped automatic vacancy filling API."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from user.app.database import get_db
from user.app.models.user import User
from user.app.services.auth import require_authenticated_scheduler, require_scheduler, require_viewer
from user.app.services.formation_rollover import confirm_rollover, preview_rollover
from user.app.services.organization import (
    FormationPreviewChanged, RankingRulesChanged, confirm_formation_preview, create_unit, delete_unit,
    expand_formation, formation_overview, hierarchy, move_unit, ranking_rules_view, release_members,
    rename_unit, reset_ranking_rules, save_ranking_rules, set_squad_category, try_ranking_rules,
    undo_formation_auto_fill, validate_formation_plan,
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


class FormationPlanValidation(BaseModel):
    placements: list[Placement] = Field(default_factory=list, max_length=5000)
    # 교체로 빠지는 기존 편성 인원 (확정 전까지는 가상으로만 제외).
    releases: list[str] = Field(default_factory=list, max_length=5000)
    focus_person: str | None = Field(default=None, min_length=1, max_length=50)
    # 이 분대에 배치·교체 가능한 인원 목록을 함께 반환 (정원이 찬 분대도 포함).
    focus_squad: int | None = Field(default=None, ge=1)


class FormationPlanConfirmation(BaseModel):
    snapshot_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    placements: list[Placement] | None = Field(default=None, max_length=5000)
    releases: list[str] = Field(default_factory=list, max_length=5000)
    # 미리보기에 사용한 순위 기준 버전. 저장된 기준이 바뀌었으면 확정을 거부한다.
    ranking_rules_version: int | None = Field(default=None, ge=0)


class SquadCategoryUpdate(BaseModel):
    category: str | None = Field(default=None, max_length=16)


class RankingRulesDraft(BaseModel):
    # {"병사": {"tiers": [[항목...], [..], [..], [..]]}, "부사관": ..., "장교": ...}
    # 항목 = {kind: position|specialty, value, sub_order}; the service validates the shape.
    rules: dict[str, dict[str, Any]]


class RankingRulesUpdate(RankingRulesDraft):
    expected_version: int = Field(ge=0)


class RankingRulesReset(BaseModel):
    expected_version: int = Field(ge=0)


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
def preview_auto_fill(node_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
    """Dry run with the 동대's saved ranking rules: nothing is saved until confirmed."""
    try:
        return formation_overview(db, node_id)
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
            releases=payload.releases,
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
            releases=payload.releases,
            ranking_rules_version=payload.ranking_rules_version,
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


@router.get("/{node_id}/ranking-rules", dependencies=[Depends(require_viewer)])
def get_ranking_rules(node_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
    """The 동대's 1·2·3순위·기타 rules with the complete 직책·주특기 catalog for the editor."""
    try:
        return ranking_rules_view(db, node_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/{node_id}/ranking-rules/try", dependencies=[Depends(require_viewer)])
def try_rules(node_id: int, payload: RankingRulesDraft, db: Session = Depends(get_db)) -> dict[str, object]:
    """적용해 보기: validate a draft and list whose 순위 would change. Nothing is saved."""
    try:
        return try_ranking_rules(db, node_id, payload.rules)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


# Same permission as confirming an auto-fill. Follow-up: no per-동대 scoping of users yet.
@router.put("/{node_id}/ranking-rules", dependencies=[Depends(require_authenticated_scheduler)])
def save_rules(
    node_id: int, payload: RankingRulesUpdate, db: Session = Depends(get_db),
    actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
    try:
        return save_ranking_rules(db, node_id, payload.rules, payload.expected_version, actor.id, actor.username)
    except RankingRulesChanged as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except OperationalError as error:
        raise HTTPException(status_code=409, detail=BUSY) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post("/{node_id}/ranking-rules/reset", dependencies=[Depends(require_authenticated_scheduler)])
def reset_rules(
    node_id: int, payload: RankingRulesReset, db: Session = Depends(get_db),
    actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
    try:
        return reset_ranking_rules(db, node_id, payload.expected_version, actor.id, actor.username)
    except RankingRulesChanged as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except OperationalError as error:
        raise HTTPException(status_code=409, detail=BUSY) from error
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
