"""AI가 반대 조건이나 일부 조건으로 답하던 질문들."""
import pytest

from user.app.copilot.rules import Unparsed, route


@pytest.mark.parametrize("message", [
    "교육 다 받은 사람 보여줘", "교육 이수자 명단", "연기 가능한 사람", "이번 주 훈련 일정", "1소대 소대장 누구야",
    "김철수 삭제해줘", "김철수 전출 처리해줘", "병장 몇 명이고 상병 몇 명이야", "간부랑 병사 비율", "불참자 보여줘", "훈련 미참석자",
])
def test_unsupported_question_says_so(message):
    routed = route(message)
    assert isinstance(routed, Unparsed) and routed.question


@pytest.mark.parametrize("message, tool, args", [
    ("전체 인원 몇 명", "summarize_status", {}),
    ("고발해야 하는 사람", "search_members", {"training": "prosecution"}),
    ("예비역 장교 보여줘", "search_members", {"category": "장교"}),
    ("김철수 어디 소속이야?", "person_summary", {"name": "김철수"}),
    ("김철수 몇 년차야?", "person_summary", {"name": "김철수"}),
    ("김철수 교육 얼마나 남았어?", "person_summary", {"name": "김철수"}),
    ("김철수 연기 승인 좀 해줄래?", "propose_postponement_decision", {"action": "approve", "kind": "연기", "name": "김철수"}),
    ("김철수 병장 연기 승인해줘", "propose_postponement_decision", {"action": "approve", "kind": "연기", "name": "김철수"}),
])
def test_everyday_phrasing(message, tool, args):
    name, parsed = route(message)
    assert (name, parsed.model_dump(exclude_defaults=True)) == (tool, args)
