"""Copilot: 결재 대기 보류·연기 신청 목록과 서류 상태 (조회만, DB를 바꾸지 않는다)."""

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.copilot.approvals import PendingPostponementsArgs
from user.app.copilot.insights import StatusArgs
from user.app.copilot.router import chat
from user.app.copilot.rules import route
from user.app.copilot.schemas import ChatRequest
from user.app.models.person import Person
from user.app.models.postpoment import Postponement


def make_session() -> Session:
	engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
	from user.app import models  # noqa: F401

	models.Person.metadata.create_all(engine)
	return Session(engine)


def seed(db: Session) -> None:
	for number, name in (("26-1", "김하나"), ("26-2", "이둘"), ("26-3", "박셋")):
		db.add(Person(military_number=number, name=name, branch="육군", rank="병장", service_year=5, position="소총수",
			mobilization_status="동원미지정", status="active"))
	db.add_all([
		Postponement(person_id="26-1", type="delay", reason="질병으로 인한 연기 신청", status="pending"),
		Postponement(person_id="26-2", type="hold", reason="국외 체류", status="pending", source_file="a.pdf"),
		Postponement(person_id="26-3", type="delay", reason="학업", status="approved"),
	])
	db.commit()


def ask(db: Session, message: str):
	return chat(ChatRequest(message=message), db)


def test_rules_route_approval_questions() -> None:
	assert route("결재 대기 목록 보여줘") == ("list_pending_postponements", PendingPostponementsArgs())
	assert route("서류가 빠진 연기 신청은?") == (
		"list_pending_postponements", PendingPostponementsArgs(kind="연기", incomplete_documents=True))
	assert route("보류 신청 목록 보여줘") == ("list_pending_postponements", PendingPostponementsArgs(kind="보류"))
	# 개수를 묻는 말은 기존 현황 도구가 계속 처리한다.
	assert route("결재 대기 몇 건이야") == ("summarize_status", StatusArgs(focus="결재"))


def test_lists_only_pending_applications() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "결재 대기 목록 보여줘")
	assert response.tool == "list_pending_postponements"
	assert "2건" in response.message
	assert "김하나(26-1)" in response.message and "이둘(26-2)" in response.message
	assert "박셋" not in response.message  # 이미 승인된 신청은 제외한다.


def test_incomplete_documents_filters_applications() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "서류가 빠진 신청 보여줘")
	# 26-1은 제출 문서가 없어 서류 미비, 26-2는 파일은 있지만 아직 분석·검증 전이다.
	assert "1건" in response.message
	assert "김하나" in response.message and "이둘" not in response.message
	assert "서류 없음" in response.message


def test_query_does_not_change_data() -> None:
	db = make_session()
	seed(db)
	before = db.scalar(select(func.count()).select_from(Postponement))
	ask(db, "결재 대기 목록 보여줘")
	assert db.scalar(select(func.count()).select_from(Postponement)) == before
	assert {row.status for row in db.scalars(select(Postponement)).all()} == {"pending", "approved"}


def test_empty_result_has_clear_message() -> None:
	db = make_session()
	response = ask(db, "결재 대기 목록 보여줘")
	assert "신청이 없어요" in response.message


# ------------------------------------------------------------------ 보고서 초안

def test_report_request_routes_to_draft_not_summary() -> None:
	from user.app.copilot.report import StatusReportArgs

	assert route("오늘 현황 보고용으로 정리해줘") == ("draft_status_report", StatusReportArgs())
	assert route("현황 보고서 작성해줘") == ("draft_status_report", StatusReportArgs())
	assert route("오늘 현황")[0] == "summarize_status"  # 보고라는 말이 없으면 기존 대화용 현황이다.


def test_report_draft_uses_db_numbers() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "오늘 현황 보고용으로 정리해줘")
	assert response.tool == "draft_status_report"
	assert "[예비군 현황 보고]" in response.message
	assert "전체 3명" in response.message
	assert "결재 대기 2건" in response.message and "서류 미비 1건" in response.message  # 26-1은 서류 없음, 26-2는 검증 전
	assert "이상 데이터" in response.message
