"""Copilot: 명단·신청 내보내기(CSV), 오늘 확인할 일(브리핑), 결재 답변의 관련 법령. 모두 조회만 한다."""

import csv
import io

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.copilot import briefing, exports, laws
from user.app.copilot.exports import ExportArgs
from user.app.copilot.router import chat
from user.app.copilot.rules import Unparsed, route
from user.app.copilot.schemas import ChatContext, ChatRequest
from user.app.models.person import Person
from user.app.models.postpoment import Postponement


def make_session() -> Session:
	engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
	from user.app import models  # noqa: F401

	models.Person.metadata.create_all(engine)
	return Session(engine)


def seed(db: Session) -> None:
	for number, name, branch in (("26-1", "김하나", "육군"), ("26-2", "이둘", "해군"), ("26-3", "박셋", "육군")):
		db.add(Person(military_number=number, name=name, branch=branch, rank="병장", service_year=5, position="소총수",
			mobilization_status="동원미지정", status="active"))
	db.add_all([
		Postponement(person_id="26-1", type="delay", reason="=HYPERLINK(\"http://x\")", status="pending"),
		Postponement(person_id="26-2", type="hold", reason="국외 체류", status="pending", source_file="a.pdf"),
		Postponement(person_id="26-3", type="delay", reason="학업", status="approved"),
	])
	db.commit()


def ask(db: Session, message: str, context: ChatContext | None = None):
	return chat(ChatRequest(message=message, context=context), db)


def read_csv(response) -> list[list[str]]:
	filename, content, rows = exports.lookup(response.download.url.rsplit("/", 1)[1])
	assert filename == response.download.filename and rows == response.download.rows
	assert content.startswith(b"\xef\xbb\xbf")  # Excel이 한글을 깨뜨리지 않게 BOM이 있다.
	return list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))


@pytest.fixture(autouse=True)
def _no_law_search(monkeypatch):
	monkeypatch.setattr(laws, "_pipeline", lambda: None)
	laws._cache.clear()


# ------------------------------------------------------------------ 라우팅

def test_rules_route_export_requests() -> None:
	assert route("서류 미비자 엑셀로 줘") == ("export_list", ExportArgs(subject="pending_postponements", incomplete_documents=True))
	assert route("결재 대기 연기 신청 엑셀로 내보내줘") == ("export_list", ExportArgs(subject="pending_postponements", kind="연기"))
	assert route("육군 병장 엑셀로 줘") == ("export_list", ExportArgs(branch="육군", rank="병장"))
	assert route("전체 인원 엑셀로 줘") == ("export_list", ExportArgs(everyone=True))
	# 조건이 없으면 직전 명단을 뜻한다(라우터가 채운다). '명단'을 사람 이름으로 읽지 않는다.
	assert route("명단 엑셀로 줘") == ("export_list", ExportArgs())
	assert route("이 명단 엑셀로 줘") == ("export_list", ExportArgs())
	# 이해하지 못한 말이 남으면 추측하지 않는다.
	assert isinstance(route("해군 빼고 엑셀로 줘"), Unparsed)
	# 내보내기 말이 없으면 기존 조회 그대로.
	assert route("결재 대기 목록 보여줘")[0] == "list_pending_postponements"


# ------------------------------------------------------------------ 내보내기

def test_exports_pending_applications_with_document_state() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "결재 대기 신청 엑셀로 줘")
	assert response.tool == "export_list" and response.download.rows == 2
	assert response.download.filename.endswith(".csv") and "결재_대기" in response.download.filename
	rows = read_csv(response)
	assert rows[0][:3] == ["군번", "이름", "구분"]
	assert {row[0] for row in rows[1:]} == {"26-1", "26-2"}  # 승인된 26-3은 빠진다.
	by_number = {row[0]: row for row in rows[1:]}
	assert by_number["26-1"][5] == "서류 없음" and by_number["26-2"][5] == "검증 전"
	assert "'=HYPERLINK" in by_number["26-1"][4]  # 수식으로 실행되지 않게 막는다.


def test_exports_only_incomplete_documents() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "서류가 빠진 신청 엑셀로 줘")
	assert response.download.rows == 1
	assert [row[0] for row in read_csv(response)[1:]] == ["26-1"]


def test_exports_members_by_condition() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "육군 병장 엑셀로 줘")
	rows = read_csv(response)
	assert rows[0][:2] == ["군번", "이름"]
	assert [row[0] for row in rows[1:]] == ["26-1", "26-3"]
	assert "미편성" in rows[1]


def test_exports_previous_list_when_no_condition_given() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "이 명단 엑셀로 줘", ChatContext(label="해군", ids=["26-2"]))
	assert [row[0] for row in read_csv(response)[1:]] == ["26-2"]
	# 직전 답변이 결재 신청 목록이었으면 사람 명단이 아니라 신청을 내보낸다.
	response = ask(db, "엑셀로 줘", ChatContext(label="서류 미비 결재 대기 보류·연기 신청", ids=["26-1"]))
	rows = read_csv(response)
	assert rows[0][2] == "구분" and [row[0] for row in rows[1:]] == ["26-1"]


def test_previous_shortfall_list_keeps_training_columns() -> None:
	db = make_session()
	seed(db)
	direct = read_csv(ask(db, "교육 미달자 엑셀로 줘"))
	again = read_csv(ask(db, "이 명단 엑셀로 줘", ChatContext(label="교육 미달자", ids=[row[0] for row in direct[1:]])))
	assert "남은 시간" in direct[0] and again == direct


def test_previous_list_intersects_training_filters_without_adding_other_members() -> None:
	db = make_session()
	seed(db)
	direct = read_csv(ask(db, "교육 미달자 엑셀로 줘"))
	again = read_csv(exports.export_list(db, ExportArgs(
		military_numbers=["26-1", "26-2"], branch="육군", training="shortfall")))
	assert [row[0] for row in again[1:]] == ["26-1"]
	assert again == [direct[0], direct[1]]


def test_llm_cannot_export_everyone_after_rules_dropped_a_condition(monkeypatch) -> None:
	"""'오늘 입대한 인원들 엑셀로 줘': 규칙이 '오늘 입대한'을 못 알아들었는데 LLM이 이를 버리고 전체를 내보내면 안 된다."""
	from user.app.copilot import llm

	monkeypatch.setattr(llm, "choose_tool", lambda message, timeout=None: ("export_list", {"everyone": True}))
	db = make_session()
	seed(db)
	files_before = len(exports._files)
	response = ask(db, "오늘 입대한 인원들 엑셀로 줘")
	assert response.download is None and len(exports._files) == files_before
	assert "'오늘'" in response.message and "'입대한'" in response.message and response.unparsed == ["오늘", "입대한"]
	# '전체 인원'은 LLM이 아니라 규칙이 읽었을 때만 켜진다.
	assert "everyone" not in ExportArgs.model_json_schema()["properties"]
	assert route("전체 인원 엑셀로 줘")[1].everyone is True


def test_common_misspelling_of_excel_is_understood() -> None:
	assert route("전체 인원 액셀파일로 줘") == ("export_list", ExportArgs(everyone=True))
	assert route("서류 미비자 액셀로 줘") == ("export_list", ExportArgs(subject="pending_postponements", incomplete_documents=True))


def test_export_without_any_list_asks_back_and_creates_no_file() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "엑셀로 줘")
	assert response.download is None and "어떤 명단" in response.message


def test_export_with_no_matching_people_makes_no_file() -> None:
	db = make_session()
	seed(db)
	response = ask(db, "공군 병장 엑셀로 줘")
	assert response.download is None and "없어서 파일을 만들지 않았어요" in response.message


def test_export_does_not_change_data() -> None:
	db = make_session()
	seed(db)
	before = (db.scalar(select(func.count()).select_from(Postponement)), db.scalar(select(func.count()).select_from(Person)))
	ask(db, "결재 대기 신청 엑셀로 줘")
	ask(db, "전체 인원 엑셀로 줘")
	assert (db.scalar(select(func.count()).select_from(Postponement)), db.scalar(select(func.count()).select_from(Person))) == before


def test_downloads_expire_and_are_limited(monkeypatch) -> None:
	assert exports.lookup("unknown-token") is None
	first = exports.store("a.csv", ["x"], [["1"]])
	assert exports.lookup(first.url.rsplit("/", 1)[1]) is not None
	for number in range(exports.MAX_FILES):
		exports.store(f"{number}.csv", ["x"], [["1"]])
	assert exports.lookup(first.url.rsplit("/", 1)[1]) is None  # 가장 오래된 파일부터 지워진다.
	monkeypatch.setattr(exports, "TTL_SECONDS", 0)
	first = exports.store("expired.csv", ["x"], [["1"]])
	assert exports.lookup(first.url.rsplit("/", 1)[1]) is None
	assert "filename*=UTF-8''" in exports.content_disposition("서류 미비_20261124.csv")


# ------------------------------------------------------------------ 오늘 확인할 일

def test_briefing_lists_only_nonzero_items() -> None:
	db = make_session()
	seed(db)
	items = {item.prompt: item.text for item in briefing.build_briefing(db).items}
	assert items["결재 대기 목록 보여줘"] == "보류·연기 결재 대기 2건"
	flags = {item.prompt: item.task for item in briefing.build_briefing(db).items}
	assert flags["결재 대기 목록 보여줘"] is True  # 처리할 일은 아이콘 배지 숫자에 센다.
	assert items["서류가 빠진 신청 보여줘"] == "서류가 빠진 신청 1건"
	assert "방금 등록한 전입자 어디 편성하면 돼?" not in items  # 0건이면 보여 주지 않는다.
	# 모든 항목의 문장은 그대로 물었을 때 이해되는 요청이어야 한다.
	for prompt in items:
		assert not isinstance(route(prompt), Unparsed)


def test_briefing_is_empty_when_nothing_to_do() -> None:
	db = make_session()
	assert briefing.build_briefing(db).items == []


# ------------------------------------------------------------------ 관련 법령

class _FakeHit:
	def to_dict(self) -> dict:
		return {"title": "예비군법 시행규칙 제18조(동원 등의 보류 또는 연기 원서의 제출 등)", "passages": ["제1항", "전문"]}


class _FakeRag:
	def __init__(self) -> None:
		self.calls: list[str] = []

	def search(self, question: str, top_k: int) -> list[_FakeHit]:
		self.calls.append(question)
		return [_FakeHit()]


def test_pending_list_cites_related_laws(monkeypatch) -> None:
	rag = _FakeRag()
	monkeypatch.setattr(laws, "_pipeline", lambda: rag)
	db = make_session()
	seed(db)
	message = ask(db, "결재 대기 목록 보여줘").message
	assert "참고 법령" in message and "예비군법 시행규칙 제18조" in message and "제1항" in message
	assert "전문" not in message.split("참고 법령")[1]
	assert len(rag.calls) == 2  # 보류·연기 각각 한 번
	ask(db, "결재 대기 목록 보여줘")
	assert len(rag.calls) == 2  # 두 번째부터는 저장된 결과를 쓴다.


def test_pending_list_works_without_law_search() -> None:
	db = make_session()
	seed(db)
	message = ask(db, "결재 대기 목록 보여줘").message
	assert "2건" in message and "참고 법령" not in message


def test_law_search_failure_does_not_break_the_answer(monkeypatch) -> None:
	class Broken:
		def search(self, question: str, top_k: int):
			raise RuntimeError("model not ready")

	monkeypatch.setattr(laws, "_pipeline", lambda: Broken())
	db = make_session()
	seed(db)
	message = ask(db, "결재 대기 목록 보여줘").message
	assert "2건" in message and "참고 법령" not in message
