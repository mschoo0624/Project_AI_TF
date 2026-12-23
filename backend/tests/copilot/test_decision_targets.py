"""결재 문장에서 대상을 못 알아들었을 때 전체에 적용하지 않는다."""
import pytest

from user.app.copilot.rules import Unparsed, route


@pytest.mark.parametrize("message", [
    "해군 보류 반려해줘", "서류 없는 연기 신청 반려해줘", "2소대 연기 신청 승인해줘", "연기 신청한 김철수 승인해줘",
    "26-0001, 26-0002 보류 반려해줘", "김철수 연기 승인하지 마", "김철수 연기 승인해도 돼?", "첫 번째 사람 승인해줘",
])
def test_unclear_target_asks_back(message):
    routed = route(message)
    assert isinstance(routed, Unparsed) and routed.question


@pytest.mark.parametrize("message, expected", [
    ("김철수씨 연기 승인해줘", {"action": "approve", "kind": "연기", "name": "김철수"}),
    ("가상보류대기1 보류 반려해줘", {"action": "reject", "kind": "보류", "name": "가상보류대기1"}),
    ("서류 충족한 신청 승인해줘", {"action": "approve"}),
    ("연기 신청 모두 승인해 주세요", {"action": "approve", "kind": "연기"}),
    ("26-0001 보류 반려해줘", {"action": "reject", "kind": "보류", "military_number": "26-0001"}),
])
def test_clear_target_is_kept(message, expected):
    name, args = route(message)
    assert name == "propose_postponement_decision"
    assert args.model_dump(exclude_defaults=True) == expected
