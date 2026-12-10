"""Squad API routes."""
"""
기능 설명:

전체 분대 목록 조회
분대별 인원 수 표시
특정 분대의 소속 인원 조회
"""
from collections import Counter

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, selectinload

from user.app.database import get_db
from user.app.models.squad import Squad
from user.app.models.person import Person
from user.app.models.user import User
from user.app.schemas.assignment import AssignmentConfirmation
from user.app.services.auth import require_authenticated_scheduler, require_viewer
from user.app.services.specialties import specialty_metadata
from user.app.services.assignment import (
	begin_assignment_write_lock,
	confirm_assignment_selections,
	personnel_category,
	recommend_squads_for_person,
	squad_candidate_people,
	reset_assignment_pool,
)

router = APIRouter(prefix="/squads", tags=["squads"])


RETIRED = "이 기능은 미리보기 후 확정 방식의 자동편성으로 바뀌었습니다. /organization/{id}/auto-fill/preview 를 사용하세요."
BUSY = "다른 편성 작업이 진행 중입니다. 잠시 후 다시 시도하세요."


@router.post("/{squad_id}/fill-positions", status_code=410)
def fill_positions(squad_id: int) -> None:
	raise HTTPException(status_code=410, detail=RETIRED)


@router.get("/assignment-candidates", status_code=410)
def assignment_candidates() -> None:
	raise HTTPException(status_code=410, detail=RETIRED)


@router.post("/assignments/confirm", dependencies=[Depends(require_authenticated_scheduler)])
def confirm_assignments(
	payload: AssignmentConfirmation,
	db: Session = Depends(get_db),
	actor: User = Depends(require_authenticated_scheduler),
) -> dict[str, object]:
	from user.app.services.person_status import prosecution_review_people

	try:
		begin_assignment_write_lock(db)
		requested = [selection.person_id for selection in payload.assignments]
		people = list(db.scalars(select(Person).where(Person.military_number.in_(requested))))
		flagged = prosecution_review_people(db, people)
		if flagged and not payload.review_acknowledged:
			db.rollback()
			raise HTTPException(status_code=409, detail={
				"code": "review_warning_unacknowledged",
				"message": "고발 검토 대상이 포함되어 있습니다. 경고를 확인한 뒤 다시 편성하세요.",
				"people": sorted(flagged),
			})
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


@router.post("/assignments/auto", status_code=410)
def auto_assignments() -> None:
	raise HTTPException(status_code=410, detail=RETIRED)


@router.get("/assignments/recommendations/{person_id}", dependencies=[Depends(require_viewer)])
def assignment_recommendations(person_id: str, db: Session = Depends(get_db)) -> list[dict[str, object]]:
	try:
		return recommend_squads_for_person(db, person_id)
	except ValueError as error:
		raise HTTPException(status_code=400, detail=str(error)) from error


@router.get("/{squad_id}/candidates", dependencies=[Depends(require_viewer)])
def squad_candidates(
	squad_id: int,
	cadre_priority: list[str] | None = Query(default=None),
	db: Session = Depends(get_db),
) -> dict[str, object]:
	"""Read-only top 1/2/3순위 candidates for one squad (top 3 per category when empty)."""
	try:
		return squad_candidate_people(db, squad_id, cadre_priority)
	except ValueError as error:
		raise HTTPException(status_code=404, detail=str(error)) from error

@router.get("", dependencies=[Depends(require_viewer)])
def list_squads(db: Session = Depends(get_db)) -> list[dict[str, object]]:
	from user.app.services.formation_rules import CATEGORY_LABELS, formation_columns, training_info
	from user.app.services.person_status import operational_statuses

	squads = db.scalars(
		select(Squad).options(selectinload(Squad.persons)).order_by(Squad.id)
	).all()
	members = [person for squad in squads for person in squad.persons]
	statuses = operational_statuses(db, members)
	columns = formation_columns(db, members)
	hours = training_info(db, members)
	return [
		{
			"id": squad.id,
			"name": squad.name,
			"description": squad.description,
			"category": squad.category,
			"category_label": CATEGORY_LABELS.get(squad.category or ""),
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
					**columns[person.military_number],
					**hours[person.military_number],
					"category_mismatch": columns[person.military_number]["formation_category"] != squad.category,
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
