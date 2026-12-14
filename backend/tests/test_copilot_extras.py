"""Copilot: 보고서 양식 파일, 내려받기 기록, 지난 대화 기억."""

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.copilot import briefing, exports, history, memory, report
from user.app.copilot.router import chat, download
from user.app.copilot.schemas import ChatRequest, ChatResponse, Proposal
from user.app.models.audit_log import AuditLog
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.services.audit import recent_changes
from user.app.services.auth import _unauthenticated_user

ME, OTHER = "browser-aaaa1111", "browser-bbbb2222"


def make_session() -> Session:
	engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
	from user.app import models  # noqa: F401

	models.Person.metadata.create_all(engine)
	return Session(engine)


def seed(db: Session) -> None:
	for number, name in (("26-1", "김하나"), ("26-2", "이둘")):
		db.add(Person(military_number=number, name=name, branch="육군", rank="병장", service_year=5, position="소총수",
			mobilization_status="동원미지정", status="active"))
	db.add_all([
		Postponement(person_id="26-1", type="delay", reason="질병", status="pending"),
		Postponement(person_id="26-2", type="hold", reason="국외", status="pending", source_file="a.pdf"),
	])
	db.commit()


def ask(db: Session, message: str, client: str = ME) -> ChatResponse:
	return chat(ChatRequest(message=message, client_id=client), db)


# ------------------------------------------------------------------ 보고서 양식 파일

def test_report_uses_template_file_and_ignores_comment_lines(tmp_path, monkeypatch) -> None:
	path = tmp_path / "template.txt"
	path.write_text("# 이 줄은 안 나온다\n[우리 보고] 총원 {total}명 / 미달 {short}명\n결재 {pending_postponements}건 {typo}\n", encoding="utf-8")
	monkeypatch.setattr(report, "TEMPLATE_PATH", path)
	db = make_session()
	seed(db)
	message = ask(db, "오늘 현황 보고용으로 정리해줘").message
	assert message.startswith("[우리 보고] 총원 2명 / 미달 ")
	assert "결재 2건 {typo}" in message  # 모르는 자리 표시는 그대로 보여 오타를 알아챌 수 있다.
	assert "안 나온다" not in message and "보고 전에 내용을 확인해 주세요" in message
	# 파일을 고치면 다시 켜지 않아도 바로 바뀐다.
	path.write_text("총원 {total}", encoding="utf-8")
	assert ask(db, "오늘 현황 보고용으로 정리해줘").message.startswith("총원 2")


@pytest.mark.parametrize("content", ["{total", "결재 {pending_postponements:d:x}", "# 주석만 있다\n", ""])
def test_broken_or_empty_template_falls_back_to_default(tmp_path, monkeypatch, content) -> None:
	path = tmp_path / "template.txt"
	path.write_text(content, encoding="utf-8")
	monkeypatch.setattr(report, "TEMPLATE_PATH", path)
	db = make_session()
	seed(db)
	message = ask(db, "오늘 현황 보고용으로 정리해줘").message
	assert message.startswith("[예비군 현황 보고]") and "기본 양식을 썼어요" in message


def test_missing_template_file_falls_back_to_default(tmp_path, monkeypatch) -> None:
	monkeypatch.setattr(report, "TEMPLATE_PATH", tmp_path / "nope.txt")
	db = make_session()
	message = ask(db, "오늘 현황 보고용으로 정리해줘").message
	assert message.startswith("[예비군 현황 보고]") and "읽지 못해 기본 양식" in message


def test_shipped_template_matches_the_built_in_default() -> None:
	"""파일 양식과 코드의 기본 양식이 어긋나면 파일이 사라졌을 때 보고서 모양이 달라진다."""
	lines = report.TEMPLATE_PATH.read_text(encoding="utf-8").splitlines()
	assert "\n".join(line for line in lines if not line.lstrip().startswith("#")).strip("\n") == report.DEFAULT_TEMPLATE


# ------------------------------------------------------------------ 내려받기 기록

def test_download_is_logged_without_personal_data_and_expired_files_are_not() -> None:
	db = make_session()
	seed(db)
	file = ask(db, "서류 미비자 엑셀로 줘").download
	assert db.scalars(select(AuditLog).where(AuditLog.action == "copilot.export.download")).first() is None  # 만들기만 해서는 기록하지 않는다.
	response = download(file.url.rsplit("/", 1)[1], db, _unauthenticated_user())
	assert response.media_type.startswith("text/csv") and response.body.startswith(b"\xef\xbb\xbf")
	row = db.scalars(select(AuditLog).where(AuditLog.action == "copilot.export.download")).one()
	assert json.loads(row.after_data) == {"filename": file.filename, "rows": file.rows} and row.source == "copilot"
	assert "김하나" not in (row.after_data or "") and "26-1" not in (row.after_data or "")
	assert recent_changes(db) == []  # 편성 변경이 아니므로 "최근 변경 기록"에는 나오지 않는다.

	with pytest.raises(HTTPException) as error:
		download("expired-token", db, _unauthenticated_user())
	assert error.value.status_code == 404
	assert len(db.scalars(select(AuditLog).where(AuditLog.action == "copilot.export.download")).all()) == 1


# ------------------------------------------------------------------ 지난 대화 기억

def save(db: Session, question: str, *, client: str = ME, tool: str = "summarize_status", proposal: bool = False,
		used_context: bool = False, outcome: str = "answered") -> str:
	response = ChatResponse(
		message="답", tool=tool, routed_by="rule", trace_id=uuid.uuid4().hex[:12],
		proposal=Proposal(kind="assign_bulk", title="일괄 편성") if proposal else None)
	history.save_turn(db, ChatRequest(message=question, client_id=client), response, outcome=outcome, args=None,
		used_context=used_context, latency_ms=1)
	return response.trace_id


def test_unfinished_proposal_is_remembered_until_approved() -> None:
	db = make_session()
	trace = save(db, "미편성 인원들 편성해줘", tool="propose_bulk_assignment", proposal=True)
	save(db, "오늘 현황")  # 제안이 아닌 질문은 "하다 만 일"이 아니다.
	assert [question for _, question in memory.unfinished(db, ME)] == ["미편성 인원들 편성해줘"]
	assert "승인하지 않은 제안: 미편성 인원들 편성해줘" in memory.unfinished(db, ME)[0][0]
	assert memory.unfinished(db, OTHER) == []  # 다른 브라우저의 기록은 보이지 않는다.
	history.mark_applied(db, trace, "209명을 편성했습니다.")
	assert memory.unfinished(db, ME) == []


def test_unfinished_uses_only_the_latest_try_and_forgets_old_ones() -> None:
	db = make_session()
	save(db, "미편성 인원들 편성해줘", tool="propose_bulk_assignment", proposal=True)
	second = save(db, "미편성 인원들 편성해줘", tool="propose_bulk_assignment", proposal=True)
	assert len(memory.unfinished(db, ME)) == 1
	history.mark_applied(db, second, "승인")
	assert memory.unfinished(db, ME) == []  # 뒤에 승인했으면 앞의 미승인은 남기지 않는다.
	later = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=4)
	save(db, "1소대 인원 편성 해제", tool="propose_release", proposal=True)
	assert memory.unfinished(db, ME, now=later) == []  # 3일이 지난 제안은 데이터가 달라졌을 테니 보여 주지 않는다.


def test_frequent_questions_need_repeats_and_must_be_safe_to_repeat() -> None:
	db = make_session()
	for _ in range(3):
		save(db, "오늘  현황")  # 공백이 달라도 같은 질문이다.
	save(db, "오늘 현황")
	for _ in range(2):
		save(db, "결재 대기 목록 보여줘", tool="list_pending_postponements")
	save(db, "교육 미달자 보여줘", tool="search_members")  # 한 번뿐
	for _ in range(3):
		save(db, "저 인원들 편성해줘", tool="propose_bulk_assignment", used_context=True)  # 앞 대화에 기댄 말
		save(db, "홍길동 정보", tool="person_summary", outcome="not_understood")  # 답하지 못한 질문
		save(db, "남의 질문", client=OTHER)
	assert memory.frequent(db, ME) == ["오늘 현황", "결재 대기 목록 보여줘"]  # '남의 질문'은 섞이지 않는다.
	assert memory.frequent(db, OTHER) == ["남의 질문"]  # 각자 자기 기록만 본다.


def test_briefing_carries_memory_only_for_the_asking_browser() -> None:
	db = make_session()
	seed(db)
	save(db, "미편성 인원들 편성해줘", tool="propose_bulk_assignment", proposal=True)
	for _ in range(2):
		save(db, "오늘 현황")
	mine = briefing.build_briefing(db, ME)
	assert [item.prompt for item in mine.unfinished] == ["미편성 인원들 편성해줘"] and [item.prompt for item in mine.frequent] == ["오늘 현황"]
	assert mine.items  # DB 현황은 그대로 있다.
	for stranger in (OTHER, None):
		other = briefing.build_briefing(db, stranger)
		assert other.unfinished == [] and other.frequent == [] and other.items == mine.items
