"""Squad API routes."""
"""
기능 설명:

전체 분대 목록 조회
분대별 인원 수 표시
특정 분대의 소속 인원 조회
"""
from collections import Counter

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, selectinload

from user.app.database import get_db
from user.app.models.squad import Squad
from user.app.models.person import Person
from user.app.models.user import User
from user.app.schemas.assignment import AssignmentConfirmation, AssignmentPlan, AutomaticAssignmentPlan
from user.app.services.auth import require_authenticated_scheduler, require_viewer
from user.app.services.specialties import specialty_metadata
from user.app.services.assignment import (
	auto_assign_people,
	available_assignment_candidates,
	begin_assignment_write_lock,
	confirm_assignment_selections,
	fill_squad_positions,
	personnel_category,
	recommend_squads_for_person,
	squad_candidate_people,
	reset_assignment_pool,
)

router = APIRouter(prefix="/squads", tags=["squads"])


@router.post("/{squad_id}/fill-positions", dependencies=[Depends(require_authenticated_scheduler)])
def fill_positions(
	squad_id: int,
	plan: AssignmentPlan,
	db: Session = Depends(get_db),
	actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
	try:
		return fill_squad_positions(
			db,
			squad_id,
			plan.position_quotas,
			tuple(plan.branch_order),
			plan.allow_branch_merge,
			actor.id,
			actor.username,
		)
	except ValueError as error:
		raise HTTPException(status_code=400, detail=str(error)) from error
	except OperationalError as error:
		db.rollback()
		raise HTTPException(status_code=409, detail="다른 편성 작업이 진행 중입니다. 잠시 후 다시 시도하세요.") from error


@router.get("/assignment-candidates", dependencies=[Depends(require_viewer)])
def assignment_candidates(
	position: str | None = None,
	db: Session = Depends(get_db),
) -> dict[str, dict[str, list[dict[str, object]]]]:
	return available_assignment_candidates(db, position)


@router.post("/assignments/confirm", dependencies=[Depends(require_authenticated_scheduler)])
def confirm_assignments(
	payload: AssignmentConfirmation,
	db: Session = Depends(get_db),
	actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
	try:
		begin_assignment_write_lock(db)
		result = confirm_assignment_selections(
			db,
			((selection.person_id, selection.squad_id) for selection in payload.assignments),
			commit=False,
			actor_user_id=actor.id,
			actor_label=actor.username,
		)
		db.commit()
		return result
	except ValueError as error:
		raise HTTPException(status_code=400, detail=str(error)) from error
	except OperationalError as error:
		db.rollback()
		raise HTTPException(status_code=409, detail="다른 편성 작업이 진행 중입니다. 잠시 후 다시 시도하세요.") from error


@router.post("/assignments/review-warning", dependencies=[Depends(require_viewer)])
def assignment_review_warning(
	person_ids: list[str] = Body(min_length=1), db: Session = Depends(get_db),
) -> dict[str, bool]:
	from user.app.services.person_status import prosecution_review_people

	people = list(db.scalars(select(Person).where(Person.military_number.in_(person_ids))))
	if {person.military_number for person in people} != set(person_ids):
		raise HTTPException(status_code=404, detail="경고를 확인할 인원을 찾을 수 없습니다.")
	return {"flagged": bool(prosecution_review_people(db, people))}


@router.post("/assignments/reset", dependencies=[Depends(require_authenticated_scheduler)])
def reset_assignments(
	db: Session = Depends(get_db),
	actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, int]:
	try:
		begin_assignment_write_lock(db)
		return reset_assignment_pool(db, actor.id, actor.username)
	except OperationalError as error:
		db.rollback()
		raise HTTPException(status_code=409, detail="다른 편성 작업이 진행 중입니다. 잠시 후 다시 시도하세요.") from error


@router.post("/assignments/auto", dependencies=[Depends(require_authenticated_scheduler)])
def auto_assignments(
	plan: AutomaticAssignmentPlan,
	db: Session = Depends(get_db),
	actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
	try:
		return auto_assign_people(db, plan.limit, actor.id, actor.username)
	
	except ValueError as error:
		raise HTTPException(status_code=400, detail=str(error)) from error
	except OperationalError as error:
		db.rollback()
		raise HTTPException(status_code=409, detail="다른 편성 작업이 진행 중입니다. 잠시 후 다시 시도하세요.") from error


@router.get("/assignments/recommendations/{person_id}", dependencies=[Depends(require_viewer)])
def assignment_recommendations(person_id: str, db: Session = Depends(get_db)) -> list[dict[str, object]]:
	try:
		return recommend_squads_for_person(db, person_id)
	except ValueError as error:
		raise HTTPException(status_code=400, detail=str(error)) from error


@router.get("/{squad_id}/candidates", dependencies=[Depends(require_viewer)])
def squad_candidates(squad_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
	try:
		return squad_candidate_people(db, squad_id)
	except ValueError as error:
		raise HTTPException(status_code=404, detail=str(error)) from error

@router.get("", dependencies=[Depends(require_viewer)])
def list_squads(db: Session = Depends(get_db)) -> list[dict[str, object]]:
	from user.app.services.person_status import operational_statuses

	squads = db.scalars(
		select(Squad).options(selectinload(Squad.persons)).order_by(Squad.id)
	).all()
	statuses = operational_statuses(db, [person for squad in squads for person in squad.persons])
	return [
		{
			"id": squad.id,
			"name": squad.name,
			"description": squad.description,
			"person_count": len(squad.persons),
			"roster": [
				{
					"military_number": person.military_number,
					"name": person.name,
					"branch": person.branch,
					"rank": person.rank,
					"category": personnel_category(person.rank),
					"position": person.position,
					"specialty": person.specialty,
					**specialty_metadata(person.specialty),
					"service_year": person.service_year,
					"status": person.status,
					"operational_statuses": statuses[person.military_number],
				}
				for person in sorted(squad.persons, key=lambda item: item.military_number)
			],
			"breakdown": dict(Counter(
				f"{person.branch}-{personnel_category(person.rank)}" for person in squad.persons
			)),
		}
		for squad in squads
	]

@router.get("/{squad_id}", dependencies=[Depends(require_viewer)])
def get_squad(squad_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
	squad = db.scalar(
		select(Squad)
		.options(selectinload(Squad.persons))
		.where(Squad.id == squad_id)
	)
	if squad is None:
		raise HTTPException(status_code=404, detail="Squad not found")

	return {
		"id": squad.id,
		"name": squad.name,
		"description": squad.description,
		"persons": squad.persons,
	}
