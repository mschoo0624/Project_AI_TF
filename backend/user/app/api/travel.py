"""출국자/귀국자 records; status changes flow into person.status and 보류 requests."""

from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from user.app.database import get_db
from user.app.models.travel_record import TravelRecord
from user.app.models.user import User
from user.app.services import travel
from user.app.services.auth import require_scheduler, require_viewer

router = APIRouter(prefix="/travel-records", tags=["travel"])

TravelStatus = Literal["출국자", "보류자", "귀국자"]


class TravelRecordCreate(BaseModel):
	model_config = ConfigDict(extra="forbid")

	military_number: str = Field(min_length=1, max_length=50)
	name: str | None = Field(default=None, max_length=100)
	country: str = Field(min_length=1, max_length=50)
	departure_date: date
	expected_return_date: date | None = None
	actual_return_date: date | None = None
	status: Literal["출국자", "보류자"] | None = None


class TravelStatusUpdate(BaseModel):
	model_config = ConfigDict(extra="forbid")

	status: TravelStatus


class TravelRecordRead(BaseModel):
	id: int
	military_number: str
	name: str
	country: str
	departure_date: date
	expected_return_date: date | None
	actual_return_date: date | None
	status: TravelStatus
	person_status: str
	hold_postponement_id: int | None


def _read(record: TravelRecord) -> TravelRecordRead:
	return TravelRecordRead(
		id=record.id, military_number=record.person_id, name=record.person.name, country=record.country,
		departure_date=record.departure_date, expected_return_date=record.expected_return_date,
		actual_return_date=record.actual_return_date, status=record.status,
		person_status=record.person.status, hold_postponement_id=record.hold_postponement_id,
	)


def _run(db: Session, action):
	try:
		record = action()
		db.commit()
	except travel.TravelPermissionError as error:
		db.rollback()
		raise HTTPException(status.HTTP_403_FORBIDDEN, str(error)) from error
	except LookupError as error:
		db.rollback()
		raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
	except travel.TravelConflictError as error:
		db.rollback()
		raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from error
	except ValueError as error:
		db.rollback()
		raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error
	except Exception:
		db.rollback()
		raise
	db.refresh(record)
	return _read(record)


@router.get("", response_model=list[TravelRecordRead], dependencies=[Depends(require_viewer)])
def list_travel_records(db: Session = Depends(get_db)) -> list[TravelRecordRead]:
	return [_read(record) for record in travel.list_records(db)]


@router.post("", response_model=TravelRecordRead, status_code=status.HTTP_201_CREATED)
def create_travel_record(
	payload: TravelRecordCreate,
	db: Session = Depends(get_db),
	actor: User = Depends(require_scheduler),
) -> TravelRecordRead:
	return _run(db, lambda: travel.create_record(db, actor, **payload.model_dump()))


@router.patch("/{record_id}/status", response_model=TravelRecordRead)
def change_travel_status(
	record_id: int,
	payload: TravelStatusUpdate,
	db: Session = Depends(get_db),
	actor: User = Depends(require_scheduler),
) -> TravelRecordRead:
	return _run(db, lambda: travel.change_status(db, actor, record_id, payload.status))
