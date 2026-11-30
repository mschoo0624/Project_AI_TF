"""고발장: 작성 근거 보기, 저장된 고발장 목록, 초안 만들기(제안 → [승인] → 저장).

팀이 만든 서비스(services/prosecution_draft.py, services/prosecution_documents.py)를 그대로 호출한다.
초안 채우기 규칙은 화면(frontend/src/features/prosecution/draft.ts의 applySources)과 같다. 화면에서 규칙을 바꾸면 여기도 맞춰야 한다.
저장은 화면에서 저장할 때와 같은 create_document를 거치므로 대상 자격·근거 변경 검사도 똑같이 적용된다.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone, timedelta

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.api.reservists import list_prosecution_targets
from user.app.copilot.common import ToolResult
from user.app.copilot.schemas import PlannedDecision, Proposal, Suggestion
from user.app.models.person import Person
from user.app.models.user import User
from user.app.schemas.prosecution_document import FIELDS, DraftCreate
from user.app.services import prosecution_documents
from user.app.services.prosecution_draft import draft_sources

KST = timezone(timedelta(hours=9))
SHOWN = 8
DEFAULT_LAW = "예비군법 제15조 (세부 적용 조항 확인 필요)"


class ProsecutionPersonArgs(BaseModel):
	model_config = ConfigDict(extra="forbid")

	name: str | None = Field(default=None, description="대상자 이름")
	military_number: str | None = Field(default=None, description="대상자 군번")


class ProsecutionDocumentsArgs(BaseModel):
	model_config = ConfigDict(extra="forbid")


def _find(db: Session, args: ProsecutionPersonArgs) -> list[Person]:
	if args.military_number:
		person = db.get(Person, args.military_number.strip())
		return [person] if person else []
	name = (args.name or "").strip()
	exact = list(db.scalars(select(Person).where(Person.name == name)).all())
	if exact or len(name) < 3:
		return exact
	return list(db.scalars(select(Person).where(Person.name == name[:-1])).all())  # "홍길동은" 같은 조사


def _one(db: Session, args: ProsecutionPersonArgs) -> Person | ToolResult:
	if not (args.name or args.military_number):
		return ToolResult("누구의 고발장인지 이름이나 군번을 알려 주세요. 예: \"정태윤 고발장 초안 만들어줘\"")
	people = _find(db, args)
	if not people:
		return ToolResult(f"'{args.military_number or args.name}'인 인원을 찾지 못했어요.")
	if len(people) > 1:
		listed = ", ".join(f"{person.name}({person.military_number})" for person in people[:5])
		return ToolResult(f"같은 이름이 {len(people)}명 있어요: {listed}. 군번으로 다시 말씀해 주세요.")
	return people[0]


def _training_line(record: dict) -> str:
	dates = ", ".join(record["dates"]) or "훈련일 미확인"
	return f"{dates} / {record['training_type']} {record['training_round']}차 / {record['service_year']}년차"


def _time(value: str) -> str:
	moment = datetime.fromisoformat(value).astimezone(KST)
	return f"{moment.year}. {moment.month}. {moment.day}. {moment:%H:%M:%S}"


def _facts(records: list[dict]) -> str:
	"""화면의 trainingFacts와 같은 문장: 선택한 훈련마다 한 줄."""
	lines = []
	for record in records:
		parts = [
			_training_line(record),
			f"일정명: {record['schedule_title']}" if record.get("schedule_title") else "",
			f"훈련연도: {record['training_year']}년" if record.get("training_year") is not None else "",
			f"출결: {record['attendance_status']}",
			f"이수시간: {record['completed_hours']}시간" if record.get("completed_hours") is not None else "",
			f"일정 인정시간 상한: {record['scheduled_hours']}시간" if record.get("scheduled_hours") is not None else "",
			f"확정자: {record['confirmed_by']}",
			f"확정일시: {_time(record['confirmed_at'])}" if record.get("confirmed_at") else "",
		]
		lines.append(" / ".join(part for part in parts if part))
	return "\n".join(lines)


def build_fields(sources: dict, today: date | None = None) -> dict[str, str]:
	"""화면의 applySources와 같은 초안: 근거 훈련 전체를 선택한 상태."""
	today = today or datetime.now(KST).date()
	person = sources["person"]
	records = sources["records"]
	dates = sorted({day for record in records for day in record["dates"]})
	fields = {key: "" for key in FIELDS}
	fields.update({key: str(value) for key, value in person.items() if key in FIELDS})
	fields.update(
		period=", ".join(dates),
		summary=_facts(records),
		date=f"{today.year}년 {today.month}월 {today.day}일",
		offense="예비군 훈련 불참",
		law=DEFAULT_LAW,
		reason=f"{person['name']}의 선택한 훈련에서 무단불참으로 확정된 기록을 근거로 고발을 검토합니다.\n"
			"소집통지서 전달 및 불참 사유 등 제출 근거를 확인하여 내용을 보완하십시오.",
	)
	return fields


def _saved_for(db: Session, person_id: str) -> list[dict]:
	return [item for item in prosecution_documents.list_documents(db) if item["person_id"] == person_id]


def show_prosecution_basis(db: Session, args: ProsecutionPersonArgs) -> ToolResult:
	"""고발장 작성 근거(읽기 전용). 사람을 말하지 않으면 고발 검토 대상 전체를 보여 준다."""
	if not (args.name or args.military_number):
		targets = list_prosecution_targets(db)
		if not targets:
			return ToolResult("고발 검토 대상이 없어요. 무단불참 규칙에 해당하는 인원이 없습니다.", conditions=["고발장", "작성 근거"])
		lines = [f"· {item['name']}({item['military_number']}) — {item['prosecution_reason'] or '사유 미확인'}" for item in targets[:SHOWN]]
		more = f"\n외 {len(targets) - SHOWN}명" if len(targets) > SHOWN else ""
		steps = [Suggestion(label=f"{item['name']} 근거", prompt=f"{item['military_number']} 고발장 작성 근거 보여줘") for item in targets[:3]]
		return ToolResult(f"고발 검토 대상은 {len(targets)}명이에요. 사람을 고르면 근거 훈련과 초안을 이어서 볼 수 있어요.\n"
			+ "\n".join(lines) + more, conditions=["고발장", "작성 근거"], suggestions=steps)
	found = _one(db, args)
	if isinstance(found, ToolResult):
		return found
	sources = draft_sources(db, found)
	head = f"{found.name}({found.military_number})"
	if not sources["is_target"]:
		return ToolResult(f"{head}은(는) 지금 고발 검토 대상이 아니에요. 고발장은 대상자에게만 작성할 수 있어요.", conditions=["고발장"])
	reasons = "; ".join(sources["reasons"]) or "사유 미확인"
	records = sources["records"]
	if not records:
		return ToolResult(f"{head}은(는) 고발 검토 대상({reasons})이지만, 고발장 근거로 쓸 수 있는 불참 훈련 기록이 아직 없어요. "
			"(확정되지 않았거나 훈련일이 지나지 않은 기록은 제외돼요.)", conditions=["고발장", found.name])
	lines = [f"· {_training_line(record)} — {record['attendance_status']}, 확정 {record['confirmed_by']}" for record in records[:SHOWN]]
	more = f"\n외 {len(records) - SHOWN}건" if len(records) > SHOWN else ""
	saved = _saved_for(db, found.military_number)
	note = f"\n이미 저장된 고발장이 {len(saved)}건 있어요." if saved else ""
	return ToolResult(f"{head} 고발 검토 사유: {reasons}\n근거가 되는 불참 훈련 {len(records)}건:\n" + "\n".join(lines) + more + note,
		conditions=["고발장", "작성 근거", found.name],
		suggestions=[Suggestion(label="고발장 초안 만들기", prompt=f"{found.military_number} 고발장 초안 만들어줘"),
			Suggestion(label=f"{found.name} 정보", prompt=f"{found.military_number} 정보 보여줘")])


def list_prosecution_documents(db: Session, args: ProsecutionDocumentsArgs) -> ToolResult:
	items = prosecution_documents.list_documents(db)
	if not items:
		return ToolResult("저장된 고발장이 없어요.", conditions=["고발장", "저장됨"])
	lines = [f"· {item['name'] or item['person_id']}({item['person_id']}) 문서번호 {item['document_number'] or '미입력'}"
		f" — 수정 {_time(item['updated_at'])}" for item in items[:SHOWN]]
	more = f"\n외 {len(items) - SHOWN}건" if len(items) > SHOWN else ""
	return ToolResult(f"저장된 고발장은 {len(items)}건이에요.\n" + "\n".join(lines) + more
		+ "\n내용을 고치거나 인쇄하는 것은 고발대상자 화면에서 해요.",
		conditions=["고발장", "저장됨"], suggestions=[Suggestion(label="고발장 현황 엑셀로", prompt="고발장 현황 엑셀로 줘")])


def propose_prosecution_draft(db: Session, args: ProsecutionPersonArgs) -> ToolResult:
	"""초안 제안. [승인]을 누르면 그때의 최신 근거로 초안을 만들어 저장한다. 문서번호·경찰서·고발인 정보 등은 비워 두고 화면에서 채운다."""
	found = _one(db, args)
	if isinstance(found, ToolResult):
		return found
	sources = draft_sources(db, found)
	head = f"{found.name}({found.military_number})"
	if not sources["is_target"]:
		return ToolResult(f"{head}은(는) 지금 고발 검토 대상이 아니라서 고발장을 만들 수 없어요.", conditions=["고발장", found.name])
	records = sources["records"]
	if not records:
		return ToolResult(f"{head}은(는) 고발장 근거로 쓸 수 있는 불참 훈련 기록이 아직 없어요. 근거 보기로 확인해 주세요.",
			conditions=["고발장", found.name])
	if len(records) > 100:
		return ToolResult("근거 훈련이 100건을 넘어 한 고발장에 담을 수 없어요. 고발대상자 화면에서 나누어 작성해 주세요.")
	fields = build_fields(sources)
	if len(fields["summary"]) > 6000 or len(fields["period"]) > 1500:
		return ToolResult("근거 내용이 한 고발장의 저장 한도를 넘어요. 고발대상자 화면에서 훈련을 나누어 작성해 주세요.")
	saved = _saved_for(db, found.military_number)
	notes = ["문서번호, 수신 경찰서, 고발인 정보, 소집통지서 전달 내용은 비워 둬요. 저장한 뒤 고발대상자 화면에서 채워 주세요."]
	if saved:
		notes.append(f"이미 저장된 고발장이 {len(saved)}건 있어요. 승인하면 새 고발장이 하나 더 만들어져요.")
	label = f"근거 불참 훈련 {len(records)}건 · 훈련기간 {fields['period'] or '미확인'}"
	preview = "\n".join(f"· {_training_line(record)}" for record in records[:SHOWN])
	more = f"\n외 {len(records) - SHOWN}건" if len(records) > SHOWN else ""
	title = f"{found.name} 고발장 초안 저장"
	return ToolResult(
		f"{title}을(를) 제안해요. 아래 카드에서 확인하고 [승인]을 눌러야 저장돼요.\n{preview}{more}\n" + "\n".join(notes),
		proposal=Proposal(kind="draft_prosecution", title=title, person_id=found.military_number,
			decisions=[PlannedDecision(id=0, person_id=found.military_number, name=found.name, label=label)], notes=notes),
		conditions=["고발장", "초안", found.name],
	)


def apply_prosecution_draft(db: Session, person_id: str, actor: User) -> str:
	"""[승인] 처리: 지금 시점의 근거로 초안을 다시 만들어 화면과 같은 저장 함수로 저장한다."""
	from fastapi import HTTPException

	person = db.get(Person, person_id)
	if person is None:
		raise ValueError("대상자를 찾을 수 없습니다.")
	sources = draft_sources(db, person)
	if not sources["is_target"] or not sources["records"]:
		raise ValueError("고발 검토 대상이 아니거나 근거 훈련이 없어져 저장하지 않았어요. 다시 확인해 주세요.")
	fields = build_fields(sources)
	payload = DraftCreate(id=uuid.uuid4(), person_id=person_id, fields=fields,
		training_record_ids=[record["id"] for record in sources["records"]], training_snapshot=sources["records"])
	try:
		prosecution_documents.create_document(db, payload, actor.username)
	except HTTPException as error:
		db.rollback()
		raise ValueError(str(error.detail)) from error
	return f"{person.name} 고발장 초안을 저장했습니다. 고발대상자 화면에서 나머지 항목을 채우고 인쇄할 수 있어요."
