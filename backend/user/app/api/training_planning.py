"""Authenticated read-only planning, with an audit entry for each CSV export."""

import json

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from user.app.database import get_db
from user.app.models.audit_log import AuditLog
from user.app.models.user import User
from user.app.schemas.training_planning import TrainingPlanningResponse
from user.app.services.auth import require_authenticated_roles
from user.app.services.training_planning import (
    PlanningView,
    planning_csv,
    planning_export_rows,
    training_planning,
)

router = APIRouter(prefix="/reservists/training-planning", tags=["training planning"])
require_planning_viewer = require_authenticated_roles("viewer", "scheduler", "approver")


def _report(db: Session, target_year: int | None) -> TrainingPlanningResponse:
    try:
        return training_planning(db, target_year)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("", response_model=TrainingPlanningResponse)
def get_training_planning(
    target_year: int | None = Query(default=None, ge=1, le=9999),
    db: Session = Depends(get_db),
    _actor: User = Depends(require_planning_viewer),
) -> TrainingPlanningResponse:
    return _report(db, target_year)


@router.get("/export.csv")
def export_training_planning(
    target_year: int | None = Query(default=None, ge=1, le=9999),
    view: PlanningView = "all",
    db: Session = Depends(get_db),
    actor: User = Depends(require_planning_viewer),
) -> Response:
    report = _report(db, target_year)
    content = planning_csv(report, view)
    db.add(AuditLog(
        user_id=actor.id, actor_label=actor.username,
        action="training_planning.export", table_name="training_planning_export",
        entity_key=str(report.target_year),
        after_data=json.dumps({
            "target_year": report.target_year, "view": view,
            "as_of": report.as_of.isoformat(), "row_count": len(planning_export_rows(report, view)),
        }, sort_keys=True),
    ))
    db.commit()
    return Response(
        content=content, media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="training-planning-{report.target_year}-{view}.csv"'},
    )
