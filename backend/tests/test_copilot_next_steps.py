"""Copilot: 목록 답변에 이름이 보이고, 결과에서 바로 이어 갈 작업 버튼이 붙는다."""

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.copilot.router import chat
from user.app.copilot.rules import route
from user.app.copilot.schemas import ChatContext, ChatRequest
from user.app.models.person import Person
from user.app.models.postpoment import Postponement


def make_session() -> Session:
	engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
	from user.app import models  # noqa: F401

	models.Person.metadata.create_all(engine)
	return Session(engine)


def seed(db: Session) -> None:
	for number, name in (("26-1", "김하나"), ("26-2", "이두리")):
		db.add(Person(military_number=number, name=name, branch="육군", rank="병장", service_year=5, position="소총수",
			mobilization_status="동원미지정", status="active"))
	db.add(Postponement(person_id="26-1", type="delay", reason="질병", status="pending"))
	db.commit()


def test_list_answers_name_the_people_and_offer_next_steps() -> None:
	db = make_session()
	seed(db)
	response = chat(ChatRequest(message="육군 병장 보여줘"), db)
	assert "김하나(26-1)" in response.message and "이두리(26-2)" in response.message
	prompts = [item.prompt for item in response.suggestions]
	assert "26-1 정보 보여줘" in prompts and "이 명단 엑셀로 줘" in prompts


def test_next_step_prompts_are_understood_by_the_rules() -> None:
	assert route("26-1 정보 보여줘")[0] == "person_summary"
	assert route("26-1 재편성해줘")[0] == "propose_move"
	assert route("26-1 편성 해제해줘")[0] == "propose_release"
	assert route("26-1 어디 편성해?")[0] == "recommend_squad_for_transfer"
	assert route("26-1 연기 승인해줘")[0] == "propose_postponement_decision"


def test_person_summary_offers_actions_for_that_person() -> None:
	db = make_session()
	seed(db)
	labels = [item.label for item in chat(ChatRequest(message="26-1 정보 보여줘"), db).suggestions]
	assert "연기 승인" in labels and "연기 반려" in labels and "분대 추천" in labels


def test_this_person_refers_to_the_last_answer() -> None:
	db = make_session()
	seed(db)
	context = ChatContext(label="김하나", ids=["26-1"])
	assert "김하나" in chat(ChatRequest(message="이 사람 정보 보여줘", context=context), db).message
	assert "알려 주세요" in chat(ChatRequest(message="이 사람 정보 보여줘"), db).message


def test_pending_transfer_requests_are_listed_not_guessed_as_postponements() -> None:
	from user.app.copilot.decisions import PendingTransfersArgs
	from user.app.models.transfer_intake import TransferIntake
	for text in ("전입 확인 대기 인원들 보여줘", "전입 신청 보여줘", "전입 대기 목록"):
		assert route(text) == ("list_pending_transfers", PendingTransfersArgs())
	assert route("전입자 보여줘")[0] == "search_members"  # 이미 등록된 전입자 조회는 그대로
	db = make_session()
	assert "없어요" in chat(ChatRequest(message="전입 확인 대기 인원들 보여줘"), db).message
	db.add(TransferIntake(military_number="27-9", person_details={"name": "홍길동", "branch": "육군", "rank": "병장"},
		training_records=[], status="pending"))
	db.commit()
	response = chat(ChatRequest(message="전입 확인 대기 인원들 보여줘"), db)
	assert "홍길동(27-9)" in response.message and "1건" in response.message
	assert "27-9 전입 확정해줘" in [item.prompt for item in response.suggestions]
	assert route("27-9 전입 확정해줘")[0] == "propose_transfer_decision"

	assert [(a.type, a.subtab) for a in response.ui_actions] == [("navigate", "transfers"), ("highlight", "transfers")]
	assert response.ui_actions[1].ids == ["27-9"]


def test_work_log_can_be_exported() -> None:
	from datetime import datetime
	from user.app.copilot.exports import ExportArgs
	from user.app.models.audit_log import AuditLog
	assert route("오늘 처리한 업무 액셀로 줘") == ("export_list", ExportArgs(subject="work_log", period="오늘"))
	assert route("이번 주 한 일 엑셀로 줘") == ("export_list", ExportArgs(subject="work_log", period="이번 주"))
	db = make_session()
	assert "만들지 않았어요" in chat(ChatRequest(message="오늘 처리한 업무 엑셀로 줘"), db).message
	db.add(AuditLog(action="training_schedule.create", actor_label="a", created_at=datetime.utcnow()))
	db.commit()
	response = chat(ChatRequest(message="오늘 처리한 업무 엑셀로 줘"), db)
	assert response.download is not None and response.download.rows == 1
