"""고발장: 작성 근거 보기, 저장된 목록, 초안 제안·저장, 내보내기. 가상 데이터만 쓴다."""
from datetime import date

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from user.app import models
from user.app.copilot import prosecution, rules
from user.app.copilot.exports import ExportArgs, export_list
from user.app.copilot.tools import TOOLS
from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.user import User
from user.app.services import prosecution_documents


@pytest.fixture
def db():
	engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
	models.Person.metadata.create_all(engine)
	with Session(engine) as session:
		yield session
	engine.dispose()


def target(db):
	person = Person(military_number='test-001', name='가상대상자', branch='육군', rank='병장', service_year=3,
		mobilization_status='동원미지정')
	db.add(person)
	db.flush()
	db.add_all([Education(person_id=person.military_number, education_year=3, training_year=2026,
		scheduled_date=date(2026, month, 1), training_type='동원훈련Ⅱ형', training_round=month,
		attendance_status='무단불참', confirmed_by='test-reviewer') for month in (1, 2, 3)])
	db.commit()
	return person


ACTOR = User(username='tester', password_hash='x', role='scheduler')


def test_routing():
	assert rules.route("가상대상자 고발장 작성 근거 보여줘")[0] == "show_prosecution_basis"
	assert rules.route("고발장 작성 근거 보여줘")[0] == "show_prosecution_basis"
	assert rules.route("가상대상자 고발장 초안 만들어줘")[0] == "propose_prosecution_draft"
	name = rules.route("가상대상자 고발장 초안 만들어줘")[1]
	assert name.name == "가상대상자"
	assert rules.route("test-001 고발장 작성해줘")[1].military_number == "test-001"
	assert rules.route("저장된 고발장 목록 보여줘")[0] == "list_prosecution_documents"
	tool, args = rules.route("고발장 현황 엑셀로 줘")
	assert tool == "export_list" and args.subject == "prosecution_documents"
	assert rules.route("고발 검토 대상 보여줘")[0] != "list_prosecution_documents"
	assert {"show_prosecution_basis", "list_prosecution_documents", "propose_prosecution_draft"} <= set(TOOLS)


def test_basis_lists_the_absent_trainings(db):
	target(db)
	listed = prosecution.show_prosecution_basis(db, prosecution.ProsecutionPersonArgs())
	assert "1명" in listed.message and "가상대상자" in listed.message
	result = prosecution.show_prosecution_basis(db, prosecution.ProsecutionPersonArgs(name="가상대상자"))
	assert "2026-01-01" in result.message and "동원훈련Ⅱ형 3차" in result.message
	assert any("초안" in item.label for item in result.suggestions)


def test_non_target_has_no_draft(db):
	db.add(Person(military_number='test-002', name='일반인', branch='육군', rank='병장', service_year=1))
	db.commit()
	result = prosecution.propose_prosecution_draft(db, prosecution.ProsecutionPersonArgs(name="일반인"))
	assert result.proposal is None and "대상이 아니" in result.message


def test_draft_proposal_then_save_matches_screen_rules(db):
	target(db)
	result = prosecution.propose_prosecution_draft(db, prosecution.ProsecutionPersonArgs(name="가상대상자"))
	assert result.proposal is not None and result.proposal.kind == "draft_prosecution"
	assert prosecution_documents.list_documents(db) == []  # 제안만으로는 저장하지 않는다
	message = prosecution.apply_prosecution_draft(db, "test-001", ACTOR)
	assert "저장" in message
	saved = prosecution_documents.list_documents(db)
	assert len(saved) == 1 and saved[0]["name"] == "가상대상자"
	detail = prosecution_documents.get_document(db, __import__("uuid").UUID(saved[0]["id"]))
	fields = detail["fields"]
	assert fields["offense"] == "예비군 훈련 불참" and fields["law"].startswith("예비군법 제15조")
	assert fields["military_number"] == "test-001" and fields["period"] == "2026-01-01, 2026-02-01, 2026-03-01"
	assert fields["number"] == "" and fields["police"] == ""  # 문서번호·경찰서는 비워 둔다
	assert len(detail["training_record_ids"]) == 3


def test_list_and_export(db):
	target(db)
	assert "저장된 고발장이 없어요" in prosecution.list_prosecution_documents(db, prosecution.ProsecutionDocumentsArgs()).message
	prosecution.apply_prosecution_draft(db, "test-001", ACTOR)
	listed = prosecution.list_prosecution_documents(db, prosecution.ProsecutionDocumentsArgs())
	assert "1건" in listed.message and "가상대상자" in listed.message
	exported = export_list(db, ExportArgs(subject="prosecution_documents"))
	assert exported.download is not None and exported.download.rows == 1


def test_apply_refuses_when_no_longer_a_target(db):
	db.add(Person(military_number='test-003', name='일반인', branch='육군', rank='병장', service_year=1))
	db.commit()
	with pytest.raises(ValueError):
		prosecution.apply_prosecution_draft(db, "test-003", ACTOR)
