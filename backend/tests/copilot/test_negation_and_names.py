"""하지 말라는 말에 제안하지 않고, 조사가 붙은 이름을 실제 이름으로 맞춘다."""
import pytest

from user.app.copilot.router import _real_name
from user.app.copilot.rules import Unparsed, route
from user.app.copilot.tools import TransferSquadArgs
from user.app.models.person import Person


@pytest.mark.parametrize("message", [
    "김철수 옮기지 마", "김철수 고발장 만들지 마", "0년차 빼지 마", "1소대 3분대 편성 해제하지 마", "미편성 인원 편성하지 마",
    "편성 해제하면 안 돼", "방금 편성 취소해줘", "방금 한 거 되돌려줘", "실행 취소",
])
def test_no_proposal_for_negation_or_undo(message):
    routed = route(message)
    assert isinstance(routed, Unparsed) and routed.question


@pytest.mark.parametrize("message, tool", [
    ("김철수는 1소대에 있으면 안 돼. 다른 데로 옮겨줘", "propose_move"),
    ("김철수 연기 승인 취소해줘", "propose_postponement_decision"),
    ("김철수는 어디 있어?", "person_summary"),
])
def test_similar_requests_still_work(message, tool):
    assert route(message)[0] == tool


def test_all_is_not_a_name():
    assert route("전원 승인해줘")[1].name is None


@pytest.mark.parametrize("message, guessed, real", [
    ("김철수를 1소대에 편성해줘", "김철수를", "김철수"),
    ("남궁하은 연기 승인해줘", "남궁하", "남궁하은"),
])
def test_name_is_matched_to_a_real_person(db, message, guessed, real):
    db.add(Person(military_number="x", name=real, rank="병장", status="active", service_year=1))
    db.commit()
    assert _real_name(db, message, TransferSquadArgs(name=guessed)).name == real


@pytest.mark.parametrize("message", ["첫번째 승인해줘", "2번째 신청 반려해줘", "다 해제해줘", "전부 빼줘", "TEST-0006, TEST-0007 정보"])
def test_ambiguous_target_is_asked_back(message):
    routed = route(message)
    assert isinstance(routed, Unparsed) and routed.question


@pytest.mark.parametrize("message", ["TEST-0006", "이 사람 연차", "그 사람 계급 알려줘"])
def test_short_person_questions(message):
    assert route(message)[0] == "person_summary"


def test_count_and_narrowing_followups(db):
    from user.app.copilot.router import chat
    from user.app.copilot.schemas import ChatRequest

    db.add(Person(military_number="x", name="김철수", rank="병장", status="active", service_year=1))
    db.commit()
    first = chat(ChatRequest(message="병장 보여줘", client_id="tester-0001"), db)

    def follow(message):
        return chat(ChatRequest(message=message, client_id="tester-0001", conversation_id=first.conversation_id), db)

    assert follow("몇 명이야?").tool == "search_members"
    assert "병장" in follow("이 중에 1년차는?").conditions
    assert chat(ChatRequest(message="김철수", client_id="tester-0001"), db).tool == "person_summary"


@pytest.mark.parametrize("message", ["보류자 명단 보여줘", "연기자 보여줘", "보류 중인 사람", "보류자 명단 엑셀"])
def test_holder_list_points_to_the_tab(message):
    routed = route(message)
    assert isinstance(routed, Unparsed) and "[보류자/연기자]" in routed.question


@pytest.mark.parametrize("message", ["연기자 현황", "보류 몇 명이야?", "연기 결재 대기 목록 보여줘"])
def test_status_and_pending_questions_are_kept(message):
    assert not isinstance(route(message), Unparsed)


def test_missing_request_names_the_person(db):
    from user.app.copilot.decisions import DecideArgs, propose_postponement_decision

    db.add(Person(military_number="x", name="김철수", rank="병장", status="active", service_year=1))
    db.commit()
    assert "'김철수'의 결재 대기" in propose_postponement_decision(db, DecideArgs(action="approve", name="김철수")).message
    assert "찾지 못했어요" in propose_postponement_decision(db, DecideArgs(action="approve", name="박없음")).message
