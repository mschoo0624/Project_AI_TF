"""Copilot: 채팅으로 결재 제안 → [승인] 후 기존 처리 함수로 실행."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.copilot import decisions
from user.app.copilot.decisions import DecideArgs, DecideTransferArgs
from user.app.copilot.router import _apply, chat
from user.app.copilot.rules import route
from user.app.copilot.schemas import ApplyRequest, ChatRequest
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.services.auth import _unauthenticated_user


def make_session() -> Session:
	engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
	from user.app import models  # noqa: F401

	models.Person.metadata.create_all(engine)
	return Session(engine)


def seed(db: Session) -> None:
	for number, name in (("26-1", "김하나"), ("26-2", "이두리")):
		db.add(Person(military_number=number, name=name, branch="육군", rank="병장", service_year=5, position="소총수",
			mobilization_status="동원미지정", status="active"))
		db.add(Postponement(person_id=number, type="delay", reason="질병", status="pending"))
	db.commit()


@pytest.mark.parametrize("text, expected", [
	("김하나 연기 승인해줘", DecideArgs(action="approve", kind="연기", name="김하나")),
	("연기 신청 반려해줘", DecideArgs(action="reject", kind="연기")),
	("김하나 연기 승인 취소해줘", DecideArgs(action="revoke", kind="연기", name="김하나")),
	("홍길동 전입 확정해줘", DecideTransferArgs(action="approve", name="홍길동")),
	("홍길동 전입 반려해줘", DecideTransferArgs(action="reject", name="홍길동")),
])
def test_decision_requests_are_routed_by_rule(text, expected) -> None:
	assert route(text)[1] == expected


def test_lists_and_other_confirmations_are_not_decisions() -> None:
	assert route("결재 대기 목록 보여줘")[0] == "list_pending_postponements"
	assert route("편성 확정해줘") is None or route("편성 확정해줘")[0] != "propose_postponement_decision"


def test_proposal_lists_targets_and_changes_nothing() -> None:
	db = make_session()
	seed(db)
	response = chat(ChatRequest(message="김하나 연기 승인해줘"), db)
	assert response.proposal is not None and response.proposal.kind == "decide_postponement"
	assert [item.person_id for item in response.proposal.decisions] == ["26-1"]
	assert db.query(Postponement).filter_by(status="pending").count() == 2  # 제안만 했다


def test_bulk_approve_without_name_only_includes_sufficient_documents() -> None:
	db = make_session()
	seed(db)
	response = chat(ChatRequest(message="연기 신청 승인해줘"), db)
	assert response.proposal is None and "충족" in response.message  # 서류가 없으면 일괄 승인에서 제외


def test_bulk_reject_without_target_is_refused() -> None:
	db = make_session()
	seed(db)
	assert chat(ChatRequest(message="신청 반려해줘"), db).proposal is None


def test_apply_runs_the_existing_handler() -> None:
	db = make_session()
	seed(db)
	proposal = chat(ChatRequest(message="김하나 연기 승인해줘"), db).proposal
	ids = [item.id for item in proposal.decisions]
	message = _apply(ApplyRequest(kind="decide_postponement", decision="approve", decision_ids=ids), db, _unauthenticated_user())
	assert "1건을 승인" in message
	assert db.query(Postponement).filter_by(person_id="26-1").one().status == "approved"
	assert db.query(Postponement).filter_by(person_id="26-2").one().status == "pending"


def test_apply_reports_items_it_could_not_process() -> None:
	db = make_session()
	seed(db)
	with pytest.raises(ValueError):
		decisions.apply_decisions(db, "decide_postponement", "approve", [9999], _unauthenticated_user())
