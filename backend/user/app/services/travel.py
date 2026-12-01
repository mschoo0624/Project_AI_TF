"""Overseas travel records and their effect on person.status.

출국자 → person.status 'overseas', 보류자 → '보류' (plus a pending hold request),
귀국자 → the status the person had before the trip. Every change recalculates
training, writes an audit row and is committed by the caller as one transaction.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.models.audit_log import AuditLog
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.travel_record import TravelRecord
from user.app.models.user import User
from user.app.services.training_recalculation import recalculate_person

ABROAD, HOLD, RETURNED = "출국자", "보류자", "귀국자"
TRAVEL_STATUSES = (ABROAD, HOLD, RETURNED)
PERSON_STATUS = {ABROAD: "overseas", HOLD: "보류"}
EDITOR_ROLES = {"scheduler", "approver"}
HOLD_TYPES = {"hold", "보류", "법규보류", "방침보류"}
HOLD_CATEGORY = "국외체류"
KST = timezone(timedelta(hours=9))


class TravelPermissionError(Exception):
	pass


class TravelConflictError(Exception):
	pass


def _now() -> datetime:
	return datetime.now(timezone.utc).replace(tzinfo=None)


def _today() -> date:
	return datetime.now(KST).date()


def ensure_can_edit(actor: User) -> None:
	if actor.role not in EDITOR_ROLES:
		raise TravelPermissionError("출입국 기록을 변경할 권한이 없습니다.")


def list_records(db: Session) -> list[TravelRecord]:
	return list(db.scalars(select(TravelRecord).order_by(TravelRecord.departure_date.desc(), TravelRecord.id.desc())).all())


def _ensure_no_other_open_trip(db: Session, person_id: str, record_id: int | None) -> None:
	query = select(TravelRecord.id).where(TravelRecord.person_id == person_id, TravelRecord.status != RETURNED)
	if record_id is not None:
		query = query.where(TravelRecord.id != record_id)
	if db.scalar(query.limit(1)) is not None:
		raise TravelConflictError("이미 귀국 처리되지 않은 출입국 기록이 있습니다.")


def _ensure_hold_request(db: Session, record: TravelRecord, person: Person) -> None:
	if record.hold_postponement_id is not None:
		linked = db.get(Postponement, record.hold_postponement_id)
		if linked is not None and linked.status in {"pending", "approved"}:
			return
	existing = db.scalar(select(Postponement.id).where(
		Postponement.person_id == person.military_number,
		Postponement.status.in_(("pending", "approved")),
		Postponement.type.in_(HOLD_TYPES),
		(Postponement.training_year == person.service_year) | Postponement.training_year.is_(None),
	).limit(1))
	if existing is not None:
		return
	request = Postponement(
		person_id=person.military_number,
		type="hold",
		reason=f"국외 체류 ({record.country}, {record.departure_date.isoformat()} 출국)",
		category=HOLD_CATEGORY,
		status="pending",
		training_year=person.service_year,
		start_date=record.departure_date,
		end_date=record.expected_return_date,
	)
	db.add(request)
	db.flush()
	record.hold_postponement_id = request.id


def _apply_status(db: Session, record: TravelRecord, person: Person, old: str | None, new: str) -> None:
	if new in PERSON_STATUS:
		if old in (None, RETURNED):
			record.previous_person_status = person.status
			if old == RETURNED:
				record.actual_return_date = None
		person.status = PERSON_STATUS[new]
		if new == HOLD:
			_ensure_hold_request(db, record, person)
	else:
		if old in PERSON_STATUS:
			# Leave a status someone else set during the trip untouched.
			if person.status == PERSON_STATUS[old]:
				person.status = record.previous_person_status or "active"
			record.previous_person_status = None
		if record.actual_return_date is None:
			record.actual_return_date = _today()
	record.status = new


def _audit(db: Session, record: TravelRecord, person: Person, actor: User, action: str,
           before: dict, after: dict, summary: str) -> None:
	db.add(AuditLog(
		user_id=actor.id,
		action=action,
		table_name="travel_record",
		record_id=record.id,
		entity_key=person.military_number,
		actor_label=actor.username,
		before_data=json.dumps(before, ensure_ascii=False, sort_keys=True),
		after_data=json.dumps(after, ensure_ascii=False, sort_keys=True),
		created_at=_now(),
		source="화면",
		summary=summary,
		detail=json.dumps({"military_number": person.military_number, "travel_record_id": record.id}, ensure_ascii=False),
	))


def _state(record: TravelRecord | None, person: Person) -> dict:
	return {
		"status": record.status if record else None,
		"person_status": person.status,
		"hold_postponement_id": record.hold_postponement_id if record else None,
	}


def _recalculate(db: Session, person: Person, actor: User, reason: str) -> None:
	recalculate_person(db, person.military_number, 1, reason, actor.username[:100], actor_user_id=actor.id)


def create_record(db: Session, actor: User, *, military_number: str, name: str | None, country: str,
                  departure_date: date, expected_return_date: date | None,
                  actual_return_date: date | None, status: str | None = None) -> TravelRecord:
	ensure_can_edit(actor)
	person = db.get(Person, military_number)
	if person is None:
		raise LookupError("해당 군번의 인원이 없습니다.")
	if name and name.strip() != person.name:
		raise ValueError("군번과 이름이 일치하지 않습니다.")
	if expected_return_date and expected_return_date < departure_date:
		raise ValueError("귀국 예정일은 출국일 이후여야 합니다.")
	if actual_return_date and actual_return_date < departure_date:
		raise ValueError("실제 귀국일은 출국일 이후여야 합니다.")
	target = RETURNED if actual_return_date else (status or ABROAD)
	if target != RETURNED:
		_ensure_no_other_open_trip(db, person.military_number, None)
	before = _state(None, person)
	now = _now()
	record = TravelRecord(
		person_id=person.military_number, country=country.strip(), departure_date=departure_date,
		expected_return_date=expected_return_date, actual_return_date=actual_return_date,
		status=RETURNED, created_at=now, updated_at=now,
	)
	db.add(record)
	db.flush()
	_apply_status(db, record, person, None, target)
	db.flush()
	_recalculate(db, person, actor, "travel_created")
	_audit(db, record, person, actor, "travel.create", before, _state(record, person),
	       f"{person.name} 출입국 기록 등록 ({target})")
	return record


def change_status(db: Session, actor: User, record_id: int, status: str) -> TravelRecord:
	ensure_can_edit(actor)
	record = db.get(TravelRecord, record_id)
	if record is None:
		raise LookupError("출입국 기록을 찾을 수 없습니다.")
	old = record.status
	if old == status:
		return record
	person = db.get(Person, record.person_id)
	if person is None:
		raise LookupError("해당 군번의 인원이 없습니다.")
	if old == RETURNED:
		_ensure_no_other_open_trip(db, person.military_number, record.id)
	before = _state(record, person)
	_apply_status(db, record, person, old, status)
	record.updated_at = _now()
	db.flush()
	_recalculate(db, person, actor, "travel_status_changed")
	_audit(db, record, person, actor, "travel.status", before, _state(record, person),
	       f"{person.name} 출입국 상태 변경 ({old} → {status})")
	return record
