"""챗봇 질문 판별 규칙: 의도·할 일 종류·가정 질문·소유 질문 등 LLM 없이 가리는 함수."""

from __future__ import annotations

import re

from app.assistant.schemas import HISTORY_PROMPT_ANSWER_CHARS
from app.assistant.state import ChatState, Intent
from app.assistant.tools.base import (
    ID_PATTERN,
    MAX_TOPIC_TERMS,
)

# ── 키워드 규칙: LLM 키가 없거나 호출이 실패할 때 쓰는 의도 분류 ──
# 키워드는 프론트 목업(mocks/data.ts assistantKnowledge)과 맞췄다. 위에서부터 먼저 맞는 것을 쓴다.
_STUB_INTENT_KEYWORDS: tuple[tuple[Intent, tuple[str, ...]], ...] = (
    (
        "out_of_scope",
        ("날씨", "점심 뭐", "점심 메뉴", "점심 추천", "점심 먹"),  # "점심시간 마감 규칙"은 문서 질문
    ),  # 인사·감사는 rule_intent가 먼저 greeting으로 본다
    (
        "change_history",
        ("지난주", "이번주", "뭐 바뀐", "바뀐", "변경 이력", "최근 승인"),
    ),
    ("my_todo", ("확인 안", "미확인", "할 일")),
    ("impact", ("영향",)),
)


# 키워드 규칙: 기간·팀 범위 (LLM이 실패할 때 ToolArgs를 채운다)
_STUB_PERIODS = (
    ("지난달", "last_month"),
    ("이번 달", "this_month"),
    ("이번달", "this_month"),
    ("어제", "yesterday"),
    ("지난주", "last_week"),
    ("이번주", "this_week"),
    ("이번 주", "this_week"),
    ("오늘", "today"),
    ("최근", "recent"),
)


# 내 할 일 종류 (LLM이 실패하거나 Decisions 경로라 todo_kind가 없을 때). 위에서부터 먼저 맞는 것
_TODO_KIND_KEYWORDS = (
    (
        "submissions",
        (
            "올린",
            "제출",
            "내가 낸",
            "내가 요청한",
            "내 변경 요청",
            "반려된 내",
            "내 제출",
            "승인됐",
            "승인 났",
        ),
    ),
    ("approvals", ("승인해야", "승인할", "결재")),
    ("notifications", ("알림", "리마인드", "확인 안", "응답 안", "응답해야", "미확인")),
)


# 이미 응답한 알림을 묻는 말 ("작업 필요로 응답한 거", "작업 불필요 누른 변경"). "응답 안 한·응답해야 할"은 아니다
_RESPONDED = re.compile(
    r"(?:답|표시|체크|선택)(?:한|했|하신)(?!\s*적\s*(?:이\s*)?없)|누른|눌렀"
)


# 승인된 문서·변경 목록을 묻는 말 ("최근 승인된 문서 보여 줘"). 내 일이라는 말이 있으면 아니다 ("내가 올린 문서 중 승인된 거")
_APPROVED_DOCUMENTS = re.compile(r"승인된\s*(?:문서|변경|버전)")
_MINE = re.compile(
    r"(?<![가-힣])(?:내|나|제|저)(?:가|의|는|도|한테|에게)?(?![가-힣])|올린|제출|알림|요청"
)


def asks_approved_documents(question: str) -> bool:
    return bool(_APPROVED_DOCUMENTS.search(question)) and not _MINE.search(question)


def rule_todo_kind(question: str) -> str | None:
    if _RESPONDED.search(question):
        return "responded"
    for kind, words in _TODO_KIND_KEYWORDS:
        if any(word in question for word in words):
            return kind
    return None


def stub_tool_args(question: str) -> dict:
    args: dict = {}
    if kind := rule_todo_kind(question):  # my_todo가 아니면 도구가 쓰지 않는다
        args["todo_kind"] = kind
    for word, period in _STUB_PERIODS:
        if word in question:
            args["period"] = period
            break
    ids = list(dict.fromkeys(ID_PATTERN.findall(question)))[:MAX_TOPIC_TERMS]
    if ids:  # 키워드 규칙은 산출물 ID만 주제어로 쓴다
        args["topic_terms"] = ids
    if "우리 팀" in question or "우리팀" in question:
        args["team"] = "mine"
    elif "전체" in question or "모든 팀" in question:
        args["team"] = "all"
    return args


# 가리키는 말만 있는 질문 ("이 변경 우리 팀이 봐야 돼?"): 화면 문맥이 없으면 무엇인지 알 수 없다
_DEICTIC = re.compile(
    r"(?<![가-힣])(?:이|그)\s?(?:변경|문서|건)|(?<![가-힣])(?:이거|그거)"
)


def needs_clarification(
    state_intent: str, args: dict, question: str, has_history: bool
) -> bool:
    """앞 대화가 없고, 변경 이력·영향 질문이 문서·주제 없이 '이 변경·이거'로만 가리키면 되묻는다."""
    return (
        not has_history
        and state_intent in ("change_history", "impact")
        and not args.get("document_name")
        and not args.get("topic_terms")
        and bool(_DEICTIC.search(question))
    )


# 가정형 영향 질문: 아직 일어나지 않은 변경 ("바꾸면 어느 팀이 고쳐야 해?")
HYPOTHETICAL = re.compile(
    r"(바뀌|바꾸|늘리|줄이|늘어나|줄어들|변경하|변경되|바꿔지)면|(으로|로) 하면"
)
_HYPOTHETICAL_ASK = (
    "팀",
    "누구",
    "알려",
    "고쳐",
    "고칠",
    "바꿔야",
    "영향",
    "작업",
    "수정",
    "반영",
)


def is_hypothetical(question: str) -> bool:
    """가정한 변경 + 영향을 묻는 말이 함께 있으면 가정형 (키워드 규칙·LLM 결과 보정)."""
    return bool(HYPOTHETICAL.search(question)) and any(
        word in question for word in _HYPOTHETICAL_ASK
    )


_GREETING_WORDS = ("안녕", "고마워", "고맙", "감사", "땡큐", "수고")
_GREETING_MAX_CHARS = 12  # 짧은 말만 인사로 본다
_ASKS_MORE = re.compile(r"근데|그런데|[은는]\s*\?")  # "고마워 근데 배송비는?"은 질문
# "최신 환불 정책"·"화면설계서에서 버튼 문구"는 내용 질문이다: 최신본·파일을 달라는 꼴만 최신본 조회로 본다
_ASKS_HEAD = re.compile(
    r"최신본|최신\s*(?:문서|버전|파일)|^\s*화면설계서\s*[?.]?\s*$"
    r"|(?:최신|화면설계서)(?:\s*(?:거|것|파일|문서|링크))?\s*(?:좀\s*)?(?:줘|주세요|보여|열어|어디|링크|찾아)"
)


def rule_intent(question: str) -> Intent:
    compact = re.sub(r"[\s!.~?ㅎㅋ^]+", "", question)
    if (
        len(compact) <= _GREETING_MAX_CHARS
        and any(word in compact for word in _GREETING_WORDS)
        and not _ASKS_MORE.search(question)
    ):
        return "greeting"
    if _ASKS_HEAD.search(question) and not any(word in question for word in _STUB_INTENT_KEYWORDS[0][1]):
        return "find_head"
    for candidate, keywords in _STUB_INTENT_KEYWORDS:
        if any(keyword in question for keyword in keywords):
            return candidate
    return "doc_qa"


# 변경 내용을 묻는 말 + 팀 영향을 묻는 말이 함께 있는 질문 ("바뀐 거 요약하고 우리 팀 영향 있는지")
_ASKS_CHANGES = re.compile(
    r"요약|정리|(?:뭐|뭘|무엇|무슨|어떻게|언제|어디).{0,8}(?:바뀌|바뀐|바꼈|달라|변경)|바뀐\s*(?:내용|점|부분)|변경\s*(?:내용|사항|내역|점)"
)
_ASKS_IMPACT = re.compile(
    r"영향|팀[가-힣]*\s.{0,12}(?:(?:고쳐|수정해|반영해|작업해|확인해|봐|바꿔)야|고칠|작업할|할\s*(?:거|것|일))"
)


# "단가 만료 알림 배치 우리 거야?": 변경이 아니라 그 산출물이 어느 팀 것인지 묻는 말 (문서의 소유 팀·담당 개발팀으로 답한다)
_ASKS_OWNER = re.compile(r"(?:우리|누구|어느\s*팀|무슨\s*팀)\s*(?:팀\s*)?(?:거|것|꺼|담당|소관|소유)(?:야|예요|이야|인가|임|\?|$)")
_MENTIONS_CHANGE = re.compile(r"바뀌|바뀐|바꾸|바꿔|변경|수정|개정|영향|고쳐|고칠|반영|작업")


def asks_owner(question: str) -> bool:
    return bool(_ASKS_OWNER.search(question)) and not _MENTIONS_CHANGE.search(question)


def asks_changes_and_impact(question: str) -> bool:
    return bool(_ASKS_CHANGES.search(question) and _ASKS_IMPACT.search(question))


def history_for_prompt(history: list[dict]) -> list[dict] | None:
    """분류 LLM에 넣는 앞 대화: 답은 짧게 자르고 출처 문서 이름을 붙인다. 없으면 None."""
    turns = [
        {
            "question": turn["question"],
            "answer": turn["answer"][:HISTORY_PROMPT_ANSWER_CHARS],
            **({"sources": turn["sources"]} if turn.get("sources") else {}),
        }
        for turn in history
    ]
    return turns or None


def asked(state: ChatState) -> str:
    """검색·도구·답변에 쓰는 질문: 앞 대화를 채운 독립 질문 (없으면 입력 그대로).
    값 검증은 이것이 아니라 사용자가 입력한 question만 근거로 인정한다 (앞 답의 숫자가 검증을 통과하지 않게)."""
    return state.get("standalone_question") or state["question"]


def search_question(state: ChatState) -> str:
    """문서 검색에 쓰는 질문: 내용 부분만 떼어 낸 doc_query (복합·범위 밖이 섞인 질문),
    변경 이력·영향의 주제 문단이면 주제어, 없으면 독립 질문."""
    if state.get("doc_query"):
        return state["doc_query"]
    terms = (state.get("tool_args") or {}).get("topic_terms")
    if state.get("topic_passages") and terms:
        return " ".join(terms)
    return asked(state)


# 질문한 사람의 팀을 가리키는 말 ("포인트 소멸 배치 우리 팀 거야?")
OUR_TEAM = re.compile(r"(?<![가-힣])(?:우리|저희)(?!\s*(?:회사|나라))")


_NAME_PREFIX = re.compile(r"^\s*\[[^\]]*\]\s*|^\s*(?:[A-Za-z]{1,5}_)?\d+[_.\-\s]+")


def document_core_name(name: str) -> str:
    """'[E2E1216] 01_요구사항정의서.xlsx' → '요구사항정의서'. 질문 속 문서 이름 찾기에 쓴다."""
    core = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name.strip())
    while True:
        stripped = _NAME_PREFIX.sub("", core, count=1)
        if stripped == core:
            return core.strip()
        core = stripped
