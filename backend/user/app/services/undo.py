"""Undo one approved change (편성·재편성·해제) using what AuditLog recorded. """


from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from user.app.models.assignment import Assignment
from user.app.models.audit_log import AuditLog
from user.app.models.person import Person
from user.app.models.squad import Squad
from user.app.services.assignment import _audit_assignment, formation_group
from user.app.services.person_status import assignment_blockers
from user.app.services.audit import record_change
from user.app.services.formation_designation import designate_for_assignment, restore_on_release

UNDOABLE = ("assign", "move", "release")


@dataclass
class UndoStep:
	military_number: str
	name: str
	from_squad_id: int | None  # 지금 있는 분대 (None = 미편성)
	to_squad_id: int | None  # 되돌린 뒤 분대 (None = 해제)


@dataclass
class Skipped:
	military_number: str
	name: str
	reason: str


@dataclass
class UndoPlan:
	changes: list[AuditLog]
	steps: list[UndoStep] = field(default_factory=list)
	skipped: list[Skipped] = field(default_factory=list)
	already: int = 0  # 앞선 되돌리기에서 이미 되돌린 인원


def changes_for(db: Session, trace_id: str) -> list[AuditLog]:
	return list(db.scalars(
		select(AuditLog).where(AuditLog.trace_id == trace_id, AuditLog.action.in_(UNDOABLE))
		.order_by(AuditLog.id)
	).all())


def _items(change: AuditLog) -> list[dict[str, object]]:
	try:
		detail = json.loads(change.detail) if change.detail else []
	except json.JSONDecodeError:
		return []
	return [item for item in detail if isinstance(item, dict) and "military_number" in item] if isinstance(detail, list) else []


def _already_undone(db: Session, trace_id: str) -> set[str]:
	"""앞선 되돌리기에서 이미 되돌린 인원. 남은 인원만 마저 되돌릴 수 있게 한다."""
	done = db.scalars(select(AuditLog).where(AuditLog.trace_id == trace_id, AuditLog.action == "undo")).all()
	return {str(item["military_number"]) for change in done for item in _items(change)}


def plan_undo(db: Session, trace_id: str, label: Callable[[int], str]) -> UndoPlan:
	"""What undoing this approval would do now. Changes nothing.

	원래 분대 복귀에도 현재 편성 자격과 군별·인원 구분·직책 일치를 검사한다.
	이후 변경된 사람, 원래 분대가 없어진 경우 및 현재 편성 불가 인원은 건너뛴다.
	"""
	plan = UndoPlan(changes_for(db, trace_id))
	already = _already_undone(db, trace_id)
	returning_groups = {}
	for change in plan.changes:
		for item in _items(change):
			number = str(item["military_number"])
			if number in already:
				plan.already += 1
				continue
			person = db.get(Person, number)
			name = str(item.get("name") or number)
			if person is None:
				plan.skipped.append(Skipped(number, name, "인원 정보가 삭제됨"))
				continue
			after = item.get("squad_id") if change.action in ("assign", "move") else None
			if person.squad_id != after:
				now = label(person.squad_id) if person.squad_id is not None else "미편성"
				plan.skipped.append(Skipped(number, person.name, f"이후 다시 바뀜 (지금 {now})"))
				continue
			back = item.get("from_squad_id") if change.action == "move" else item.get("squad_id")
			if change.action == "assign" or back is None:
				# 편성을 되돌리거나, 미편성이던 사람을 옮긴 것을 되돌리면 해제한다.
				plan.steps.append(UndoStep(number, person.name, person.squad_id, None))
				continue
			reason = _cannot_return(db, back)
			if not reason:
				reason = assignment_blockers(db, [person]).get(number)
			if not reason:
				groups = returning_groups.setdefault(back, {
					formation_group(member) for member in db.scalars(
						select(Person).where(Person.squad_id == back))
					if member.military_number != number
				})
				if groups and groups != {formation_group(person)}:
					reason = "원래 분대와 군별 호환성·인원 구분·직책 불일치"
				else:
					groups.add(formation_group(person))
			if reason:
				plan.skipped.append(Skipped(number, person.name, reason))
				continue
			plan.steps.append(UndoStep(number, person.name, person.squad_id, int(back)))
	return plan


def _cannot_return(db: Session, squad_id: object) -> str | None:
	if not isinstance(squad_id, int):
		return "원래 분대가 기록되지 않음"
	if db.get(Squad, squad_id) is None:
		return "원래 분대가 삭제됨"
	return None


def apply_undo(
	db: Session, trace_id: str, label: Callable[[int], str], *,
	actor_user_id: int | None = None, actor_label: str = "copilot undo",
) -> UndoPlan:
	"""Re-plan on current data and apply it atomically. Raises ValueError when nothing can be undone."""
	plan = plan_undo(db, trace_id, label)
	if not plan.changes:
		raise ValueError("되돌릴 변경 기록이 없습니다.")
	if not plan.steps:
		raise ValueError("되돌릴 수 있는 인원이 없습니다. 모두 이후에 다시 바뀌었거나 원래 분대가 없어졌습니다.")
	try:
		returning = []
		for step in plan.steps:
			person = db.get(Person, step.military_number)
			db.execute(delete(Assignment).where(Assignment.person_id == step.military_number))
			person.squad_id = step.to_squad_id
			if step.to_squad_id is not None:
				returning.append(person)
				db.add(Assignment(person_id=step.military_number, squad_id=step.to_squad_id,
					assigned_date=date.today(), status="assigned"))
				designate_for_assignment(db, person, step.to_squad_id, actor_user_id, actor_label)
			elif step.from_squad_id is not None:
				restore_on_release(db, person, step.from_squad_id, actor_user_id, actor_label)
		record_change(db, "undo", f"되돌리기 {len(plan.steps)}명 ({', '.join(change.summary or change.action for change in plan.changes)})", [
			{"military_number": step.military_number, "name": step.name,
				"from_squad_id": step.from_squad_id, "squad_id": step.to_squad_id, "reverts": [change.id for change in plan.changes]}
			for step in plan.steps
		])
		if returning:
			_audit_assignment(db, actor_user_id, actor_label, "assignment.undo",
			                  {"trace_id": trace_id}, {"trace_id": trace_id}, returning)
		db.commit()
	except Exception:
		db.rollback()
		raise
	return plan
