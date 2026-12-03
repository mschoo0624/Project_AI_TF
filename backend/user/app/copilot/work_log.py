"""Read-only Copilot tool: 기간 안에 처리한 업무 정리 ("오늘 처리한 업무 정리해줘").

변경 기록(audit_log)과 결재 기록을 업무 종류별로 세어 보여 준다. DB를 바꾸지 않는다.
조회 기록, 시스템이 자동으로 한 재계산, 최초 데이터(SEED)는 사람이 처리한 업무가 아니므로 뺀다.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.copilot.changes import Period, clock, window
from user.app.copilot.common import ToolResult
from user.app.models.audit_log import AuditLog
from user.app.models.postpoment import Postponement

# (이 말로 시작하는 기록, 업무 이름). 위에서부터 처음 맞는 것을 쓴다.
CATEGORIES: tuple[tuple[tuple[str, ...], str], ...] = (
	(("transfer.",), "전입 신청 처리"),
	(("training_schedule.",), "훈련 일정 관리"),
	(("training_result.bulk_confirm",), "훈련 결과 확정"),
	(("training_record.",), "훈련 기록 입력·수정"),
	(("assign", "assignment.", "organization.", "squad."), "편성·조직 변경"),
	(("copilot.export", "training_results.export"), "파일 내보내기"),
	(("reservist.",), "인원 정보 변경"),
	(("annual_status.", "training.status_policy."), "교육 상태·기준 변경"),
	(("auth.",), "계정 관리"),
)
IGNORED = ("training.recalculate.", "training_result.history.view", "SEED")
APPROVAL = "보류·연기 승인"
SHOWN_KINDS = 8


class WorkLogArgs(BaseModel):
	model_config = ConfigDict(extra="forbid")

	period: Period = Field(default="오늘", description="정리할 기간. 오늘·어제·이번 주·최근 7일·이번 달")


@dataclass
class Tally:
	count: int = 0          # 처리한 건수(편성은 사람 수)
	last_at: datetime | None = None
	actors: set[str] = field(default_factory=set)


def _category(action: str) -> str | None:
	if action.startswith(IGNORED):
		return None
	return next((name for prefixes, name in CATEGORIES if action.startswith(prefixes)), "기타")


def _amount(row: AuditLog) -> int:
	"""한 줄이 처리한 건수. 편성은 detail에 든 인원 수, 나머지는 1."""
	try:
		detail = json.loads(row.detail) if row.detail else None
	except json.JSONDecodeError:
		return 1
	return len(detail) if isinstance(detail, list) and detail else 1


def collect(db: Session, period: str, now: datetime | None = None) -> dict[str, Tally]:
	start, end = window(period, now)
	tallies: dict[str, Tally] = defaultdict(Tally)

	def add(name: str, amount: int, moment: datetime | None, actor: str | None) -> None:
		tally = tallies[name]
		tally.count += amount
		if moment is not None and (tally.last_at is None or moment > tally.last_at):
			tally.last_at = moment
		if actor:
			tally.actors.add(actor)

	for row in db.scalars(select(AuditLog).where(AuditLog.created_at >= start, AuditLog.created_at < end)):
		name = _category(row.action)
		if name is not None:
			add(name, _amount(row), row.created_at, row.actor_label)
	for row in db.scalars(select(Postponement).where(Postponement.status == "approved", Postponement.approved_at >= start,
			Postponement.approved_at < end)):
		add(APPROVAL, 1, row.approved_at, row.decided_by)
	return dict(tallies)


def summarize_work(db: Session, args: WorkLogArgs) -> ToolResult:
	tallies = collect(db, args.period)
	chips = [args.period, "처리한 업무"]
	if not tallies:
		return ToolResult(f"{args.period} 처리한 업무 기록이 없어요. (조회와 시스템 자동 계산은 업무로 세지 않아요.)", conditions=chips)
	ordered = sorted(tallies.items(), key=lambda pair: pair[1].last_at or datetime.min, reverse=True)
	lines = [f"· {name} {tally.count}건 — 마지막 {clock(tally.last_at)}" + (f" ({', '.join(sorted(tally.actors))})" if tally.actors else "")
		for name, tally in ordered[:SHOWN_KINDS]]
	return ToolResult(f"{args.period} 처리한 업무를 정리했어요. ({len(tallies)}종류)\n" + "\n".join(lines)
		+ "\n(편성은 인원 수, 나머지는 처리 횟수예요. 조회와 시스템 자동 계산은 뺐어요.)", conditions=chips)
