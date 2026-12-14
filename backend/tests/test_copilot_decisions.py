"""Copilot: 채팅으로 결재 제안 → [승인] 후 기존 처리 함수로 실행."""

from datetime import date

import pytest
from sqlalchemy.orm import Session

from backend.tests.support.database import make_session
from backend.tests.support.formation import ROOT
from backend.tests.support.transfers import add_squad
from user.app.api.transfers import submit_transfer_intake
from user.app.copilot import decisions
from user.app.copilot.decisions import DecideArgs, DecideTransferArgs
from user.app.copilot.router import _apply, chat
from user.app.copilot.rules import route
from user.app.copilot.schemas import ApplyRequest, ChatRequest
from user.app.models.audit_log import AuditLog
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.transfer_intake import TransferIntake
from user.app.schemas.transfer_intake import TransferIntakeCreate, TransferPersonDetails, TransferTrainingRecord
from user.app.services.auth import _unauthenticated_user


def seed(db: Session) -> None:
	for number, name in (("26-1", "김하나"), ("26-2", "이두리")):
		db.add(Person(military_number=number, name=name, branch="육군", rank="병장", service_year=5, position="소총수",
			mobilization_status="동원미지정", status="active"))
		db.add(Postponement(person_id=number, type="delay", reason="질병", status="pending",
			start_date=date(2026, 5, 11), end_date=date(2026, 5, 13)))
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
	item = db.query(Postponement).filter_by(person_id="26-1").one()
	assert item.status == "approved"
	assert (item.start_date, item.end_date) == (date(2026, 5, 11), date(2026, 5, 13))
	assert db.query(Postponement).filter_by(person_id="26-2").one().status == "pending"
	_apply(ApplyRequest(kind="decide_postponement", decision="revoke", decision_ids=ids), db, _unauthenticated_user())
	assert item.status == "revoked"


@pytest.mark.parametrize("start,end", [
	(None, None),
	(None, date(2026, 5, 13)),
	(date(2026, 5, 11), None),
	(date(2026, 5, 13), date(2026, 5, 11)),
])
def test_invalid_period_blocks_approval_proposal_and_stale_card(start, end) -> None:
	db = make_session()
	seed(db)
	item = db.query(Postponement).filter_by(person_id="26-1").one()
	item.start_date, item.end_date = start, end
	db.commit()
	response = chat(ChatRequest(message="김하나 연기 승인해줘"), db)
	assert response.proposal is None and "시작일과 종료일" in response.message
	with pytest.raises(ValueError, match="종료일"):
		decisions.apply_decisions(db, "decide_postponement", "approve", [item.id], _unauthenticated_user())
	assert item.status == "pending" and (item.start_date, item.end_date) == (start, end)
	assert chat(ChatRequest(message="김하나 연기 반려해줘"), db).proposal.decision == "reject"


def test_linked_document_requires_review_for_approval_but_can_be_rejected(monkeypatch) -> None:
	from classifier_agent import submissions

	db = make_session()
	seed(db)
	item = db.query(Postponement).filter_by(person_id="26-1").one()
	item.classifier_submission_id = "qwen_" + "a" * 32
	item.category = "postponement.illness"
	db.commit()
	monkeypatch.setattr(submissions, "connect", lambda: db.connection().connection.driver_connection)
	submissions.initialize_schema(submissions.connect())
	submissions.save({"id": item.classifier_submission_id, "status": "pending", "military_number": item.person_id,
		"application_type": item.category, "verification": {"result": "sufficient"}, "review_revision": 2})
	for text in ("김하나 연기 승인해줘", "연기 신청 승인해줘"):
		response = chat(ChatRequest(message=text), db)
		assert response.proposal is None and "검토함" in response.message
	with pytest.raises(ValueError, match="최신 문서"):
		decisions.apply_decisions(db, "decide_postponement", "approve", [item.id], _unauthenticated_user())
	assert item.status == "pending"
	decisions.apply_decisions(db, "decide_postponement", "reject", [item.id], _unauthenticated_user())
	assert item.status == "rejected"
	document = submissions.get(item.classifier_submission_id)
	assert document["status"] == "declined" and document["review_revision"] == 3


def test_apply_reports_items_it_could_not_process() -> None:
	db = make_session()
	seed(db)
	with pytest.raises(ValueError):
		decisions.apply_decisions(db, "decide_postponement", "approve", [9999], _unauthenticated_user())


@pytest.mark.parametrize("decision,unit,expected,squad", [
	("approve", ROOT, "confirmed", 1),
	("approve", "타동대", "confirmed", None),
	("reject", ROOT, "rejected", None),
	("revoke", ROOT, "pending", None),
	(None, ROOT, "pending", None),
])
def test_transfer_decisions_use_intake_defaults_and_preserve_actor(decision, unit, expected, squad) -> None:
	with make_session() as db:
		add_squad(db, 1)
		transfer = submit_transfer_intake(TransferIntakeCreate(person=TransferPersonDetails(
			military_number="26-70000030", name="홍길동", branch="육군", rank="병장", service_year=2,
			position="소총수", mobilization_status="동원지정", unit=unit)), db)
		request = ApplyRequest(kind="decide_transfer", decision=decision, decision_ids=[transfer.id])
		actor = _unauthenticated_user()
		if expected == "pending":
			with pytest.raises(ValueError):
				_apply(request, db, actor)
		else:
			_apply(request, db, actor)
			assert db.query(AuditLog).filter_by(action="transfer.confirm" if decision == "approve" else "transfer.reject",
				record_id=transfer.id).one().actor_label == actor.username
		assert db.get(TransferIntake, transfer.id).status == expected
		person = db.get(Person, transfer.military_number)
		if expected == "confirmed":
			assert person.unit == unit and person.squad_id == squad
		else:
			assert person is None


def test_transfer_review_warning_requires_manual_confirmation() -> None:
	with make_session() as db:
		add_squad(db, 1)
		transfer = submit_transfer_intake(TransferIntakeCreate(
			person=TransferPersonDetails(military_number="26-70000030", name="홍길동", branch="육군", rank="병장",
				service_year=2, position="소총수", mobilization_status="동원지정", unit=ROOT),
			training_records=[TransferTrainingRecord(service_year=1, training_year=date.today().year - 1,
				training_type="동원훈련Ⅰ형", training_hours=0, attendance_status="무단불참", confirmed_by="담당자")],
		), db)
		with pytest.raises(ValueError, match="전입 화면에서 고발 검토 경고"):
			decisions.apply_decisions(db, "decide_transfer", "approve", [transfer.id], _unauthenticated_user())
		assert db.get(TransferIntake, transfer.id).status == "pending"
		assert db.get(Person, transfer.military_number) is None
