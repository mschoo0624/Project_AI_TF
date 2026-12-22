import pytest

from legalrag.prompts import DEADLINE_WARNING, DISCLAIMER, footer


@pytest.mark.parametrize("question, warned", [
    ("훈련 연기 신청은 언제까지 어떻게 해야 하나요?", True),
    ("보류 원서는 며칠 안에 내야 하나요?", True),
    ("연기 신청은 어떻게 하나요?", True),
    ("동원훈련이 보류되는 대상은 누구인가요?", False),
    ("예비군 훈련 소집통지서는 훈련 며칠 전까지 받아야 하나요?", False),
])
def test_deadline_warning_only_for_postponement_deadline_questions(question, warned):
    text = footer(question)
    assert (DEADLINE_WARNING in text) is warned
    assert text.endswith(DISCLAIMER)
