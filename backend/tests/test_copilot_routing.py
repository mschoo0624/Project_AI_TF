"""Copilot: 규칙이 놓치기 쉬운 말투 — 할 일, 조건만 말한 검색, 도움말. 규칙이 못 알아듣는 말은 AI가 추측하게 된다."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.copilot.briefing import TodoArgs
from user.app.copilot.router import HELP, chat
from user.app.copilot.rules import route
from user.app.copilot.schemas import ChatRequest
from user.app.copilot.tools import SearchMembersArgs
from user.app.models.person import Person
from user.app.models.postpoment import Postponement


def make_session() -> Session:
	engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
	from user.app import models  # noqa: F401

	models.Person.metadata.create_all(engine)
	return Session(engine)


def seed(db: Session) -> None:
	db.add(Person(military_number="26-1", name="김하나", branch="육군", rank="병장", service_year=5, position="소총수",
		mobilization_status="동원미지정", status="active"))
	db.add(Postponement(person_id="26-1", type="delay", reason="질병", status="pending"))
	db.commit()


@pytest.mark.parametrize("text", [
	"오늘 확인할 일 말해줘", "오늘 할 일", "처리할 일 알려줘", "뭐부터 해야 해?", "오늘 뭐 해야 돼", "급한 일 있어?", "우선순위 알려줘",
])
def test_todo_questions_are_not_guessed_by_the_ai(text) -> None:
	assert route(text) == ("show_todo", TodoArgs())


def test_todo_rule_does_not_swallow_other_requests() -> None:
	assert route("오늘 현황 알려줘")[0] == "summarize_status"
	assert route("오늘 현황 보고서 작성해줘")[0] == "draft_status_report"
	assert route("결재 대기 목록 보여줘")[0] == "list_pending_postponements"
	assert route("훈련 일정 확인할 일정 알려줘") != ("show_todo", TodoArgs())  # '일정'은 할 일이 아니다.


def test_todo_answer_lists_items_with_the_question_to_ask_next() -> None:
	db = make_session()
	seed(db)
	message = chat(ChatRequest(message="오늘 확인할 일 말해줘"), db).message
	assert message.startswith("오늘 확인할 일 4건이에요.") and "보류·연기 결재 대기 1건" in message  # 결재·서류 미비·미편성·교육 미달
	assert "\"결재 대기 목록 보여줘\"" in message  # 항목마다 이어서 물을 문장이 붙는다.
	# 그 문장은 규칙이 바로 알아듣는다.
	assert route("결재 대기 목록 보여줘")[0] == "list_pending_postponements"
	assert "할 일이 없어요" not in message


def test_todo_answer_when_nothing_to_do() -> None:
	assert "확인할 일이 없어요" in chat(ChatRequest(message="오늘 할 일"), make_session()).message


@pytest.mark.parametrize("text, expected", [
	("1소대 인원", SearchMembersArgs(platoon="1소대")),
	("해군 병사", SearchMembersArgs(branch="해군", category="병사")),
	("미편성", SearchMembersArgs(assigned=False)),
	("3소대 2분대", SearchMembersArgs(platoon="3소대", squad="2분대")),
])
def test_conditions_alone_are_a_search(text, expected) -> None:
	assert route(text) == ("search_members", expected)


@pytest.mark.parametrize("text", ["안녕", "고마워", "홍길동", "내일 1소대 날씨는", "26-72000010"])
def test_unclear_short_messages_are_not_turned_into_a_search(text) -> None:
	"""이름처럼 읽히는 말이나 모르는 말이 섞인 문장을 조회로 추측하지 않는다(AI/되묻기로 넘어간다)."""
	assert route(text) is None or not (isinstance(route(text), tuple) and route(text)[0] == "search_members" and route(text)[1].name in ("안녕", "고마워"))
	assert route("안녕") is None and route("고마워") is None


@pytest.mark.parametrize("text", ["도움말", "뭘 할 수 있어?", "사용법 알려줘", "할 수 있는 기능 알려줘", "기능 목록"])
def test_help_questions_show_the_help(text) -> None:
	response = chat(ChatRequest(message=text), make_session())
	assert response.message == HELP and response.routed_by == "rule"
	assert "오늘 확인할 일" in HELP and "엑셀" in HELP  # 새 기능이 도움말에 보인다.


def test_help_rule_does_not_hijack_normal_questions() -> None:
	db = make_session()
	seed(db)
	for text in ("오늘 현황", "결재 대기 목록 보여줘", "오늘 뭐 해야 돼"):
		assert chat(ChatRequest(message=text), db).message != HELP


@pytest.mark.parametrize("text", ["예비군 현황 보고 액셀로 줘", "오늘 현황 엑셀로 줘", "현황 보고서 엑셀 파일로 만들어줘"])
def test_status_export_is_a_numbers_table(text) -> None:
	from user.app.copilot.exports import ExportArgs
	assert route(text) == ("export_list", ExportArgs(subject="status"))


def test_status_export_makes_a_file() -> None:
	db = make_session()
	seed(db)
	response = chat(ChatRequest(message="예비군 현황 보고 액셀로 줘"), db)
	assert response.download is not None and response.download.rows >= 10
	assert chat(ChatRequest(message="교육 미달자 엑셀로 줘"), db).tool == "export_list"  # 명단 내보내기는 그대로


@pytest.mark.parametrize("text, period", [("오늘 처리한 업무 정리해줘", "오늘"), ("이번 주 한 일 알려줘", "이번 주"), ("어제 업무 내역", "어제")])
def test_work_log_questions(text, period) -> None:
	from user.app.copilot.work_log import WorkLogArgs
	assert route(text) == ("summarize_work", WorkLogArgs(period=period))
	assert route("훈련 일정 알려줘") != ("summarize_work", WorkLogArgs())


def test_work_log_counts_today_work_but_not_system_records() -> None:
	from datetime import datetime
	from user.app.models.audit_log import AuditLog
	db = make_session()
	seed(db)
	now = datetime.utcnow()
	db.add_all([
		AuditLog(action="training_schedule.create", actor_label="a", created_at=now),
		AuditLog(action="training_record.update", actor_label="a", created_at=now),
		AuditLog(action="training.recalculate.initial_backfill", actor_label="system", created_at=now),
		AuditLog(action="training_result.history.view", actor_label="a", created_at=now),
	])
	db.commit()
	message = chat(ChatRequest(message="오늘 처리한 업무 정리해줘"), db).message
	assert "훈련 일정 관리 1건" in message and "훈련 기록 입력·수정 1건" in message
	assert "initial_backfill" not in message and "조회" in message and "2종류" in message
	assert "처리한 업무 기록이 없어요" in chat(ChatRequest(message="어제 처리한 업무 정리해줘"), db).message
