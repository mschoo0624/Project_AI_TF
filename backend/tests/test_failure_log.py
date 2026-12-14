"""실패 로그: 봇이 못 한 답을 jsonl에 모으되, 이름·군번·주민번호·전화번호는 가린다."""

import asyncio
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app.copilot import llm
from user.app.copilot.router import FeedbackRequest, chat, feedback
from user.app.copilot.schemas import ChatRequest
from user.app.models.person import Person
from user.app.services import failure_log


@pytest.fixture(autouse=True)
def known_people(monkeypatch):
	monkeypatch.setattr(failure_log, "_known_values", lambda: [("홍길동", "[이름]"), ("26-1", "[군번]")])


def lines() -> list[dict]:
	path: Path = failure_log.LOG_PATH
	return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def make_session() -> Session:
	engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
	from user.app import models  # noqa: F401

	models.Person.metadata.create_all(engine)
	db = Session(engine)
	db.add(Person(military_number="26-1", name="홍길동", branch="육군", rank="병장", service_year=5, position="소총수",
		mobilization_status="동원미지정", status="active"))
	db.commit()
	return db


def test_mask_hides_names_numbers_and_patterns() -> None:
	text = failure_log.mask("홍길동(26-1) 주민번호 900101-1234567, 010-1234-5678 로 연락")
	assert "홍길동" not in text and "26-1" not in text and "1234567" not in text and "5678" not in text
	assert "[이름]" in text and "[군번]" in text and "[주민번호]" in text and "[전화번호]" in text


def test_record_appends_one_json_line_per_failure() -> None:
	failure_log.record("law", "no_hits", "홍길동 예비군 질문", articles=[], top_score=None)
	failure_log.record("work", "error", "두번째")
	rows = lines()
	assert [row["kind"] for row in rows] == ["no_hits", "error"]
	assert rows[0]["question"] == "[이름] 예비군 질문" and rows[0]["bot"] == "law" and "ts" in rows[0]
	assert "articles" not in rows[0]  # 빈 값은 적지 않는다.


def test_record_never_raises(monkeypatch, tmp_path) -> None:
	monkeypatch.setattr(failure_log, "LOG_PATH", tmp_path)  # 폴더라서 열 수 없다.
	failure_log.record("work", "error", "q")


def test_work_bot_logs_a_question_it_cannot_understand(monkeypatch) -> None:
	monkeypatch.setattr(llm, "choose_tool", lambda message: None)
	chat(ChatRequest(message="홍길동 블라블라 처리해줘"), make_session())
	[row] = lines()
	assert row["bot"] == "work" and row["kind"] == "not_understood" and row["question"] == "[이름] 블라블라 처리해줘"


def test_work_bot_does_not_log_a_good_answer() -> None:
	chat(ChatRequest(message="오늘 확인할 일 말해줘"), make_session())
	assert lines() == []


def test_work_bot_logs_when_the_ai_is_unavailable(monkeypatch) -> None:
	def down(message):
		raise llm.LLMUnavailable("꺼져 있음")

	monkeypatch.setattr(llm, "choose_tool", down)
	chat(ChatRequest(message="알 수 없는 요청 abc"), make_session())
	assert [row["kind"] for row in lines()] == ["not_understood"]


def test_thumbs_down_is_logged_with_the_answer_excerpt() -> None:
	response = feedback(FeedbackRequest(bot="law", question="홍길동 처벌은?", answer="모르겠습니다"))
	assert response.status_code == 204
	[row] = lines()
	assert row["kind"] == "thumbs_down" and row["bot"] == "law" and row["question"] == "[이름] 처벌은?" and row["reply"] == "모르겠습니다"


class _FakeRag:
	def __init__(self, events):
		self.events = events

	def ask_stream(self, question, top_k=None):
		yield from self.events


def _stream(monkeypatch, events) -> None:
	from RAG.legalrag import server

	monkeypatch.setattr(server, "_pipeline", lambda: _FakeRag(events))
	monkeypatch.setattr(server, "failure_hook", lambda kind, question, **fields: failure_log.record("law", kind, question, **fields))
	response = server.ask_stream(server.Query(question="홍길동 질문"))

	async def drain() -> None:
		async for _ in response.body_iterator:
			pass

	asyncio.run(drain())


def test_law_bot_logs_when_nothing_was_found(monkeypatch) -> None:
	_stream(monkeypatch, [{"type": "hits", "hits": []}, {"type": "token", "text": "근거가 없습니다"}])
	[row] = lines()
	assert row["bot"] == "law" and row["kind"] == "no_hits" and row["question"] == "[이름] 질문"


def test_law_bot_logs_a_failed_answer_with_the_articles_it_found(monkeypatch) -> None:
	_stream(monkeypatch, [{"type": "hits", "hits": [{"id": "a1", "score": 0.4}]}, {"type": "error", "text": "LLM 실패"}])
	[row] = lines()
	assert row["kind"] == "error" and row["articles"] == ["a1"] and row["top_score"] == 0.4


def test_law_bot_logs_nothing_for_a_normal_answer(monkeypatch) -> None:
	_stream(monkeypatch, [{"type": "hits", "hits": [{"id": "a1", "score": 0.9}]}, {"type": "token", "text": "답"}])
	assert lines() == []
