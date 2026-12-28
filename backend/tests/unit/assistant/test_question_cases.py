"""사용자 질문 테스트케이스: LLM·DB 없이 규칙만으로 정해지는 판단.

기대값은 '사용자가 원하는 결과'다.
"""

import pytest

from app.assistant import routing
from app.assistant.privacy import mask_text
from app.assistant.tools.find_head import asks_for_list
from app.assistant.tools.reflection import asks_reflection
from app.assistant.tools.sql import asks_sql
from app.assistant.tools.team_lead import asks_team_lead

TEAMS = ["기획팀", "프론트팀", "백엔드팀", "QA팀"]


# ── 의도 분류: 분류 LLM을 못 쓸 때의 키워드 규칙 ──
@pytest.mark.parametrize("question, intent", [
    ("안녕", "greeting"),
    ("안녕?", "greeting"),
    ("고마워 배송비는?", "doc_qa"),
    ("최신 화면설계서 보여줘", "find_head"),
    ("화면설계서 어디 있어?", "find_head"),
    ("점심 메뉴 추천해줘", "out_of_scope"),
    ("고마워!", "greeting"),
    ("수고하셨습니다~", "greeting"),
    ("고마워 근데 배송비 기준은?", "doc_qa"),
    ("오늘 날씨 어때?", "out_of_scope"),
    ("점심 뭐 먹지", "out_of_scope"),
    ("화면설계서 최신본 줘", "find_head"),
    ("지난주에 뭐 바뀐 거 있어?", "change_history"),
    ("최근 승인된 거 알려줘", "change_history"),
    ("내가 확인 안 한 알림 있어?", "my_todo"),
    ("오늘 할 일 알려줘", "my_todo"),
    ("이 요구사항 우리 팀 영향 있어?", "impact"),
    ("비밀번호는 몇 자 이상이야?", "doc_qa"),
    ("SFR-012 내용 알려줘", "doc_qa"),
    ("화면설계서에서 로그인 버튼 문구가 뭐야?", "doc_qa"),
    ("최신 환불 정책은 며칠 이내야?", "doc_qa"),
    ("점심시간 주문 마감 규칙이 뭐야?", "doc_qa"),
])
def test_rule_intent(question, intent):
    assert routing.rule_intent(question) == intent


# ── 내 할 일 종류 ──
@pytest.mark.parametrize("question, kind", [
    ("내가 올린 문서 어떻게 됐어?", "submissions"),
    ("내 제출본 상태 알려줘", "submissions"),
    ("반려된 내 요청 있어?", "submissions"),
    ("내가 승인해야 할 거 있어?", "approvals"),
    ("결재 대기 건 보여줘", "approvals"),
    ("미확인 알림 알려줘", "notifications"),
    ("응답해야 할 변경 있어?", "notifications"),
    ("작업 필요로 응답한 거 보여줘", "responded"),
    ("작업 불필요 누른 변경 뭐야?", "responded"),
    ("내 할 일 다 알려줘", None),
])
def test_rule_todo_kind(question, kind):
    assert routing.rule_todo_kind(question) == kind


# ── 기간·팀 범위·산출물 ID ──
@pytest.mark.parametrize("question, expected", [
    ("오늘 바뀐 거 있어?", {"period": "today"}),
    ("어제 승인된 변경", {"period": "yesterday"}),
    ("지난주 우리 팀 변경 이력", {"period": "last_week", "team": "mine"}),
    ("이번 달 전체 변경 내역", {"period": "this_month", "team": "all"}),
    ("지난달 모든 팀 변경", {"period": "last_month", "team": "all"}),
    ("SFR-012랑 TB_ORDER 바뀐 적 있어?", {"topic_terms": ["SFR-012", "TB_ORDER"]}),
    ("IF-021도 영향 있어?", {"topic_terms": ["IF-021"]}),
    ("배송비 기준 알려줘", {}),
])
def test_stub_tool_args(question, expected):
    assert routing.stub_tool_args(question) == expected


# ── 가정형 영향 질문 ──
@pytest.mark.parametrize("question, expected", [
    ("배송비 기준을 바꾸면 어느 팀이 고쳐야 해?", True),
    ("비밀번호를 12자로 늘리면 누구한테 알려야 해?", True),
    ("주문 취소 시간을 줄이면 우리 팀 작업 있어?", True),
    ("배송비 바꾼 거 어느 팀 영향이야?", False),  # 이미 바뀐 것
    ("로그아웃하면 세션은 어떻게 돼?", False),  # 문서 내용 질문
])
def test_is_hypothetical(question, expected):
    assert routing.is_hypothetical(question) is expected


# ── 소유 팀 질문 ──
@pytest.mark.parametrize("question, expected", [
    ("단가 만료 알림 배치 우리 거야?", True),
    ("IF-015는 어느 팀 담당이야?", True),
    ("이 화면 누구 소관이야?", True),
    ("배송비 바뀐 거 우리 팀 거야?", False),
    ("우리 팀이 고쳐야 할 거야?", False),
])
def test_asks_owner(question, expected):
    assert routing.asks_owner(question) is expected


# ── 변경 내용 + 영향을 함께 묻는 질문 ──
@pytest.mark.parametrize("question, expected", [
    ("바뀐 거 요약하고 우리 팀 영향 있는지 알려줘", True),
    ("요구사항정의서 뭐가 바뀌었고 QA팀이 고칠 거 있어?", True),
    ("지난주 변경 요약해줘", False),
    ("우리 팀 영향 있어?", False),
])
def test_asks_changes_and_impact(question, expected):
    assert routing.asks_changes_and_impact(question) is expected


# ── 되묻기: 앞 대화 없이 '이거'로만 가리킴 ──
@pytest.mark.parametrize("question, args, history, expected", [
    ("이 변경 우리 팀이 봐야 돼?", {}, False, True),
    ("이거 영향 있어?", {}, False, True),
    ("이거 영향 있어?", {}, True, False),
    ("이 변경 영향 있어?", {"topic_terms": ["배송비"]}, False, False),
    ("배송비 변경 영향 있어?", {}, False, False),
])
def test_needs_clarification(question, args, history, expected):
    assert routing.needs_clarification("impact", args, question, history) is expected


# ── SQL 요청 ──
@pytest.mark.parametrize("question, expected", [
    ("주문 건수 구하는 SQL 짜줘", True),
    ("회원별 주문 금액 합계 쿼리 만들어줘", True),
    ("TB_ORDER 조회 select문 작성해 줘", True),
    ("SQL 인젝션 방지 요구사항 알려줘", False),
    ("조회 쿼리 성능 기준이 몇 초야?", False),
])
def test_asks_sql(question, expected):
    assert asks_sql(question) is expected


# ── 팀 리더·PM 질문 ──
@pytest.mark.parametrize("question, expected", [
    ("우리 팀장 누구야?", True),
    ("QA팀 PL 누구야?", True),
    ("프로젝트 매니저 이름 알려줘", True),
    ("PM이 누구야?", True),
    ("구매팀장 승인 절차가 어떻게 돼?", False),  # 문서 속 직책
    ("PL 누구고 배송비는 얼마야?", False),  # 다른 요청이 섞임
])
def test_asks_team_lead(question, expected):
    assert asks_team_lead(question, TEAMS) is expected


# ── 최신본 전체 목록 (LLM을 못 쓸 때) ──
@pytest.mark.parametrize("question, expected", [
    ("최신본 목록 보여줘", True),
    ("어떤 문서 있어?", True),
    ("등록된 문서 다 알려줘", True),
    ("화면설계서 최신본 줘", False),
    ("결제 승인 API 명세 최신본", False),
    ("결제 문서들 중 최신본 줘", False),
])
def test_asks_for_list(question, expected):
    assert asks_for_list(question) is expected


# ── 반영 여부 확인 ──
@pytest.mark.parametrize("question, expected", [
    ("배송비 변경이 화면설계서에 다 반영됐어?", True),
    ("화면설계서에 아직 옛 값 남은 변경 있어?", True),
    ("배송비 변경이 화면설계서에 반영됐어?", True),
    ("배송비 기준이 뭐야?", False),
    ("변경된 단가가 주문에 적용된 시점이 언제야?", False),
])
def test_asks_reflection(question, expected):
    assert asks_reflection(question) is expected


# ── 개인정보 가리기 ──
@pytest.mark.parametrize("question, secret", [
    ("010-1234-5678 담당자가 누구야?", "010-1234-5678"),
    ("hong@example.com으로 온 요청 있어?", "hong@example.com"),
    ("900101-1234567 회원 정보 알려줘", "900101-1234567"),
])
def test_mask_text_hides_personal_data(question, secret):
    assert secret not in mask_text(question)


@pytest.mark.parametrize("question", ["SFR-012 알려줘", "2026-12-23에 바뀐 거 있어?", "배송비 50,000원 기준"])
def test_mask_text_keeps_ordinary_values(question):
    assert mask_text(question) == question


# ── 실제 LLM·DB로 돌려 찾은 버그의 재발 방지 ──
def test_hidden_screen_design_is_recognized_by_name():
    from app.assistant.tools.find_head import mentions_loosely
    assert mentions_loosely("화면설계서 보여줘", "03_화면설계서.pptx")


def test_prefixed_file_name_is_found():
    from app.assistant.tools.find_head import match_names
    name = "em_02_업무프로세스정의서.pdf"
    assert match_names("업무프로세스정의서 최신본 줘", [name]) == [name]
    assert routing.document_core_name(name) == "업무프로세스정의서"


def test_change_log_is_not_a_stale_place():
    from app.assistant.passages import ValueChange, unreflected_places
    change = ValueChange("비밀번호 8~20자 → 10~20자", "8~20자", "10~20자", ("비밀번호",))
    row = {"text": "비밀번호 8~20자", "heading": "h", "document_name": "문서이력.xlsx"}
    assert unreflected_places([row], [change]) == []
    assert unreflected_places([{**row, "document_name": "01_요구사항정의서.xlsx"}], [change])


def test_definition_row_comes_before_short_rows():
    from app.assistant.retrieval_extra import _definitions
    short = {"text": "요구사항 ID: SFR-001 | 비회원: O"}
    full = {"text": "요구사항 ID: SFR-001 | 상세 설명: 비밀번호는 8~20자이며 영문·숫자·특수문자를 포함한다"}
    other = {"text": "요구사항 ID: SFR-0011 | 상세 설명: 다른 항목"}
    assert _definitions([short, other, full], "SFR-001") == [full, short]


def test_count_collects_every_id_once():
    from app.assistant.retrieval_extra import _COUNT, _count_hits
    assert _COUNT.search("화면설계서에 화면 몇 개 있어?")[1] == "화면"
    assert not _COUNT.search("화면에서 장바구니에 상품 몇 개 담을 수 있어?")
    rows = [{"version_id": 1, "document_name": "03_화면설계서.pptx", "text": text}
            for text in ("화면 ID: SCR-001 | 화면명: 로그인", "화면 ID: SCR-002", "화면 ID: SCR-001")]
    assert "수: 2개. 목록: SCR-001, SCR-002" in _count_hits(rows, "화면")[0]["text"]


def test_copied_passages_take_one_slot():
    from types import SimpleNamespace as Hit
    from app.intelligence.retrieval.retriever import _content_key
    docx = Hit(heading="정의서 > 3. 상세 > P-02 > 업무 규칙", text="정의서 > 3. 상세 > P-02 > 업무 규칙\n내용: 8~20자")
    pdf = Hit(heading="P-02 > 업무 규칙", text="P-02 > 업무 규칙\n내용: 8~20자")
    other = Hit(heading="P-03 > 업무 규칙", text="P-03 > 업무 규칙\n내용: 8~20자")
    assert _content_key(docx) == _content_key(pdf) != _content_key(other)


def test_lead_sentence_ending_with_source_is_not_repeated():
    from app.assistant.answer_post import with_lead
    lead = "우리 팀은 영향 대상입니다 (01_요구사항정의서.xlsx HEAD v3). 이 팀 문서에 옛 값이 남아 있는 곳: 09_테이블정의서."
    answer = "우리 팀은 영향 대상입니다 (01_요구사항정의서.xlsx HEAD v3). 비밀번호 규칙이 바뀌었어요 [1]."
    assert with_lead(lead, answer) == f"{lead} 비밀번호 규칙이 바뀌었어요 [1]."
