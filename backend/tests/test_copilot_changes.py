"""Copilot: 기간 안에 수정된 인원 조회·내보내기. 변경 기록(audit_log)만 읽고 DB는 바꾸지 않는다."""

import csv
import io
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.copilot import briefing, changes, exports
from user.app.copilot.changes import ChangedPeopleArgs
from user.app.copilot.exports import ExportArgs
from user.app.copilot.router import chat
from user.app.copilot.rules import route
from user.app.copilot.schemas import ChatContext, ChatRequest
from user.app.models.audit_log import AuditLog
from user.app.models.person import Person

KST = timezone(timedelta(hours=9))


def make_session() -> Session:
	engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
	from user.app import models  # noqa: F401

	models.Person.metadata.create_all(engine)
	return Session(engine)


def utc(moment: datetime) -> datetime:
	return moment.astimezone(timezone.utc).replace(tzinfo=None)


def seed(db: Session) -> datetime:
	"""한국 시각 오늘 14:00에 편성 변경(김하나)과 출석 수정(이둘), 오늘 03:00 자동 재계산(박셋), 어제 훈련 수정(최넷)."""
	now = datetime.now(KST).replace(hour=14, minute=0, second=0, microsecond=0)
	for number, name in (("26-1", "김하나"), ("26-2", "이둘"), ("26-3", "박셋"), ("26-4", "최넷")):
		db.add(Person(military_number=number, name=name, branch="육군", rank="병장", service_year=5, position="소총수",
			mobilization_status="동원미지정", status="active"))
	db.add_all([
		AuditLog(action="assign", table_name="person", summary="편성 1명", created_at=utc(now),
			detail=json.dumps([{"military_number": "26-1", "name": "김하나", "squad_id": 1}])),
		AuditLog(action="training.recalculate.attendance_record_edited", table_name="person_training", entity_key="26-2",
			created_at=utc(now + timedelta(minutes=30))),
		AuditLog(action="training.recalculate.initial_backfill", table_name="person_training", entity_key="26-3",
			created_at=utc(now.replace(hour=3))),
		AuditLog(action="training_result.history.view", table_name="person_training_history", entity_key="26-3",
			created_at=utc(now)),
		AuditLog(action="training.recalculate.attendance_record_added", table_name="person_training", entity_key="26-4",
			created_at=utc(now - timedelta(days=1))),
	])
	db.commit()
	return now


def ask(db: Session, message: str, context: ChatContext | None = None):
	return chat(ChatRequest(message=message, context=context), db)


def test_rules_route_changed_people_requests() -> None:
	assert route("오늘 수정한 인원 보여줘") == ("list_changed_people", ChangedPeopleArgs(period="오늘"))
	assert route("어제 변경된 사람들") == ("list_changed_people", ChangedPeopleArgs(period="어제"))
	assert route("이번 주에 수정한 인원") == ("list_changed_people", ChangedPeopleArgs(period="이번 주"))
	assert route("최근 7일 수정된 명단 보여줘") == ("list_changed_people", ChangedPeopleArgs(period="최근 7일"))
	assert route("수정한 인원 보여줘") == ("list_changed_people", ChangedPeopleArgs(period="오늘"))  # 기간이 없으면 오늘
	assert route("오늘 수정한 인원들 엑셀로 줘") == ("export_list", ExportArgs(subject="changed_people", period="오늘"))
	assert route("오늘 수정한 인원들 액셀파일로 줘") == ("export_list", ExportArgs(subject="changed_people", period="오늘"))
	# 기존 요청은 그대로
	assert route("최근 변경 기록")[0] == "show_recent_changes"
	assert route("결재 대기 목록 보여줘")[0] == "list_pending_postponements"


def test_lists_only_people_edited_by_a_person_today() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "오늘 수정한 인원 보여줘")
	assert response.tool == "list_changed_people"
	assert "2명" in response.message and "김하나(26-1)" in response.message and "이둘(26-2)" in response.message
	assert "편성 변경" in response.message and "훈련 기록 수정" in response.message
	assert "박셋" not in response.message  # 자동 재계산·조회 기록은 수정이 아니다.
	assert "최넷" not in response.message  # 어제 수정은 오늘이 아니다.
	assert response.ui_actions[-1].label == "오늘 수정된 인원" and set(response.ui_actions[-1].ids) == {"26-1", "26-2"}


def test_periods_cover_yesterday_and_week() -> None:
	db = make_session()
	seed(db)
	assert set(changes.changed_people(db, "어제")) == {"26-4"}
	assert set(changes.changed_people(db, "최근 7일")) == {"26-1", "26-2", "26-4"}
	assert set(changes.changed_people(db, None)) == {"26-1", "26-2", "26-4"}


def test_korean_day_boundary_is_used() -> None:
	"""한국 시각 00:30 변경은 UTC로는 전날이다. 그래도 '오늘'로 센다."""
	db = make_session()
	db.add(Person(military_number="26-1", name="김하나", branch="육군", rank="병장", service_year=5, position="소총수",
		mobilization_status="동원미지정", status="active"))
	midnight = datetime.now(KST).replace(hour=0, minute=30, second=0, microsecond=0)
	db.add(AuditLog(action="training.recalculate.attendance_record_edited", entity_key="26-1", created_at=utc(midnight)))
	db.commit()
	assert set(changes.changed_people(db, "오늘", now=midnight + timedelta(hours=1))) == {"26-1"}
	assert set(changes.changed_people(db, "어제", now=midnight + timedelta(hours=1))) == set()


def test_empty_result_tells_when_it_was_last_edited() -> None:
	db = make_session()
	seed(db)
	db.query(AuditLog).filter(AuditLog.created_at >= utc(datetime.now(KST).replace(hour=0, minute=0, second=0, microsecond=0))).delete()
	db.commit()
	message = ask(db, "오늘 수정한 인원 보여줘").message
	assert "오늘 수정된 인원이 없어요" in message and "마지막 기록은" in message


def test_exports_changed_people_with_what_and_when() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "오늘 수정한 인원들 엑셀로 줘")
	assert response.download.rows == 2
	filename, content, _ = exports.lookup(response.download.url.rsplit("/", 1)[1])
	rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
	assert rows[0][-2:] == ["수정 내용", "마지막 수정"] and "오늘_수정된_인원" in filename
	by_number = {row[0]: row for row in rows[1:]}
	assert set(by_number) == {"26-1", "26-2"} and by_number["26-1"][-2] == "편성 변경" and by_number["26-2"][-2] == "훈련 기록 수정"
	assert by_number["26-1"][-1].endswith("14:00")


def test_previous_changed_list_exports_with_change_columns() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "이 명단 엑셀로 줘", ChatContext(label="오늘 수정된 인원", ids=["26-1"]))
	_, content, _ = exports.lookup(response.download.url.rsplit("/", 1)[1])
	assert "수정 내용" in content.decode("utf-8-sig").splitlines()[0]
	assert response.download.rows == 2  # 목록의 일부가 아니라 같은 기간의 수정 인원 전체를 다시 계산한다.


def test_briefing_and_queries_do_not_change_data() -> None:
	db = make_session()
	seed(db)
	before = db.scalar(select(func.count()).select_from(AuditLog))
	assert any(item.prompt == "오늘 수정한 인원 보여줘" and item.text == "오늘 수정된 인원 2명" for item in briefing.build_briefing(db).items)
	ask(db, "오늘 수정한 인원 보여줘")
	ask(db, "오늘 수정한 인원 엑셀로 줘")
	assert db.scalar(select(func.count()).select_from(AuditLog)) == before


# ------------------------------------------------------------------ 종류를 가린 요청: 편성한 / 결재한

def seed_approval(db: Session) -> None:
	from user.app.models.postpoment import Postponement

	now = datetime.now(KST).replace(hour=15, minute=0, second=0, microsecond=0)
	db.add_all([
		Postponement(person_id="26-3", type="delay", reason="학업", status="approved", approved_at=utc(now)),
		Postponement(person_id="26-4", type="hold", reason="질병", status="pending"),  # 아직 결재 전
	])
	db.commit()


def test_rules_route_kind_specific_requests() -> None:
	assert route("오늘 자동편성한 인원들 액셀로 줘") == (
		"export_list", ExportArgs(subject="changed_people", period="오늘", change_kind="편성"))
	assert route("오늘 편성된 인원 보여줘") == ("list_changed_people", ChangedPeopleArgs(period="오늘", kind="편성"))
	assert route("어제 재편성한 사람") == ("list_changed_people", ChangedPeopleArgs(period="어제", kind="편성"))
	# '결제'는 '결재'의 흔한 오타. 기간이 없으면 오늘.
	assert route("결제한 인원들 액셀로 줘") == ("export_list", ExportArgs(subject="changed_people", period="오늘", change_kind="결재"))
	assert route("이번 주 결재한 인원") == ("list_changed_people", ChangedPeopleArgs(period="이번 주", kind="결재"))
	# 행동을 뜻하는 '편성한'은 기간이 없으면 오늘이다. (화면에서 실제로 쓰신 문장)
	assert route("자동편성한 인원들 액셀로 보여줘") == (
		"export_list", ExportArgs(subject="changed_people", period="오늘", change_kind="편성"))
	assert route("편성한 인원 보여줘") == ("list_changed_people", ChangedPeopleArgs(period="오늘", kind="편성"))
	# 기간 없는 '편성된 인원'과 편성을 시키는 말은 기존 그대로다(편성 여부 조회, 편성 제안).
	assert route("편성된 인원 보여줘")[0] == "search_members"
	assert route("미편성 인원들 자동 편성해줘")[0] == "propose_bulk_assignment"
	assert route("1소대 편성 해제해줘")[0] == "propose_release"
	assert route("결재 대기 목록 보여줘")[0] == "list_pending_postponements"


def test_kind_filters_people_and_includes_approvals() -> None:
	db = make_session()
	seed(db)
	seed_approval(db)
	assert set(changes.changed_people(db, "오늘", kind="편성")) == {"26-1"}
	assert set(changes.changed_people(db, "오늘", kind="훈련 기록")) == {"26-2"}
	assert set(changes.changed_people(db, "오늘", kind="결재")) == {"26-3"}  # 결재 전(pending)인 26-4는 아니다.
	assert set(changes.changed_people(db, "오늘")) == {"26-1", "26-2", "26-3"}
	message = ask(db, "오늘 자동편성한 인원 보여줘").message
	assert message.startswith("오늘 편성된 인원은 1명이에요") and "김하나" in message and "이둘" not in message


def test_exports_by_kind_and_keeps_kind_from_previous_list() -> None:
	db = make_session()
	seed(db)
	seed_approval(db)
	response = ask(db, "결제한 인원들 액셀로 줘")
	_, content, _ = exports.lookup(response.download.url.rsplit("/", 1)[1])
	rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
	assert [row[0] for row in rows[1:]] == ["26-3"] and rows[1][-2] == "결재 승인"
	again = ask(db, "이 명단 엑셀로 줘", ChatContext(label="오늘 편성된 인원", ids=["26-1"]))
	assert again.download.rows == 1 and "오늘_편성된_인원" in again.download.filename


def test_unknown_word_read_as_a_name_gets_a_helpful_message() -> None:
	from user.app.copilot.rules import route as route_text

	db = make_session()
	seed(db)
	# 규칙이 알지 못하는 '입대한'은 되묻는다. 이름처럼 읽힌 단어가 못 찾아지면 이름이 없다는 사실과 쓸 수 있는 표현을 알려 준다.
	response = ask(db, "홍길동 엑셀로 줘")
	assert response.download is None and "'홍길동'" in response.message and "조건을 말씀하신 거라면" in response.message
	assert route_text("홍길동 엑셀로 줘")[0] == "export_list"


def test_changed_people_is_a_note_not_a_task() -> None:
	"""오늘 수정된 인원은 처리할 일이 아니라 참고 정보라서 아이콘 배지 숫자에 세지 않는다."""
	db = make_session()
	seed(db)
	by_prompt = {item.prompt: item for item in briefing.build_briefing(db).items}
	assert by_prompt["오늘 수정한 인원 보여줘"].task is False
	from user.app.copilot.briefing import TodoArgs, show_todo

	message = show_todo(db, TodoArgs()).message
	assert "참고: 오늘 수정된 인원 2명" in message and "· 오늘 수정된 인원" not in message
	assert message.startswith("오늘 확인할 일 ")  # 건수는 참고 정보를 뺀 할 일만 센다.
	tasks = len([item for item in briefing.build_briefing(db).items if item.task])
	assert message.startswith(f"오늘 확인할 일 {tasks}건이에요.")
