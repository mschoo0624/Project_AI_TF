"""Keyword router: answers frequent requests without the LLM (target < 1 s).

List requests (search, bulk assignment, release) are parsed into one PersonFilter.
Every pattern marks the part of the sentence it used; if a meaningful word is left
over, the rule does not answer (returns Unparsed) instead of silently dropping a
condition. Example: "해군 빼고 병사 보여줘" leaves "빼고" → Unparsed(["빼고"]).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import BaseModel

from user.app.copilot.approvals import PendingPostponementsArgs
from user.app.copilot.briefing import TodoArgs
from user.app.copilot.changes import ChangedPeopleArgs
from user.app.copilot.decisions import DecideArgs, DecideTransferArgs, PendingTransfersArgs
from user.app.copilot.exports import ExportArgs
from user.app.copilot.filters import PersonFilter
from user.app.copilot.report import StatusReportArgs
from user.app.copilot.insights import DataCheckArgs, PersonSummaryArgs, RecentChangesArgs, StatusArgs
from user.app.copilot.prosecution import ProsecutionDocumentsArgs, ProsecutionPersonArgs
from user.app.copilot.work_log import WorkLogArgs
from user.app.copilot.tools import (
	BulkAssignmentArgs, MoveArgs, ReleaseArgs, SearchMembersArgs, SquadShortageArgs, TransferSquadArgs,
)

MILITARY_NUMBER_RE = re.compile(r"(?<![0-9A-Za-z])[0-9A-Za-z]{2,}(?:-[0-9A-Za-z]+)+(?![0-9A-Za-z])")
RANKS = ("이병", "일병", "상병", "병장", "하사", "중사", "상사", "원사", "소위", "중위", "대위", "소령", "중령", "대령")


@dataclass(frozen=True)
class Unparsed:
	"""규칙이 일부만 이해한 문장. words는 이해하지 못한 말이다. 다른 규칙도 쓰지 않는다."""

	words: list[str]
	question: str | None = None  # 있으면 LLM에 넘기지 않고 바로 되묻는다.


# ------------------------------------------------------------------ 문장 소비 추적

# 조건 바로 뒤에 붙는 접미사·조사: "전입자들", "1소대의", "간부들은"
SUFFIX_RE = re.compile(
	r"(?:자들|자|들|원들|원)?(?:은|는|이|가|을|를|의|에|에서|에게|도|만|과|와|으로|로|이랑|랑|하고|중에서|중에|중)?"
)
# Meaningless words - so wont be counted
FILLER = {
	"인원", "사람", "명단", "목록", "리스트", "대상", "대상자", "좀", "다", "전부", "모두", "전체", "모든", "중", "가운데",
	"올해", "금년", "현재", "지금", "혹시", "한번", "그리고", "및", "자동", "자동으로", "명", "몇", "수", "해줘", "해",
	"줘", "주세요", "줄래", "있어", "있는", "있는지", "이야", "인가", "인가요", "인지", "야", "요", "해주세요", "부탁",
	"부탁해", "시간", "대해", "대해서", "애들", "분들", "분", "것", "거", "만", "까지", "전원",
}
PARTICLE_TAIL_RE = re.compile(r"들?(?:은|는|이|가|을|를|의|에|에서|도|만|과|와|으로|로|이랑|랑|하고|중에서|중에|중)?$")


class Sentence:
	def __init__(self, text: str) -> None:
		self.text = text
		self.used = [False] * len(text)

	def _masked(self) -> str:
		return "".join(" " if used else char for char, used in zip(self.text, self.used))

	def take(self, pattern: re.Pattern[str]) -> re.Match[str] | None:
		"""아직 안 쓴 부분에서 처음 맞는 곳을 찾아 (뒤에 붙은 조사까지) 쓴 것으로 표시한다."""
		masked = self._masked()
		match = pattern.search(masked)
		if match is None or not match.group(0).strip():
			return None
		end = match.end()
		tail = SUFFIX_RE.match(masked, end)
		if tail and tail.end() > end and (tail.end() == len(masked) or not masked[tail.end()].isalnum()):
			end = tail.end()
		for index in range(match.start(), end):
			self.used[index] = True
		return match

	def leftover(self) -> list[str]:
		words = []
		for token in re.split(r"[\s,.?!~·/]+", self._masked()):
			word = PARTICLE_TAIL_RE.sub("", token) if len(token) > 1 else token
			if token and word not in FILLER and token not in FILLER and word:
				words.append(token)
		return words


# ------------------------------------------------------------------- 조건 패턴

REFERENCE_RE = re.compile(r"(?:^|\s)(?:저|그|이|위|방금|해당)\s*(?:인원|사람|분(?!대)|애|명단|목록|전입자|미편성자)|(?:^|\s)(?:이|그|저)들")
NOT_ASSIGNABLE_RE = re.compile(r"편성\s*대상\s*(?:이\s*)?아닌|대상\s*아닌|비활성")
PROSECUTION_RE = re.compile(r"고발\s*(?:검토\s*)?(?:대상|위험)?")
SHORTFALL_RE = re.compile(
	r"(?:교육|훈련)\s*(?:시간\s*)?(?:을|를|이|가)?\s*"
	r"(?:미달|미이수|못\s*채운?|안\s*채운?|부족한?|미충족|미완료|덜\s*받은?|남은)"
)
UNASSIGNED_RE = re.compile(
	# (?<!\d)(?<!\d\s): "1소대 미편성"의 "소대"는 소대 번호이므로 미편성 표현에 넣지 않는다.
	r"(?:(?:편성\s*)?(?<!\d)(?<!\d\s)(?:부대|소대|분대|소속)\s*)?(?:미편성|미배정|미지정|미할당|미소속)"
	r"|(?:(?<!\d)(?<!\d\s)(?:부대|소대|분대)\S*\s*)?(?:(?:편성|배정|배치)\s*)?"
	r"(?<!\d)(?<!\d\s)(?:편성|배정|배치|지정|할당|소속|부대|소대|분대)\S*\s*(?:안\s*된|안\s*됨|되지\s*않은|없는|없음)"
)
ASSIGNED_RE = re.compile(r"편성된|편성돼\s*있는|편성\s*인원|편성자")
PLATOON_RE = re.compile(r"(\d{1,2})\s*소대")
SQUAD_RE = re.compile(r"(\d{1,2})\s*분대")
YEAR_RE = re.compile(r"(\d)\s*년차")
BRANCH_RE = re.compile(r"해병대?|육군|해군|공군")
RANK_RE = re.compile("|".join(RANKS))
CATEGORY_RE = re.compile(r"간부|부사관|장교|병사|용사")
TRANSFER_RE = re.compile(r"전입")


def refers_to_previous(text: str) -> bool:
	"""'저 인원들', '그 사람', '위 명단'처럼 직전 답변의 명단을 가리키는지."""
	return bool(REFERENCE_RE.search(text))


# 소속, 군번, 군, 계급, 연차 등등을 추출
def parse_filter(sentence: Sentence) -> PersonFilter:
	"""문장에서 인원 조건을 뽑는다. 겹치는 표현은 더 긴 것부터 소비한다."""
	sentence.take(REFERENCE_RE)
	number = sentence.take(MILITARY_NUMBER_RE)
	not_assignable = sentence.take(NOT_ASSIGNABLE_RE) is not None
	training = "prosecution" if sentence.take(PROSECUTION_RE) else "shortfall" if sentence.take(SHORTFALL_RE) else None
	assigned = False if sentence.take(UNASSIGNED_RE) else True if sentence.take(ASSIGNED_RE) else None
	platoon = sentence.take(PLATOON_RE) # 소대
	squad = sentence.take(SQUAD_RE) # ... 계속 추출:>
	year = sentence.take(YEAR_RE)
	branch = sentence.take(BRANCH_RE)
	rank = sentence.take(RANK_RE)
	category = sentence.take(CATEGORY_RE)
	transfer = sentence.take(TRANSFER_RE) is not None
	# 군번이 없으면 문장 첫 단어가 사람 이름일 수 있다: "정태윤 편성 해제해줘", "정태윤은 편성에서 빼줘".
	# 다른 조건을 다 뽑은 뒤에 보고, 첫 단어가 이미 조건으로 쓰였으면("미지정 병사") 이름이 아니다.
	person = None
	masked = sentence._masked()
	if not number and masked[:1].strip():
		person = person_name(masked)
		if person and sentence.take(re.compile("^" + re.escape(person))):
			person = NAME_PARTICLE_RE.sub("", person) if len(person) >= 4 else person
		else:
			person = None
	category_name = category.group(0) if category else None
	return PersonFilter(
		platoon=f"{int(platoon.group(1))}소대" if platoon else None,
		squad=f"{int(squad.group(1))}분대" if squad else None,
		branch=("해병대" if branch.group(0).startswith("해병") else branch.group(0)) if branch else None,
		rank=rank.group(0) if rank else None,
		category=None if rank else ("병사" if category_name == "용사" else category_name),
		service_year=int(year.group(1)) if year and int(year.group(1)) <= 8 else None,
		assigned=assigned,
		not_assignable=not_assignable,
		transfer_only=transfer,
		training=training,
		name=number.group(0) if number else person,
	)


# --------------------------------------------------------------------- 요청 종류

RELEASE_RE = re.compile(r"해제|빼\s*줘|빼\s*주|빼라|비워|비우|제외\s*해|제외\s*시")
RELEASE_ACTION_RE = re.compile(r"(?:편성\s*(?:에서\s*)?)?(?:해제|빼\s*(?:줘|주|라)|비워|비우|제외\s*(?:해|시))\S*")
# 이름 뒤에 붙은 조사 한 글자 ("정태윤은" → "정태윤"). 2글자 이름+조사와 헷갈리지 않게 4글자 이상에서만 뗀다.
NAME_PARTICLE_RE = re.compile(r"[은는이가을를의]$")
ASSIGN_ACTION_RE = re.compile(r"(?:편성|배치|배정)\s*(?:해|하|시|할)\S*|넣어\S*|채워\S*")  # "편성 해주세요"처럼 띄어 써도 된다
# 재편성(이동): "정태윤 재편성해줘", "다른 소대로 옮겨줘", "1소대에 있으면 안 돼"
MOVE_RE = re.compile(r"재편성|재배치|재배정|옮겨|옮기|이동|다른\s*(?:분대|소대|데|곳)")
AVOID_PLATOON_RE = re.compile(r"(\d{1,2})\s*소대\S*\s*(?:있으면\s*안|있으면\s*않|말고|빼고|제외|아닌)")
OTHER_PLATOON_RE = re.compile(r"다른\s*소대")
ASK_SQUAD_WORDS = ("어디", "추천")
SEARCH_ACTION_RE = re.compile(r"보여\S*|찾아\S*|목록|명단|누구\S*|몇\s*명\S*|검색\S*|조회\S*|리스트|뽑아\S*|알려\S*")
MANY_RE = re.compile(r"미편성|미배정|[가-힣]들(?:\s|$|을|를|은|는|도|좀)|전부|모두|전체|나머지|남은|(?:^|\s)다\s")
# 첫 단어가 이 말을 포함하면 사람 이름이 아니다.
NOT_NAME_PARTS = (
	"전입", "편성", "소대", "분대", "인원", "육군", "해군", "공군", "해병", "간부", "병사", "장교", "부사관",
	"용사", "방금", "이번", "새로", "어디", "모두", "모든", "전부", "전체", "남은", "나머지", "신규", "사람", "애들",
	"교육", "고발", "보류", "연기", "이상", "최근", "오늘", "올해",
	# 시간을 뜻하는 말: 이름으로 읽으면 '작년' 검색처럼 엉뚱한 조건이 된다(이해 못 한 말로 남겨야 한다).
	"작년", "내년", "어제", "내일", "지난", "다음", "금년", "올",
)
DATA_CHECK_RE = re.compile(
	r"이상\s*(?:데이터|자료)|데이터\s*(?:점검|검사|확인|오류)|잘못된\s*(?:데이터|편성)|오류\s*데이터|이상한\s*(?:데이터|편성)|점검해"
)
CHANGES_RE = re.compile(
	r"변경\s*(?:기록|이력|내역)|수정\s*(?:기록|이력)|작업\s*(?:기록|이력)|최근\s*(?:변경|작업)|누가\s*(?:바꿨|편성|수정|해제)"
	r"|편성\s*(?:기록|이력)|감사\s*로그"
)
ADD_SQUAD_RE = re.compile(r"추가|만들|늘려|증편|신설")
PERSON_INFO_RE = re.compile(r"정보|프로필|상세|이력|요약")
STATUS_RE = re.compile(r"현황|브리핑|요약|상황")
REPORT_RE = re.compile(r"보고(?:용|서|\s*자료|\s*문|\s*양식)?")
REPORT_TOPIC_RE = re.compile(r"현황|정리|작성|초안|만들|써\s*줘|써\s*주")
APPROVAL_TOPIC_RE = re.compile(r"결재|신청|서류")
APPROVAL_LIST_RE = re.compile(r"목록|보여|명단|리스트|누구|어떤|뭐|찾아|알려|있는|서류")
DOCUMENT_GAP_RE = re.compile(r"서류.{0,6}(?:빠진|빠져|없|미비|부족|누락|안\s*냈|미제출)|(?:빠진|미비|부족|누락|미제출).{0,6}서류")
# "오늘 확인할 일", "할 일 알려줘", "뭐부터 해야 해?": 지금 처리해야 할 일을 묻는다(현황 숫자가 아니라 할 일 목록).
TODO_RE = re.compile(r"(?:확인|처리|해야\s*할|급한|밀린|할)\s*일(?![정자반])|(?:뭐|뭘|무엇을?)\s*(?:부터\s*)?(?:먼저\s*)?(?:해야|할까|하면)|우선\s*순위")
# "도움말", "뭘 할 수 있어?": 챗봇 사용법
HELP_RE = re.compile(r"도움말|사용법|도와\s*줘|(?:뭐|뭘|무엇을?|어떤\s*(?:것|거|일)을?)\s*(?:할\s*수|도와)|할\s*수\s*있는\s*(?:게|것|기능|일)|기능\s*(?:목록|알려)")
EXPORT_RE = re.compile(r"[엑액]셀|excel|csv|내려\s*받|다운\s*로드|파일로|내보내", re.IGNORECASE)
# 내보내기 요청 말투: "엑셀로 줘", "엑셀 파일로 만들어줘", "내보내줘" ('액셀'처럼 자주 틀리는 철자도)
EXPORT_ACTION_RE = re.compile(
	r"(?:[엑액]셀|excel|csv)\s*(?:파일)?\S*|내려\s*받\S*|다운\s*로드\S*|파일로\S*|내보내\S*|만들어\S*|뽑아\S*|저장\S*|출력\S*", re.IGNORECASE)
EVERYONE_RE = re.compile(r"전체|전부|모두|모든")
# "오늘 수정한 인원", "이번 주에 변경된 사람": 사람이 고친 인원(편성 변경·훈련 기록 수정). 기간 말이 없으면 오늘.
CHANGED_RE = re.compile(r"(?:수정|변경|바뀐|바꾼|편집|고친|고쳐|업데이트)\s*(?:한|된|됐|했|해서)")
CHANGED_PEOPLE_RE = re.compile(r"인원|사람|명단|누구|애들|분들|대상자")
PERIODS = (
	(re.compile(r"어제"), "어제"), (re.compile(r"이번\s*주"), "이번 주"), (re.compile(r"이번\s*달"), "이번 달"),
	(re.compile(r"(?:최근|지난)\s*(?:7일|일주일)"), "최근 7일"),
)


PERIOD_WORD_RE = re.compile(r"오늘|금일|어제|이번\s*주|이번\s*달|(?:최근|지난)\s*(?:7일|일주일)")
# 종류를 가린 말: "오늘 자동편성한 인원"(편성), "결재한 인원"(보류·연기 승인, '결제'는 흔한 오타)
CHANGE_KINDS = (
	(re.compile(r"결[재제]\s*(?:한|된|했|처리)"), "결재"),
	(re.compile(r"(?:자동\s*)?(?:재?편성|배치|배정|해제)\s*(?:한|했|해서)"), "편성"),
)
# '편성된 인원'은 지금 편성 상태인 사람을 묻는 기존 조회와 같은 말이라, 기간 말이 있을 때만 "편성한 인원"으로 읽는다.
PASSIVE_ASSIGN_RE = re.compile(r"(?:자동\s*)?(?:재?편성|배치|배정|해제)\s*된")


def parse_period(text: str) -> str:
	return next((name for pattern, name in PERIODS if pattern.search(text)), "오늘")


def parse_changed(text: str) -> tuple[str, str | None] | None:
	"""'오늘 수정한 인원' → ("오늘", None), '오늘 자동편성한 인원' → ("오늘", "편성"). 해당 말이 아니면 None.

	'자동편성한 인원'처럼 행동을 뜻하는 말은 기간이 없으면 오늘로 본다. '편성된 인원'은 기존 조회와 같은 말이라 기간 말이 있을 때만 읽는다.
	"""
	if not CHANGED_PEOPLE_RE.search(text):
		return None
	kind = next((name for pattern, name in CHANGE_KINDS if pattern.search(text)), None)
	if kind is None and PERIOD_WORD_RE.search(text) and PASSIVE_ASSIGN_RE.search(text):
		kind = "편성"
	if CHANGED_RE.search(text) or kind is not None:
		return parse_period(text), kind
	return None
STATUS_FOCUS = (("보류", "보류"), ("연기", "연기"), ("고발", "고발"), ("결재", "결재"), ("미편성", "미편성"), ("교육", "교육"))


def person_name(text: str) -> str | None:
	"""문장 첫 단어가 사람 이름(한글 2~5자, 테스트 데이터는 숫자 꼬리)으로 보이면 돌려준다."""
	first = text.split()[0] if text.split() else ""
	if not re.fullmatch(r"[가-힣]{2,5}\d{0,4}", first) or first in RANKS:
		return None
	if any(part in first for part in NOT_NAME_PARTS):
		return None
	return first

# 고발장: "정태윤 고발장 초안 만들어줘", "고발장 작성 근거 보여줘", "저장된 고발장 목록", "고발장 현황 엑셀로"
# ("고발 검토 대상"은 사람 목록 조회라 따로 둔다. 여기는 '고발장·고발서'라는 문서를 말할 때만)
PROSECUTION_DOC_RE = re.compile(r"고발\s*(?:장|서)")
PROSECUTION_LIST_RE = re.compile(r"목록|리스트|저장된|현황|몇\s*건|전체")
PROSECUTION_BASIS_RE = re.compile(r"근거|사유|이유|내용|왜")
PROSECUTION_DRAFT_RE = re.compile(r"작성|만들|초안|써\s*(?:줘|주)|쓰|준비")


def _route_prosecution_document(text: str, number: re.Match[str] | None) -> tuple[str, BaseModel] | None:
	if EXPORT_RE.search(text):
		return "export_list", ExportArgs(subject="prosecution_documents")
	if PROSECUTION_LIST_RE.search(text) and not number:
		return "list_prosecution_documents", ProsecutionDocumentsArgs()
	first = text.split()[0] if text.split() else ""
	name = None if number or "고발" in first else person_name(text)
	person = ProsecutionPersonArgs(name=name, military_number=number.group(0) if number else None)
	if PROSECUTION_BASIS_RE.search(text):
		return "show_prosecution_basis", person
	if PROSECUTION_DRAFT_RE.search(text):
		return "propose_prosecution_draft", person
	if person.name or person.military_number:
		return "show_prosecution_basis", person
	return "list_prosecution_documents", ProsecutionDocumentsArgs()


# 메세지 정리 및 군번 확인
def route(message: str) -> tuple[str, BaseModel] | Unparsed | None:
	"""(도구 이름, 인자) / Unparsed(이해 못 한 말) / None(규칙 대상 아님 → LLM)."""
	text = message.strip()
	number = MILITARY_NUMBER_RE.search(text)
	# 특정 요청을 우선 확인
	if DATA_CHECK_RE.search(text):
		return "check_data_issues", DataCheckArgs()
	if PROSECUTION_DOC_RE.search(text):
		return _route_prosecution_document(text, number)
	if WORK_LOG_RE.search(text) and not EXPORT_RE.search(text):
		return "summarize_work", WorkLogArgs(period=parse_period(text))
	if CHANGES_RE.search(text):
		return "show_recent_changes", RecentChangesArgs()
	if EXPORT_RE.search(text):
		return _route_export(text)
	changed = parse_changed(text)
	if changed is not None:
		return "list_changed_people", ChangedPeopleArgs(period=changed[0], kind=changed[1])
	decision = _route_decision(text, number)
	if decision is not None:
		return decision
	if MOVE_RE.search(text) or AVOID_PLATOON_RE.search(text):
		# 한 사람을 다른 분대로 옮긴다. 이름이 없으면 라우터가 직전 답변의 한 사람으로 채운다.
		avoid = AVOID_PLATOON_RE.search(text)
		return "propose_move", MoveArgs(
			military_number=number.group(0) if number else None,
			name=None if number or refers_to_previous(text) else person_name(text),
			avoid_platoon=f"{int(avoid.group(1))}소대" if avoid else None,
			other_platoon=bool(OTHER_PLATOON_RE.search(text)),
		)
	releases = RELEASE_RE.search(text) and ("편성" in text or "분대" in text or refers_to_previous(text))
	if not releases and "분대" in text and ADD_SQUAD_RE.search(text):
		return "explain_squad_shortage", SquadShortageArgs()  # Copilot은 분대를 만들지 않는다.
	if PERSON_INFO_RE.search(text):
		if number:
			return "person_summary", PersonSummaryArgs(military_number=number.group(0))
		name = person_name(text)
		if name:
			return "person_summary", PersonSummaryArgs(name=name)
		if refers_to_previous(text):
			return "person_summary", PersonSummaryArgs()  # "이 사람 정보": 직전 답변의 한 사람(라우터가 채운다)
	if TRANSFER_PENDING_RE.search(text) and not EXPORT_RE.search(text):
		return "list_pending_transfers", PendingTransfersArgs()
	if TODO_RE.search(text) and not REPORT_RE.search(text):
		return "show_todo", TodoArgs()
	if REPORT_RE.search(text) and REPORT_TOPIC_RE.search(text):
		# "오늘 현황 보고용으로 정리해줘": 대화용 요약이 아니라 보고 문안을 원한다.
		return "draft_status_report", StatusReportArgs()
	if APPROVAL_TOPIC_RE.search(text) and APPROVAL_LIST_RE.search(text):
		# "결재 대기 목록", "서류가 빠진 연기 신청은?": 개수가 아니라 목록·서류 상태를 묻는다.
		return "list_pending_postponements", PendingPostponementsArgs(
			kind="연기" if "연기" in text else "보류" if "보류" in text else None,
			incomplete_documents=bool(DOCUMENT_GAP_RE.search(text)),
		)
	focus = next((value for word, value in STATUS_FOCUS if word in text), None)
	if STATUS_RE.search(text) or focus in ("보류", "연기", "고발", "결재") and re.search(r"몇|얼마", text):
		return "summarize_status", StatusArgs(focus=focus)
	return _route_list(text, number, bool(releases))


# "오늘 처리한 업무 정리해줘", "이번 주 한 일 알려줘", "업무 일지": 사람이 처리한 업무를 종류별로 센다.
WORK_LOG_RE = re.compile(r"(?:처리한|처리\s*된|(?<![가-힣])한|완료한|끝낸|수행한)\s*(?:업무|일)(?!정)|업무\s*(?:내역|일지|기록|정리)")


# "전입 확인 대기 인원 보여줘", "전입 신청 목록": 아직 등록 전인 전입 신청. ("전입자 보여줘"는 이미 등록된 전입자 조회라 따로 둔다)
TRANSFER_PENDING_RE = re.compile(r"전입.{0,8}(?:확인|신청|대기|접수)")


# 결재 처리: "정태윤 연기 승인해줘", "서류 충족한 신청 모두 승인해줘", "홍길동 전입 확정해줘", "정태윤 승인 취소해줘"
DECIDE_RE = re.compile(r"(승인|반려|거절|기각|확정|철회)\s*(?:취소)?\s*(?:해|하|시|처리|좀|부탁)")
REVOKE_RE = re.compile(r"(?:승인|확정)\s*취소|승인\s*철회|철회")
NOT_APPLICANT = {"서류", "결재", "대기", "신청", "승인", "반려", "확정", "전입", "연기", "보류", "충족", "전부", "모두", "전체", "모든", "일괄"}


def _applicant(text: str) -> str | None:
	"""결재 문장 맨 앞의 신청자 이름. '서류 충족한 신청'처럼 사람이 아닌 말이면 None."""
	name = person_name(text)
	if name is None:
		return None
	name = NAME_PARTICLE_RE.sub("", name) if len(name) >= 4 else name
	return None if any(name.startswith(word) for word in NOT_APPLICANT) else name


def _route_decision(text: str, number: re.Match[str] | None) -> tuple[str, BaseModel] | None:
	match = DECIDE_RE.search(text)
	if match is None:
		return None
	transfer = "전입" in text
	verb = match.group(1)
	if verb == "확정" and not transfer:
		return None  # '편성 확정' 같은 다른 말
	name, military_number = _applicant(text), number.group(0) if number else None
	if transfer:
		return "propose_transfer_decision", DecideTransferArgs(
			action="reject" if verb in ("반려", "거절", "기각") else "approve", name=name, military_number=military_number)
	action = "revoke" if REVOKE_RE.search(text) else "reject" if verb in ("반려", "거절", "기각") else "approve"
	return "propose_postponement_decision", DecideArgs(
		action=action, kind="연기" if "연기" in text else "보류" if "보류" in text else None, name=name, military_number=military_number)


STATUS_EXPORT_RE = re.compile(r"현황|보고(?:용|서|\s*자료|\s*문|\s*양식)?|브리핑")
STATUS_NOISE_RE = re.compile(r"예비군|오늘|금일|현재|전체|전반|표|자료|정리")


def _route_export(text: str) -> tuple[str, BaseModel] | Unparsed:
	"""'서류 미비자 엑셀로 줘', '교육 미달자 파일로 내보내줘', '이 명단 엑셀로': 파일로 만들어 달라는 요청."""
	if WORK_LOG_RE.search(text):
		return "export_list", ExportArgs(subject="work_log", period=parse_period(text))
	changed = parse_changed(text)
	if changed is not None:
		return "export_list", ExportArgs(subject="changed_people", period=changed[0], change_kind=changed[1])
	if APPROVAL_TOPIC_RE.search(text) and "전입" not in text:
		return "export_list", ExportArgs(
			subject="pending_postponements",
			kind="연기" if "연기" in text else "보류" if "보류" in text else None,
			incomplete_documents=bool(DOCUMENT_GAP_RE.search(text)),
		)
	if STATUS_EXPORT_RE.search(text):
		# "예비군 현황 보고 엑셀로 줘": 인원 명단이 아니라 현황 숫자 표. '예비군'은 이 앱 전체를 뜻하는 말이다.
		sentence = Sentence(text)
		for pattern in (EXPORT_ACTION_RE, STATUS_EXPORT_RE, STATUS_NOISE_RE):
			while sentence.take(pattern):
				pass
		if not sentence.leftover():
			return "export_list", ExportArgs(subject="status")
	sentence = Sentence(text)
	sentence.take(EXPORT_ACTION_RE)
	sentence.take(REFERENCE_RE)  # '이 명단'의 '명단'을 검색 말투로 먼저 쓰면 '이'가 남는다.
	sentence.take(SEARCH_ACTION_RE)
	condition = parse_filter(sentence)
	leftover = sentence.leftover()
	if leftover:
		return Unparsed(leftover)
	fields = condition.model_dump(exclude_defaults=True)
	if fields.get("name") in FILLER:
		fields.pop("name")  # "명단 엑셀로 줘"의 '명단'을 사람 이름으로 읽지 않는다.
	return "export_list", ExportArgs(**fields, everyone=bool(EVERYONE_RE.search(text)))


def _route_list(text: str, number: re.Match[str] | None, releases: bool) -> tuple[str, BaseModel] | Unparsed | None:
	sentence = Sentence(text)
	implicit = False
	if releases:
		# "편성 해제해"는 "편성해"를 포함하므로 편성보다 먼저 본다.
		sentence.take(RELEASE_ACTION_RE)
		tool = "propose_release"
	elif ASSIGN_ACTION_RE.search(text) or any(word in text for word in ASK_SQUAD_WORDS):
		name = None if number or refers_to_previous(text) else person_name(text)
		if number or name or not MANY_RE.search(text):
			# 한 사람: "황성민 어디에 편성해?", "26-0001 편성해줘", "어디에 편성해?"(최근 전입자)
			return "recommend_squad_for_transfer", TransferSquadArgs(
				military_number=number.group(0) if number else None, name=name,
			)
		# 여러 명: "미편성 인원들 편성해줘", "해군 병사 전입자 다 배치해줘"
		sentence.take(ASSIGN_ACTION_RE)
		tool = "propose_bulk_assignment"
	elif sentence.take(SEARCH_ACTION_RE) or SHORTFALL_RE.search(text) or PROSECUTION_RE.search(text):
		tool = "search_members"
	else:
		# "1소대 인원", "해군 병사"처럼 조건만 말했다. 조건이 분명히 읽히고 모르는 말이 없을 때만 조회로 본다.
		tool, implicit = "search_members", True

	condition = parse_filter(sentence)
	leftover = sentence.leftover()
	if implicit:
		fields = condition.model_dump(exclude_defaults=True)
		# 사람 이름 하나뿐이거나("안녕", "도움말") 모르는 말이 섞이면 추측하지 않고 다음 단계(AI)로 넘긴다.
		if leftover or not set(fields) - {"name"}:
			return None
	if leftover:
		# 숫자 없는 "소대"/"분대"는 LLM도 아무 소대나 고를 수 있으니 바로 되묻는다.
		unit = next((unit for unit in ("소대", "분대") if any(PARTICLE_TAIL_RE.sub("", word) == unit for word in leftover)), None)
		if unit:
			return Unparsed(leftover, f"몇 {unit}인지 숫자로 함께 말씀해 주세요. 예: \"1소대{' 3분대' if unit == '분대' else ''} 인원 보여줘\"")
		return Unparsed(leftover)
	fields = condition.model_dump(exclude_defaults=True)
	if tool == "propose_release":
		fields.pop("assigned", None)  # 해제 대상은 항상 편성된 인원
		return tool, ReleaseArgs(**fields)
	if tool == "propose_bulk_assignment":
		fields.pop("assigned", None)  # 편성 대상은 항상 미편성 인원
		return tool, BulkAssignmentArgs(**fields)
	if condition.is_empty():
		return None
	return tool, SearchMembersArgs(**fields)
