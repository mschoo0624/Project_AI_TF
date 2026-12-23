"""채팅으로 결재(보류·연기 승인/반려/취소)와 전입 확정/반려를 하는 제안.

제안 단계는 읽기만 한다. [승인]을 누르면 apply_decisions가 **기존 API의 처리 함수**(api/postponements.py,
api/transfers.py)를 그대로 호출한다. 검증·재계산·변경 기록은 화면에서 처리할 때와 똑같다(여기서 따로 만들지 않는다).
"""

from __future__ import annotations

from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.api import postponements as postponement_api
from user.app.api import transfers as transfer_api
from user.app.copilot.approvals import TYPE_NAMES, PendingPostponementsArgs, pending_items
from user.app.copilot.common import ToolResult
from user.app.copilot.schemas import PlannedDecision, Proposal, Suggestion, UiAction
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.transfer_intake import TransferIntake
from user.app.models.user import User

Decision = Literal["approve", "reject", "revoke"]
DECISION_NAMES = {"approve": "승인", "reject": "반려", "revoke": "승인 취소"}
SHOWN = 8


class DecideArgs(BaseModel):
	model_config = ConfigDict(extra="forbid")

	action: Decision = Field(description="approve=승인, reject=반려, revoke=이미 승인한 것을 취소")
	kind: Literal["보류", "연기"] | None = Field(default=None, description="신청 종류. 말하지 않으면 둘 다")
	name: str | None = Field(default=None, description="신청자 이름")
	military_number: str | None = Field(default=None, description="신청자 군번")


class DecideTransferArgs(BaseModel):
	model_config = ConfigDict(extra="forbid")

	action: Literal["approve", "reject"] = Field(description="approve=전입 확정(등록·자동 편성), reject=반려")
	name: str | None = Field(default=None, description="전입자 이름")
	military_number: str | None = Field(default=None, description="전입자 군번")


def _who(person: Person | None, number: str) -> str:
	return person.name if person is not None else number


def _matches(person: Person | None, number: str, name: str | None, military_number: str | None) -> bool:
	if military_number:
		return number == military_number
	return name is None or (person is not None and person.name == name)


def _decision_marks(action: Decision, count: int) -> str:
	return f"{DECISION_NAMES[action]} {count}건"


def propose_postponement_decision(db: Session, args: DecideArgs) -> ToolResult:
	targeted = bool(args.name or args.military_number)
	if args.action == "revoke":
		if not targeted:
			return ToolResult("승인을 취소할 사람의 이름이나 군번을 알려 주세요. 예: \"정태윤 연기 승인 취소해줘\"")
		rows = list(db.scalars(select(Postponement).where(Postponement.status == "approved").order_by(Postponement.id)).all())
		rows = [row for row in rows if args.kind is None or TYPE_NAMES.get(row.type, row.type) == args.kind]
		people = {p.military_number: p for p in db.scalars(select(Person).where(
			Person.military_number.in_({row.person_id for row in rows}))).all()} if rows else {}
		candidates = [(row, "승인됨") for row in rows if _matches(people.get(row.person_id), row.person_id, args.name, args.military_number)]
		empty = "승인된 보류·연기 신청이 없어요."
	else:
		items, people = pending_items(db, PendingPostponementsArgs(kind=args.kind))
		candidates = [(row, state) for row, state, _ in items
			if _matches(people.get(row.person_id), row.person_id, args.name, args.military_number)]
		empty = "결재 대기 중인 보류·연기 신청이 없어요."
	if targeted:
		# 그 사람 것이 없을 뿐인데 "신청이 없어요"라고 하면 대기 건이 하나도 없는 것처럼 읽힌다.
		who = args.military_number or args.name
		known = db.scalars(select(Person.military_number).where(
			Person.military_number == args.military_number if args.military_number else Person.name == args.name
		).limit(1)).first()
		state = "승인된" if args.action == "revoke" else "결재 대기 중인"
		empty = f"'{who}'의 {state} 보류·연기 신청이 없어요." if known else f"'{who}'인 인원을 찾지 못했어요."
	notes: list[str] = []
	if args.action == "approve" and not targeted:
		# 사람을 가리키지 않고 한꺼번에 승인할 때는 서류 근거가 충족된 것만 올린다.
		ready = [item for item in candidates if item[1] == "근거 충족"]
		if len(ready) < len(candidates):
			notes.append(f"서류 근거가 충족되지 않은 {len(candidates) - len(ready)}건은 제외했어요.")
		candidates = ready
		empty = "서류 근거가 충족된 결재 대기 신청이 없어요."
	if not candidates:
		return ToolResult(empty)
	if args.action == "reject" and not targeted and args.kind is None:
		return ToolResult("반려는 한꺼번에 하지 않아요. 사람(이름·군번)이나 종류(보류·연기)를 함께 말씀해 주세요. 예: \"정태윤 연기 반려해줘\"")

	# 채팅 카드는 신청 ID만 전달하므로 문서 검토 버전이나 승인 기간을 대신 확정할 수 없다.
	decisions = [PlannedDecision(id=row.id, person_id=row.person_id, name=_who(people.get(row.person_id), row.person_id),
		label=f"{TYPE_NAMES.get(row.type, row.type)} · {(row.reason or '사유 없음').strip()[:20]} · {state}")
		for row, state in candidates if args.action != "approve" or (
			not row.classifier_submission_id and row.start_date and row.end_date and row.start_date <= row.end_date)]
	if len(decisions) < len(candidates):
		notes.append(f"추가 확인이 필요한 {len(candidates) - len(decisions)}건은 제외했어요. 승인 적용 시작일과 종료일을 확인하고, "
			"제출 서류가 연결된 신청은 검토함에서 승인해 주세요.")
		if not decisions:
			return ToolResult("\n".join(notes))
	title = f"보류·연기 신청 {_decision_marks(args.action, len(decisions))}"
	preview = "\n".join(f"· {item.name}({item.person_id}) {item.label}" for item in decisions[:SHOWN])
	more = f"\n외 {len(decisions) - SHOWN}건" if len(decisions) > SHOWN else ""
	extra = "\n" + "\n".join(notes) if notes else ""
	return ToolResult(
		f"{title}을(를) 제안해요. 아래 카드에서 확인하고 [승인]을 눌러야 처리돼요.\n{preview}{more}{extra}",
		proposal=Proposal(kind="decide_postponement", title=title, decision=args.action, decisions=decisions, notes=notes),
		conditions=[DECISION_NAMES[args.action], *([args.kind] if args.kind else []), *([args.name] if args.name else [])],
	)


def propose_transfer_decision(db: Session, args: DecideTransferArgs) -> ToolResult:
	rows = list(db.scalars(select(TransferIntake).where(TransferIntake.status == "pending").order_by(TransferIntake.id)).all())
	rows = [row for row in rows if (row.military_number == args.military_number if args.military_number
		else args.name is None or row.person_details.get("name") == args.name)]
	if not rows:
		return ToolResult("결재 대기 중인 전입 신청이 없어요." if not (args.name or args.military_number)
			else "그 사람의 대기 중인 전입 신청을 찾지 못했어요.")
	if args.action == "reject" and not (args.name or args.military_number):
		return ToolResult("전입 반려는 한꺼번에 하지 않아요. 이름이나 군번을 함께 말씀해 주세요. 예: \"홍길동 전입 반려해줘\"")
	verb = "확정" if args.action == "approve" else "반려"
	decisions = [PlannedDecision(id=row.id, person_id=row.military_number, name=str(row.person_details.get("name") or row.military_number),
		label=f"{row.person_details.get('branch', '')} {row.person_details.get('rank', '')}".strip() or "전입 신청") for row in rows]
	title = f"전입 신청 {len(decisions)}건 {verb}"
	notes = ["확정하면 접수된 소속으로 등록하고, 배정 가능한 분대가 있으면 1순위 분대에 편성해요."] if args.action == "approve" else []
	preview = "\n".join(f"· {item.name}({item.person_id}) {item.label}" for item in decisions[:SHOWN])
	more = f"\n외 {len(decisions) - SHOWN}건" if len(decisions) > SHOWN else ""
	return ToolResult(
		f"{title}을(를) 제안해요. 아래 카드에서 [승인]을 눌러야 처리돼요.\n{preview}{more}",
		proposal=Proposal(kind="decide_transfer", title=title, decision=args.action, decisions=decisions, notes=notes),
		conditions=["전입", verb, *([args.name] if args.name else [])],
	)


def apply_decisions(db: Session, kind: str, decision: str, ids: list[int], actor: User) -> str:
	"""[승인]을 누른 결재를 기존 처리 함수로 하나씩 실행한다. 일부가 실패해도 나머지는 처리하고 결과를 알린다."""
	if not ids:
		raise ValueError("처리할 신청이 없습니다.")
	done, failed = 0, []
	for item_id in dict.fromkeys(ids):
		try:
			if kind == "decide_postponement" and decision == "approve":
				postponement_api.approve_postponement(item_id, payload=None, db=db, actor=actor)
			elif kind == "decide_postponement" and decision == "reject":
				postponement_api.reject_postponement(item_id, payload=None, db=db, actor=actor)
			elif kind == "decide_postponement" and decision == "revoke":
				postponement_api.revoke_postponement(item_id, db=db, actor=actor)
			elif kind == "decide_transfer" and decision == "approve":
				transfer_api.confirm_transfer_intake(item_id, payload=None, db=db, actor=actor)
			elif kind == "decide_transfer" and decision == "reject":
				transfer_api.reject_transfer_intake(item_id, db=db, actor=actor)
			else:
				raise ValueError("알 수 없는 처리입니다.")
			done += 1
		except HTTPException as error:
			db.rollback()
			if isinstance(error.detail, dict) and error.detail.get("code") == "review_warning_unacknowledged":
				failed.append(f"{item_id}번: 전입 화면에서 고발 검토 경고를 확인한 뒤 등록해 주세요.")
			else:
				failed.append(f"{item_id}번: {error.detail}")
	name = "전입 " if kind == "decide_transfer" else "보류·연기 "
	verb = {"approve": "승인" if kind == "decide_postponement" else "확정", "reject": "반려", "revoke": "승인 취소"}[decision]
	if not done:
		raise ValueError(f"{name}신청을 처리하지 못했어요. {'; '.join(failed[:3])}")
	message = f"{name}신청 {done}건을 {verb}했습니다."
	return message + (f" {len(failed)}건은 처리하지 못했어요({'; '.join(failed[:3])})." if failed else "")


class PendingTransfersArgs(BaseModel):
	model_config = ConfigDict(extra="forbid")


def list_pending_transfers(db: Session, args: PendingTransfersArgs) -> ToolResult:
	"""전입 확인 대기 목록(읽기 전용). 확정·반려는 목록 아래 버튼에서 제안 카드로 이어 간다."""
	rows = list(db.scalars(select(TransferIntake).where(TransferIntake.status == "pending").order_by(TransferIntake.id)).all())
	if not rows:
		return ToolResult("전입 확인 대기 중인 신청이 없어요.", conditions=["전입", "확인 대기"])
	lines = []
	for row in rows[:SHOWN]:
		details = row.person_details
		lines.append(f"· {details.get('name') or row.military_number}({row.military_number}) "
			f"{details.get('branch', '')} {details.get('rank', '')}".rstrip() + f" — 신청 {row.submitted_at:%m/%d}")
	more = f"\n외 {len(rows) - SHOWN}건" if len(rows) > SHOWN else ""
	steps = [Suggestion(label=f"{row.person_details.get('name') or row.military_number} 확정", prompt=f"{row.military_number} 전입 확정해줘")
		for row in rows[:3]]
	if len(rows) > 1:
		steps.append(Suggestion(label=f"{len(rows)}건 모두 확정", prompt="전입 신청 모두 확정해줘"))
	return ToolResult(f"전입 확인 대기 신청은 {len(rows)}건이에요.\n" + "\n".join(lines) + more
		+ "\n확정하면 인원으로 등록하고 배정 가능한 분대가 있으면 자동 편성해요. 아래 버튼을 누르면 제안 카드가 나와요.",
		# 다른 목록 답변처럼 오른쪽 화면도 같이 연다: 편성인원목록의 전입 탭에서 이 신청들을 강조한다.
		[UiAction(type="navigate", tab="roster", subtab="transfers"),
		 UiAction(type="highlight", tab="roster", subtab="transfers", ids=[row.military_number for row in rows])],
		conditions=["전입", "확인 대기"], suggestions=steps)
