"""문장 → 규칙 해석 표. 사용자가 보고한 문장은 여기에 한 줄씩 추가해 같은 버그가 돌아오지 않게 한다.

기대값: (도구 이름, 조건 dict) / Unparsed([...]) / None(규칙 대상 아님 → LLM)
"""

import pytest
from sqlalchemy.orm import Session

from user.app.copilot import llm
from user.app.copilot.router import chat
from user.app.copilot.rules import Unparsed, route
from user.app.copilot.schemas import ChatContext, ChatRequest
from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.models.squad import Squad

S, B, R = "search_members", "propose_bulk_assignment", "propose_release"

PHRASINGS = [
	# 인원 검색
	("1소대 육군 간부 보여줘", (S, {"platoon": "1소대", "branch": "육군", "category": "간부"})),
	("미편성 전입자 명단", (S, {"assigned": False, "transfer_only": True})),
	("해병대 병장 몇 명이야", (S, {"branch": "해병대", "rank": "병장"})),
	("간부들은 누구야", (S, {"category": "간부"})),
	("1소대의 병사들 보여줘", (S, {"platoon": "1소대", "category": "병사"})),
	("미지정 병사들 보여줘", (S, {"category": "병사", "assigned": False})),
	("편성 부대 미지정 병사들 보여줘", (S, {"category": "병사", "assigned": False})),
	("부대 없는 병사 보여줘", (S, {"category": "병사", "assigned": False})),
	("배정 안 된 해군 보여줘", (S, {"branch": "해군", "assigned": False})),
	("소대 없는 인원 보여줘", (S, {"assigned": False})),
	("소대 미편성 인원 보여줘", (S, {"assigned": False})),
	("소대에 편성 안 된 인원 보여줘", (S, {"assigned": False})),
	("1소대 미편성 인원 보여줘", (S, {"platoon": "1소대", "assigned": False})),
	("1소대 편성 안 된 인원 보여줘", (S, {"platoon": "1소대", "assigned": False})),
	("올해 교육 시간 못 채운 사람", (S, {"training": "shortfall"})),
	("1소대 병사 훈련 미이수자", (S, {"platoon": "1소대", "category": "병사", "training": "shortfall"})),
	("교육 미달자 중에서 편성 부대가 없는 인원들 보여줘", (S, {"assigned": False, "training": "shortfall"})),
	("편성된 인원 중 교육 미이수자", (S, {"assigned": True, "training": "shortfall"})),
	("고발 대상자 중 해군", (S, {"branch": "해군", "training": "prosecution"})),
	("정태윤 이병 보여줘", (S, {"rank": "이병", "name": "정태윤"})),
	("편성되지 않은 병사 명단", (S, {"category": "병사", "assigned": False})),
	("미배정 인원 보여줘", (S, {"assigned": False})),
	("1소대 병사 교육 미달자 보여줘", (S, {"platoon": "1소대", "category": "병사", "training": "shortfall"})),
	("고발 대상자 보여줘", (S, {"training": "prosecution"})),
	# 편성 해제
	("0년차 편성된 사람 빼줘", (R, {"service_year": 0})),
	("1소대 0년차 편성 해제해줘", (R, {"platoon": "1소대", "service_year": 0})),
	("편성 대상 아닌 사람 편성 해제해줘", (R, {"not_assignable": True})),
	("정태윤 편성 해제해줘", (R, {"name": "정태윤"})),
	("정태윤은 편성에서 빼줘", (R, {"name": "정태윤"})),
	("1소대 3분대 비워줘", (R, {"platoon": "1소대", "squad": "3분대"})),
	# 일괄 편성
	("미편성 인원들 편성해줘", (B, {})),
	("해군 전입자들 다 배치해줘", (B, {"branch": "해군", "transfer_only": True})),
	("미편성 병사 중 교육 미달자 편성해줘", (B, {"category": "병사", "training": "shortfall"})),
	("이들 다 배치해줘", (B, {})),
	("미편성 인원들 편성 해주세요", (B, {})),
	# 개인·전입자 편성
	("정태윤 이병 자동편성 해주세요", ("recommend_squad_for_transfer", {"name": "정태윤"})),
	("방금 등록한 전입자 어디 편성하면 돼?", ("recommend_squad_for_transfer", {})),
	("26-TEST-003 분대 추천해줘", ("recommend_squad_for_transfer", {"military_number": "26-TEST-003"})),
	("박성민 어디로 편성해?", ("recommend_squad_for_transfer", {"name": "박성민"})),
	("어디로 편성해?", ("recommend_squad_for_transfer", {})),
	# 재편성
	("정태윤은 1소대에 있으면 안돼. 재편성해줘", ("propose_move", {"name": "정태윤은", "avoid_platoon": "1소대"})),
	("정태윤 이병 다른 소대로 편성 해주세요", ("propose_move", {"name": "정태윤", "other_platoon": True})),
	("정태윤 1소대 말고 다른 데로 옮겨줘", ("propose_move", {"name": "정태윤", "avoid_platoon": "1소대"})),
	("재편성해줘", ("propose_move", {})),
	# 빈자리 부족 안내
	("분대 추가해줘", ("explain_squad_shortage", {})),
	# 데이터 점검
	("이상 데이터 점검해줘", ("check_data_issues", {})),
	# 변경 이력
	("최근 변경 기록", ("show_recent_changes", {})),
	# 현황
	("오늘 현황", ("summarize_status", {})),
	("보류자 몇 명이야", ("summarize_status", {"focus": "보류"})),
	# 개인 요약
	("홍길동 정보", ("person_summary", {"name": "홍길동"})),
	("훈련병005 정보", ("person_summary", {"name": "훈련병005"})),
	# 미해석 조건은 임의로 버리지 않는다
	("소대 인원 보여줘", Unparsed(["소대"], "몇 소대인지 숫자로 함께 말씀해 주세요. 예: \"1소대 인원 보여줘\"")),
	("분대 인원 보여줘", Unparsed(["분대"], "몇 분대인지 숫자로 함께 말씀해 주세요. 예: \"1소대 3분대 인원 보여줘\"")),
	("해군 빼고 병사 보여줘", Unparsed(["빼고"])),
	("보류 안 된 병사 보여줘", Unparsed(["보류", "안", "된"])),
	("교육 미달자 중 운전병 보여줘", Unparsed(["운전병"])),
	("작년 미편성 인원 보여줘", Unparsed(["작년"])),
	("해군 빼고 교육 미달자 보여줘", Unparsed(["빼고"])),
	("내일 날씨 알려줘", Unparsed(["내일", "날씨"])),
	# 규칙 대상이 아닌 요청
	("안녕", None),
	("인원 보여줘", None),
]


@pytest.mark.parametrize(("message", "expected"), PHRASINGS, ids=[message for message, _ in PHRASINGS])
def test_phrasing(message, expected) -> None:
	routed = route(message)
	if isinstance(expected, tuple):
		assert routed is not None and not isinstance(routed, Unparsed), routed
		assert (routed[0], routed[1].model_dump(exclude_defaults=True)) == expected
	else:
		assert routed == expected


# ------------------------------------------------------------- 응답에서 확인

def seed(db: Session) -> None:
	db.add_all([Squad(id=1, name="1분대")])
	db.add_all([
		OrganizationNode(id=1, kind="root", name="전투편성"),
		OrganizationNode(id=10, parent_id=1, kind="platoon", name="1소대"),
		OrganizationNode(id=11, parent_id=10, kind="squad", name="1분대", squad_id=1, planned_strength=11),
	])
	for number, branch, year, squad in (("a", "육군", 5, 1), ("b", "해군", 5, None), ("c", "육군", 0, 1), ("d", "육군", 5, None)):
		db.add(Person(military_number=number, name=number, branch=branch, rank="병장", service_year=year,
			position="소총수", mobilization_status="동원미지정", status="active", squad_id=squad))
	db.commit()


def test_answer_shows_applied_conditions(db) -> None:
	seed(db)
	response = chat(ChatRequest(message="미편성 병사 교육 미달자 보여줘"), db)
	assert response.conditions == ["미편성", "병사", "교육 미달"]


def test_unparsed_without_llm_names_the_words(db, monkeypatch) -> None:
	seed(db)
	def unavailable(message):
		raise llm.LLMUnavailable("꺼져 있음")

	monkeypatch.setattr(llm, "choose_tool", unavailable)
	response = chat(ChatRequest(message="해군 빼고 병사 보여줘"), db)
	assert response.unparsed == ["빼고"]
	assert response.message.startswith("'빼고'는 아직 조건으로 이해하지 못했어요.")
	assert response.ui_actions == []  # 조건을 빼고 명단을 보여주지 않는다


def test_release_by_name(db) -> None:
	seed(db)
	db.add(Person(military_number="26-9", name="정태윤", branch="육군", rank="이병", service_year=1,
		position="행정병", mobilization_status="동원지정", status="active", squad_id=1))
	db.commit()
	response = chat(ChatRequest(message="정태윤 편성 해제해줘"), db)
	assert response.conditions == ["편성된", "'정태윤'"]
	assert [item.person_id for item in response.proposal.assignments] == ["26-9"]
	assert response.message.startswith("편성된 '정태윤' 1명")
	assert chat(ChatRequest(message="정태윤 보여줘"), db).message.startswith("'정태윤'은 1명")


def test_bare_platoon_is_asked_back_without_llm(db, monkeypatch) -> None:
	seed(db)
	def must_not_call(message):
		raise AssertionError("숫자 없는 소대는 LLM에 넘기지 않는다")

	monkeypatch.setattr(llm, "choose_tool", must_not_call)
	response = chat(ChatRequest(message="소대 인원 보여줘"), db)
	assert response.message.startswith("몇 소대인지")
	assert response.ui_actions == []


def test_follow_up_keeps_conditions_said_with_reference(db) -> None:
	seed(db)
	context = ChatContext(label="1분대", ids=["a", "c"])
	response = chat(ChatRequest(message="저 인원들 중 0년차 편성 해제해줘", context=context), db)
	assert [item.person_id for item in response.proposal.assignments] == ["c"]
