"""Copilot: 같은 대화 안의 후속 질문이 앞 조회의 조건을 이어받는다."""

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.copilot import followups
from user.app.copilot.router import chat
from user.app.copilot.schemas import ChatRequest
from user.app.copilot.tools import SearchMembersArgs

CLIENT = "a" * 32


def make_session() -> Session:
	engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
	from user.app import models  # noqa: F401

	models.Person.metadata.create_all(engine)
	return Session(engine)


def ask(db: Session, message: str, conversation_id: str | None = None, client_id: str = CLIENT):
	return chat(ChatRequest(message=message, client_id=client_id, conversation_id=conversation_id), db)


def test_merge_overrides_and_drops_conflicting_conditions() -> None:
	previous = SearchMembersArgs(platoon="1소대", squad="2분대", branch="해군", category="병사")
	assert followups.merge(previous, SearchMembersArgs(platoon="2소대")) == SearchMembersArgs(
		platoon="2소대", branch="해군", category="병사")  # 소대가 바뀌면 분대는 버린다.
	assert followups.merge(previous, SearchMembersArgs(rank="하사")) == SearchMembersArgs(
		platoon="1소대", squad="2분대", branch="해군", rank="하사")  # 계급을 말하면 구분은 버린다.
	assert followups.merge(SearchMembersArgs(assigned=False), SearchMembersArgs(assigned=True)).assigned is True


def test_followup_inherits_previous_conditions() -> None:
	db = make_session()
	first = ask(db, "해군 병사 보여줘")
	assert first.tool == "search_members" and "해군" in first.conditions
	second = ask(db, "그럼 2소대는?", first.conversation_id)
	assert second.tool == "search_members" and second.routed_by == "rule"
	assert {"2소대", "해군", "병사"} <= set(second.conditions)  # 앞 조건(해군 병사)을 유지하고 소대만 바꿨다.
	third = ask(db, "그중 미편성만", second.conversation_id)
	# 미편성 인원은 소대 소속이 없어서 조회 도구가 '2소대'를 스스로 빼고 그 이유를 알려 준다. 이어받기는 정상이다.
	assert {"해군", "병사", "미편성"} <= set(third.conditions)
	assert "'2소대' 조건은 뺐어요" in third.message


def test_short_condition_without_marker_is_a_followup() -> None:
	db = make_session()
	first = ask(db, "2소대 병사 보여줘")
	second = ask(db, "해군만", first.conversation_id)
	assert second.tool == "search_members" and {"2소대", "병사", "해군"} <= set(second.conditions)


def test_reference_without_previous_search_asks_back() -> None:
	db = make_session()
	response = ask(db, "거기서 미편성만 보여줘")
	assert "어떤 조건에서 이어서 찾을지" in response.message  # '거기서'를 이름으로 읽지 않는다.
	assert response.tool is None


def test_followup_is_not_shared_across_users() -> None:
	db = make_session()
	first = ask(db, "해군 병사 보여줘", client_id="a" * 32)
	other = ask(db, "그중 미편성만", first.conversation_id, client_id="b" * 32)
	assert "어떤 조건에서 이어서 찾을지" in other.message  # 다른 사용자의 대화는 이어받지 못한다.


def test_complete_question_is_not_treated_as_followup() -> None:
	db = make_session()
	first = ask(db, "해군 병사 보여줘")
	second = ask(db, "2소대 육군 간부 보여줘", first.conversation_id)
	assert "해군" not in second.conditions and {"2소대", "육군", "간부"} <= set(second.conditions)


def test_other_tool_after_marker_is_a_new_request() -> None:
	db = make_session()
	first = ask(db, "해군 병사 보여줘")
	second = ask(db, "그럼 오늘 현황 보여줘", first.conversation_id)
	assert second.tool == "summarize_status"
