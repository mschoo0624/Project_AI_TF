"""고발장: 작성 근거 보기, 저장된 고발장 목록, 초안 만들기(제안 → [승인] → 저장).

팀이 만든 서비스(services/prosecution_draft.py, services/prosecution_documents.py)를 그대로 호출한다.
초안 채우기 규칙은 화면(frontend/src/features/prosecution/draft.ts의 applySources)과 같다. 화면에서 규칙을 바꾸면 여기도 맞춰야 한다.
저장은 화면에서 저장할 때와 같은 create_document를 거치므로 대상 자격·근거 변경 검사도 똑같이 적용된다.
"""

from __future__ import annotations

import uuid
import unicodedata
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
from user.app.services.prosecution_defaults import require_document_actor

KST = timezone(timedelta(hours=9))
SHOWN = 8
DEFAULT_LAW = "예비군법 제6조 제1항, 제15조 제9항 제1호"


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
	dates = _period(record) or "훈련일 미확인"
	return f"{dates} / {record['training_type']} {record['training_round']}차 / {record['service_year']}년차"


def _kind(record: dict) -> str:
	type_name = "".join(unicodedata.normalize("NFKC", record["training_type"]).split())
	if type_name in {"동원훈련I형", "동원훈련1형"}:
		return "type1"
	if type_name in {"동원훈련II형", "동원훈련2형", "동미참훈련"}:
		return "type2"
	return type_name


def _day(value: str, omit_year: bool = False) -> str:
	try:
		day = date.fromisoformat(value)
	except ValueError:
		return value
	return ("" if omit_year else f"{day.year}. ") + f"{day.month}. {day.day}."


def _dates(record: dict) -> str:
	days = sorted(set(record["dates"]))
	if not days:
		return ""
	if len(days) > 1 and _kind(record) in {"type1", "type2"}:
		return f"{_day(days[0])} ~ {_day(days[-1], days[0][:4] == days[-1][:4])}"
	return ", ".join(_day(day, index > 0 and day[:4] == days[index - 1][:4]) for index, day in enumerate(days))


def _hours(record: dict) -> str:
	return "" if record.get("scheduled_hours") is None else f"({record['scheduled_hours']}시간)"


def _period(record: dict) -> str:
	return " ".join(part for part in (_dates(record), _hours(record)) if part)


def _delivered(record: dict) -> str:
	value = record.get("delivered_at")
	if not value:
		return ""
	try:
		moment = datetime.fromisoformat(value)
		if moment.tzinfo is None:
			moment = moment.replace(tzinfo=timezone.utc)
		moment = moment.astimezone(KST)
	except ValueError:
		return ""
	return f"{moment.year}. {moment.month}. {moment.day}. {moment:%H:%M}"


def _time(value: str) -> str:
	moment = datetime.fromisoformat(value).astimezone(KST)
	return f"{moment.year}. {moment.month}. {moment.day}. {moment:%H:%M:%S}"


def build_fields(sources: dict, today: date | None = None) -> dict[str, str]:
	"""화면의 applySources와 같은 초안: 근거 훈련 전체를 선택한 상태."""
	today = today or datetime.now(KST).date()
	person = sources["person"]
	records = sources["records"]
	chronological = sorted(records, key=lambda item: (max(item["dates"], default=""), item["id"]))
	latest = {}
	for record in chronological:
		latest[_kind(record)] = record
	last = chronological[-1] if chronological else {}
	fields = {key: "" for key in FIELDS}
	fields.update({key: str(value) if value is not None else "" for key, value in person.items() if key in FIELDS})
	fields.update({key: str(value) if value is not None else "" for key, value in sources.get("document_defaults", {}).items() if key in FIELDS})
	laws, offenses, provisions = [], [], []
	for record in records:
		kind = _kind(record)
		if kind == "type1":
			laws.append("병역법 제50조 제3항, 제90조 제1항 제1호")
			offenses.append("병역법 위반")
			provisions.append("제1호")
		elif kind in {"type2", "기본훈련", "작계훈련"}:
			laws.append(DEFAULT_LAW)
			offenses.append("예비군법 위반")
			provisions.append("제2호")
	fields.update(
		period=", ".join(_period(record) for record in latest.values() if _period(record)),
		date=f"{today.year}년 {today.month}월 {today.day}일",
		offense=", ".join(dict.fromkeys(offenses)), law=", ".join(dict.fromkeys(laws)),
		repeat=sources.get("repeat", ""), repeat_source="suggested", location=last.get("location") or "",
		delivered_at=_delivered(last), recipient=last.get("recipient") or "", deliverer=last.get("deliverer") or "",
	)
	def title(record):
		return f"{record['training_type']} {record['training_round']}차{_hours(record)}"
	summary = []
	for record in latest.values():
		prefix = f"피고발인은 {fields['reserve_unit'].strip()} 소속 예비군대원으로, {_dates(record)} 실시하는 {title(record)}"
		received = bool(_delivered(record) and (record.get("recipient") or "").strip())
		summary.append(prefix + ("의 소집통지서를 수령하였으나 해당 훈련에 불참하였음." if received else "에 불참하였음."))
	fields["summary"] = "\n".join(summary)
	groups = {}
	for record in chronological:
		kind = _kind(record)
		if kind not in groups:
			groups[kind] = (record["training_type"], [])
		dates = _dates(record)
		groups[kind][1].append(f"{record['training_round']}차" + (f"({dates})" if dates else ""))
	history = "; ".join(f"{name} {', '.join(attempts)}" for name, attempts in groups.values())
	received = all(_delivered(record) and (record.get("recipient") or "").strip() for record in records)
	approval = ""
	if records and all(record.get("postponement_approved") is False for record in records):
		approval = "보류·연기 승인 내역은 없"
	elif any(record.get("postponement_approved") is True for record in records):
		approval = "일부 훈련에 보류·연기 승인 내역이 있"
	absence_reasons = list(dict.fromkeys((record.get("absence_reason") or "").strip() for record in records))
	absence_reasons = [reason for reason in absence_reasons if reason]
	reason = f"불참 사유는 {', '.join(absence_reasons)}임." if absence_reasons else ""
	circumstances = approval + (f"으며, {reason}" if reason else "음.") if approval else reason
	directive = f"예비군 교육훈련 훈령 제18조 제4항 {', '.join(dict.fromkeys(provisions))}" if provisions else ""
	grounds = " 및 ".join(part for part in ("위 적용법조" if fields["law"] else "", directive) if part)
	fields["reason"] = " ".join(part for part in [
		f"피고발인은 {'소집통지서를 수령하고도 ' if received else ''}{history}에 불참하였음.",
		circumstances,
		f"{grounds}에 따라 고발함." if grounds else "이에 고발함.",
	] if part) if records else ""
	return fields


def _saved_for(db: Session, person_id: str, unit_code: str) -> list[dict]:
	return [item for item in prosecution_documents.list_documents(db, unit_code=unit_code) if item["military_number"] == person_id]


def show_prosecution_basis(db: Session, args: ProsecutionPersonArgs, *, actor: User | None = None) -> ToolResult:
	"""고발장 작성 근거(읽기 전용). 사람을 말하지 않으면 고발 검토 대상 전체를 보여 준다."""
	actor = require_document_actor(actor)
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
	sources = draft_sources(db, found, unit_code=actor.unit_code)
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
	saved = _saved_for(db, found.military_number, actor.unit_code)
	note = f"\n이미 저장된 고발장이 {len(saved)}건 있어요." if saved else ""
	return ToolResult(f"{head} 고발 검토 사유: {reasons}\n근거가 되는 불참 훈련 {len(records)}건:\n" + "\n".join(lines) + more + note,
		conditions=["고발장", "작성 근거", found.name],
		suggestions=[Suggestion(label="고발장 초안 만들기", prompt=f"{found.military_number} 고발장 초안 만들어줘"),
			Suggestion(label=f"{found.name} 정보", prompt=f"{found.military_number} 정보 보여줘")])


def list_prosecution_documents(db: Session, args: ProsecutionDocumentsArgs, *, actor: User | None = None) -> ToolResult:
	actor = require_document_actor(actor)
	items = prosecution_documents.list_documents(db, unit_code=actor.unit_code)
	if not items:
		return ToolResult("저장된 고발장이 없어요.", conditions=["고발장", "저장됨"])
	lines = [f"· {item['name'] or item['military_number']}({item['military_number']}) 문서번호 {item['document_number'] or '미입력'}"
		f" — 수정 {_time(item['updated_at'])}" for item in items[:SHOWN]]
	more = f"\n외 {len(items) - SHOWN}건" if len(items) > SHOWN else ""
	return ToolResult(f"저장된 고발장은 {len(items)}건이에요.\n" + "\n".join(lines) + more
		+ "\n내용을 고치거나 인쇄하는 것은 고발대상자 화면에서 해요.",
		conditions=["고발장", "저장됨"], suggestions=[Suggestion(label="고발장 현황 엑셀로", prompt="고발장 현황 엑셀로 줘")])


def propose_prosecution_draft(db: Session, args: ProsecutionPersonArgs, *, actor: User | None = None) -> ToolResult:
	"""초안 제안. [승인] 시 최신 근거와 등록된 공통 정보로 작성해 저장한다."""
	actor = require_document_actor(actor)
	found = _one(db, args)
	if isinstance(found, ToolResult):
		return found
	sources = draft_sources(db, found, unit_code=actor.unit_code)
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
	if len(fields["summary"]) > 6000 or len(fields["reason"]) > 6000 or len(fields["period"]) > 1500:
		return ToolResult("근거 내용이 한 고발장의 저장 한도를 넘어요. 고발대상자 화면에서 훈련을 나누어 작성해 주세요.")
	saved = _saved_for(db, found.military_number, actor.unit_code)
	notes = ["등록된 공통 정보와 소집통지서 전달 기록을 반영하고, 없는 정보는 빈칸으로 둬요. 저장한 뒤 고발대상자 화면에서 확인·보완해 주세요."]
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

	actor = require_document_actor(actor)
	person = db.get(Person, person_id)
	if person is None:
		raise ValueError("대상자를 찾을 수 없습니다.")
	sources = draft_sources(db, person, unit_code=actor.unit_code)
	if not sources["is_target"] or not sources["records"]:
		raise ValueError("고발 검토 대상이 아니거나 근거 훈련이 없어져 저장하지 않았어요. 다시 확인해 주세요.")
	fields = build_fields(sources)
	payload = DraftCreate(id=uuid.uuid4(), person_id=person_id, fields=fields,
		training_record_ids=[record["id"] for record in sources["records"]], training_snapshot=sources["records"])
	try:
		prosecution_documents.create_document(db, payload, actor.username, unit_code=actor.unit_code)
	except HTTPException as error:
		db.rollback()
		raise ValueError(str(error.detail)) from error
	return f"{person.name} 고발장 초안을 저장했습니다. 고발대상자 화면에서 나머지 항목을 채우고 인쇄할 수 있어요."
