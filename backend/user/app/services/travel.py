"""Overseas travel records and their effect on person.status.

국외 체류 중 → person.status 'overseas', 확정한 보류 → '보류', 귀국·해소 → 출국 전 상태.
상태는 직접 고르지 않고 입력한 날짜와 확정한 처리(travel_tasks)로 정해집니다.
Every change recalculates training, writes an audit row and is committed by the caller as one transaction.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.models.audit_log import AuditLog
from user.app.models.person import Person
from user.app.models.travel import TravelAttachment, TravelDecision, TravelLog
from user.app.models.travel_record import TravelRecord
from user.app.models.user import User
from user.app.services import travel_rules as rules
from user.app.services.training_recalculation import recalculate_person

ABROAD, HOLD, RETURNED = "출국자", "보류자", "귀국자"
TRAVEL_STATUSES = (ABROAD, HOLD, RETURNED)
PERSON_STATUS = {ABROAD: "overseas", HOLD: "보류"}
EDITOR_ROLES = {"scheduler", "approver"}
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


def person_records(db: Session, person_id: str) -> list[TravelRecord]:
	return list(db.scalars(select(TravelRecord).where(TravelRecord.person_id == person_id)
	                       .order_by(TravelRecord.departure_date, TravelRecord.id)).all())


def sync_person(db: Session, person_id: str, today: date | None = None) -> None:
	"""기록과 확정한 보류에 맞춰 기록 상태와 person.status를 다시 정합니다."""
	today = today or _today()
	person = db.get(Person, person_id)
	records = person_records(db, person_id)
	# previous_person_status가 있는 기록이 '지금 출입국 때문에 상태를 바꿔 둔' 기록입니다.
	holder = next((row for row in records if row.previous_person_status is not None), None)
	applied = PERSON_STATUS.get(holder.status) if holder else None

	holds = set(db.scalars(select(TravelDecision.record_id).where(
		TravelDecision.person_id == person_id, TravelDecision.type == "hold", TravelDecision.status == "active")))
	for chain in rules.build_chains(records):
		held = bool(holds & chain.record_ids)
		for row in chain.records:
			if held and row is chain.records[-1]:
				row.status = HOLD
			else:
				row.status = RETURNED if row.actual_return_date else ABROAD

	cause = next((row for row in records if row.status == HOLD), None) or next(
		(row for row in records if row.kind == "stay" and row.actual_return_date is None
		 and row.departure_date <= today), None)
	target = PERSON_STATUS[cause.status] if cause else None

	if holder is not None:
		if person.status != applied:
			# Leave a status someone else set during the trip untouched.
			if target is None:
				holder.previous_person_status = None
			return
		person.status = holder.previous_person_status
		holder.previous_person_status = None
	if target is not None:
		cause.previous_person_status = person.status or "active"
		person.status = target


def snapshot(person: Person, records: list[TravelRecord]) -> dict:
	return {"person_status": person.status,
	        "records": {str(row.id): {"status": row.status, "departure_date": row.departure_date.isoformat(),
	                                  "actual_return_date": row.actual_return_date.isoformat() if row.actual_return_date else None}
	                    for row in records}}


def audit(db: Session, person_id: str, record_id: int, actor: str, actor_id: int | None, action: str,
          before: dict, summary: str) -> None:
	person = db.get(Person, person_id)
	db.add(AuditLog(
		user_id=actor_id,
		action=action,
		table_name="travel_record",
		record_id=record_id,
		entity_key=person_id,
		actor_label=actor,
		before_data=json.dumps(before, ensure_ascii=False, sort_keys=True),
		after_data=json.dumps(snapshot(person, person_records(db, person_id)), ensure_ascii=False, sort_keys=True),
		created_at=_now(),
		source="화면",
		summary=summary,
		detail=json.dumps({"military_number": person_id, "travel_record_id": record_id}, ensure_ascii=False),
	))


def add_log(db: Session, person_id: str, actor: str, summary: str) -> None:
	db.add(TravelLog(person_id=person_id, actor=actor[:100], summary=summary))


def _describe(record: TravelRecord) -> str:
	return (f"{rules.KIND_LABELS[record.kind]} {record.departure_date} ~ "
	        f"{record.actual_return_date or '진행 중'} ({record.source})")


def _check_dates(departure: date, expected: date | None, actual: date | None) -> None:
	if expected and expected < departure:
		raise ValueError("귀국 예정일은 출국일 이후여야 합니다.")
	if actual and actual < departure:
		raise ValueError("실제 귀국일은 출국일 이후여야 합니다.")
	if actual and actual > _today():
		raise ValueError("실제 귀국일에는 지난 날짜나 오늘만 입력하세요. 예정일은 귀국 예정일에 입력하세요.")


def _ensure_no_conflict(db: Session, person_id: str, kind: str, departure: date, actual: date | None,
                        record_id: int | None = None) -> None:
	end = actual or date.max
	for row in person_records(db, person_id):
		if row.id == record_id or row.kind != kind:
			continue
		if actual is None and row.actual_return_date is None:
			raise TravelConflictError("이미 귀국 처리되지 않은 출입국 기록이 있습니다.")
		# 귀국한 날 다시 출국하는 경우처럼 하루가 맞닿는 것은 허용합니다.
		if row.departure_date == departure or (departure < (row.actual_return_date or date.max) and row.departure_date < end):
			raise TravelConflictError(
				f"같은 구분의 기존 기록({row.departure_date} ~ {row.actual_return_date or '진행 중'})과 기간이 겹칩니다.")


def _apply_change(db: Session, person_id: str, actor: User, reason: str) -> None:
	db.flush()
	sync_person(db, person_id)
	db.flush()
	recalculate_person(db, person_id, 1, reason, actor.username[:100], actor_user_id=actor.id)


def create_record(db: Session, actor: User, *, military_number: str, name: str | None = None, **values) -> TravelRecord:
	ensure_can_edit(actor)
	person = db.get(Person, military_number)
	if person is None:
		raise LookupError("해당 군번의 인원이 없습니다.")
	if name and name.strip() != person.name:
		raise ValueError("군번과 이름이 일치하지 않습니다.")
	kind = values.get("kind", "stay")
	departure, actual = values["departure_date"], values.get("actual_return_date")
	_check_dates(departure, values.get("expected_return_date"), actual)
	_ensure_no_conflict(db, military_number, kind, departure, actual)
	before = snapshot(person, person_records(db, military_number))
	record = TravelRecord(person_id=military_number, **values)
	db.add(record)
	_apply_change(db, military_number, actor, "travel_created")
	add_log(db, military_number, actor.username, f"기록 등록: {_describe(record)}")
	audit(db, military_number, record.id, actor.username, actor.id, "travel.create", before,
	      f"{person.name} 출입국 기록 등록")
	return record


def update_record(db: Session, actor: User, record_id: int, *, military_number: str, name: str | None = None,
                  **values) -> TravelRecord:
	ensure_can_edit(actor)
	record = db.get(TravelRecord, record_id)
	if record is None:
		raise LookupError("출입국 기록을 찾을 수 없습니다.")
	person = db.get(Person, record.person_id)
	has_decision = db.scalar(select(TravelDecision.id).where(TravelDecision.record_id == record_id).limit(1))
	if military_number != record.person_id or (has_decision and values.get("kind", record.kind) != record.kind):
		raise ValueError("대상자나, 확정 이력이 있는 기록의 구분은 바꿀 수 없습니다.")
	departure, actual = values["departure_date"], values.get("actual_return_date")
	_check_dates(departure, values.get("expected_return_date"), actual)
	_ensure_no_conflict(db, record.person_id, values.get("kind", record.kind), departure, actual, record_id)
	changes = [f"{key}: {getattr(record, key)} → {value}" for key, value in values.items()
	           if getattr(record, key) != value]
	if not changes:
		return record
	before = snapshot(person, person_records(db, record.person_id))
	for key, value in values.items():
		setattr(record, key, value)
	record.updated_at = _now()
	_apply_change(db, record.person_id, actor, "travel_updated")
	add_log(db, record.person_id, actor.username, f"기록 정정 #{record_id}: " + ", ".join(changes))
	audit(db, record.person_id, record.id, actor.username, actor.id, "travel.update", before,
	      f"{person.name} 출입국 기록 정정")
	return record


def delete_record(db: Session, actor: User, record_id: int) -> str:
	ensure_can_edit(actor)
	record = db.get(TravelRecord, record_id)
	if record is None:
		raise LookupError("출입국 기록을 찾을 수 없습니다.")
	if db.scalar(select(TravelDecision.id).where(TravelDecision.record_id == record_id).limit(1)):
		raise TravelConflictError("연기·보류 처리 이력이 있는 기록은 삭제할 수 없습니다. 내용을 정정하세요.")
	if db.scalar(select(TravelAttachment.id).where(TravelAttachment.record_id == record_id).limit(1)):
		raise TravelConflictError("첨부파일이 있는 기록입니다. 첨부파일을 먼저 삭제하세요.")
	person_id = record.person_id
	person = db.get(Person, person_id)
	before = snapshot(person, person_records(db, person_id))
	# 이 기록이 바꿔 둔 인원 상태는 지우기 전에 돌려놓습니다.
	if record.previous_person_status is not None and person.status == PERSON_STATUS.get(record.status):
		person.status = record.previous_person_status
	add_log(db, person_id, actor.username, f"기록 삭제: {_describe(record)}")
	db.delete(record)
	_apply_change(db, person_id, actor, "travel_deleted")
	audit(db, person_id, record_id, actor.username, actor.id, "travel.delete", before,
	      f"{person.name} 출입국 기록 삭제")
	return person_id
