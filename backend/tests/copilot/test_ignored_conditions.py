"""지원하지 않는 조건·기간을 말없이 버리지 않는다."""
import pytest

from user.app.copilot import router
from user.app.copilot.rules import route


@pytest.mark.parametrize("message", ["해군 병사 편성해줘", "1년차 병사 1소대에 배치해줘"])
def test_group_assignment_is_not_reduced_to_one_person(message):
    assert route(message)[0] == "propose_bulk_assignment"


@pytest.mark.parametrize("message, matched", [
    ("지난주 처리한 업무", True), ("지난달 수정한 인원", True), ("3일 전 처리한 업무", True),
    ("지난 일주일 처리한 업무", False), ("이번 주 한 일", False), ("최근 7일 수정한 인원", False),
])
def test_unsupported_period(message, matched):
    assert bool(router.OTHER_PERIOD_RE.search(message)) is matched
