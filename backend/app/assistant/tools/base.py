"""챗봇 DB 도구 공통: 인자, 결과, 기간 계산, 결과 문장 만들기.

도구 함수는 그래프 상태를 모른다. (db, user, project_id, team_id, args)만 받아 ToolResult를 돌려주므로
MCP 도구도 같은 함수를 감싸 쓸 수 있다.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.state import Source
from app.organizations.models import User

KST = ZoneInfo("Asia/Seoul")
MAX_ITEMS = 10  # 한 답변에 넣는 최대 항목 수. 넘으면 "외 N건"

Period = Literal["today", "yesterday", "this_week", "last_week", "this_month", "last_month", "recent"]
MAX_TOPIC_TERMS = 4
TOPIC_SCAN = 200  # 주제로 거를 때 훑는 승인 건수 (기간 제한 없이)
# 산출물 ID: SFR-012, IF-008, SCR-006, TC-016, CHG-B22, P-01, TB_ORDER …
# 한글 조사가 바로 붙어도 잡히게 \b 대신 영숫자 경계만 본다 ("TB_ORDER도")
ID_PATTERN = re.compile(r"(?<![A-Za-z0-9_])(?:[A-Z]{1,4}-[A-Z]?\d{1,3}|TB_[A-Z0-9]+(?:_[A-Z0-9]+)*)(?![A-Za-z0-9])")


class ToolArgs(BaseModel):
    """도구 인자. 3단계는 키워드 규칙이, 4단계부터는 LLM 구조화 출력이 채운다."""

    period: Period | None = None  # since·until이 없을 때 쓰는 기간 이름
    since: datetime | None = None
    until: datetime | None = None
    document_name: str | None = Field(default=None, max_length=255)  # 부분 일치
    team: Literal["mine", "all"] | None = None
    # 질문의 주제어 (ID·기능·규칙). 있으면 변경 이력·영향 도구가 요약·변경 상세·문서 이름에서 이 말로 거른다
    topic_terms: list[str] | None = Field(default=None, max_length=MAX_TOPIC_TERMS)
    # 내 할 일의 종류: 내 제출본·내가 승인할 요청·미응답 알림·이미 응답한 알림. 없으면 알림 + 승인 요청 + 최근 반려된 내 제출본
    todo_kind: Literal["submissions", "approvals", "notifications", "responded"] | None = None
    # 변경 내용과 영향을 함께 묻는 질문 (route_intent가 채운다). 영향 도구가 대상이 아닌 변경의 내용도 답한다
    with_changes: bool = False
    # 최신본 조회가 문서 하나가 아니라 볼 수 있는 HEAD 전체 목록을 달라는 질문 (분류 LLM이 채운다)
    list_all: bool = False
    # 아래 둘은 LLM이 아니라 db_tools 노드가 채운다 (최신본 조회)
    # 문서 이름 대신 내용으로 문서를 가리킬 때 검색으로 찾은 후보 문서 이름 (점수 순). []면 찾지 못함
    document_candidates: list[str] | None = None
    question: str | None = None  # 볼 수 없는 문서·비슷한 문서 이름을 찾는 데 쓰는 질문 원문
    typed_question: str | None = None  # 사용자가 입력한 그대로의 질문 (question은 앞 대화로 풀어 쓴 것일 수 있다)


class ToolResult(BaseModel):
    """items: 원본 데이터 (5단계 LLM 답변 재료), sources: 출처 [n] 순서,
    text: 규칙으로 만든 답 (LLM 없이도 답이 나가게), empty: 결과 없음 (출처 없이 답해도 된다)."""

    items: list[dict] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)
    text: str
    empty: bool = False
    final: bool = False  # text가 그대로 최종 답 (코드가 조회·검사까지 끝낸 답이라 LLM이 다시 쓰지 않는다)
    # LLM이 줄여 쓰다 빠뜨리기 쉬운 줄 (후속 변경·옛 값이 남은 곳). 답에 그 ID·문서가 없으면 코드가 답 끝에 붙인다
    notes: list[str] = Field(default_factory=list)
    lead: str | None = None  # 답 첫 문장으로 고정하는 판정 (영향: 질문한 팀이 대상인지). text 맨 앞에도 있다


Tool = Callable[[AsyncSession, User, int, int | None, ToolArgs], Awaitable[ToolResult]]


def now_kst() -> datetime:
    return datetime.now(KST)


def resolve_period(
    args: ToolArgs, *, default_days: int | None, now: datetime | None = None
) -> tuple[datetime | None, datetime | None, str]:
    """(시작, 끝(미포함), 기간 이름). since·until을 직접 주면 그대로 쓴다. default_days가 None이면 기간 제한 없음."""
    now = (now or now_kst()).astimezone(KST)
    if args.since or args.until:
        return args.since, args.until, "지정한 기간"
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    monday = today - timedelta(days=today.weekday())
    if args.period == "today":
        return today, None, "오늘"
    if args.period == "yesterday":
        return today - timedelta(days=1), today, "어제"
    if args.period == "this_month":
        return today.replace(day=1), None, "이번 달"
    if args.period == "last_month":
        first = today.replace(day=1)
        return (first - timedelta(days=1)).replace(day=1), first, "지난달"
    if args.period == "this_week":
        return monday, None, "이번 주"
    if args.period == "last_week":
        return monday - timedelta(days=7), monday, "지난주"
    if args.period == "recent" or default_days is not None:
        days = default_days or 7
        return now - timedelta(days=days), None, f"최근 {days}일"
    return None, None, "전체 기간"


def resolve_scoped_period(
    args: ToolArgs, *, default_days: int | None, now: datetime | None = None
) -> tuple[datetime | None, datetime | None, str]:
    """문서나 주제를 지정하고 기간을 따로 말하지 않았으면(없음·'최근') 기간 제한 없이 본다.
    "화면설계서 최근 변경"이 기본 7일에 잘려 "변경 없음"이 되지 않게 한다."""
    scoped = bool(args.document_name or args.topic_terms)
    if scoped and args.period in (None, "recent") and not (args.since or args.until):
        return None, None, "전체 기간"
    return resolve_period(args, default_days=default_days, now=now)


def period_note(args: ToolArgs, period: str) -> dict:
    """항목에 붙이는 조회 기간. 알려 주지 않으면 LLM이 날짜만 보고 "어제인지 확인할 수 없다"고 답한다."""
    return {"조회 기간": f"{period} (이 기간에 승인된 것만 고른 결과)"} if args.period else {}


def topic_label(terms: list[str] | None) -> str:
    return "·".join(terms or [])


def _topic_text(version) -> str:
    return " ".join([
        version.name or "",
        " ".join(version.summary or []),
        json.dumps(version.analysis_changes or [], ensure_ascii=False, default=str),
    ])


def _has_id(terms: list[str]) -> bool:
    return any(ID_PATTERN.fullmatch(term.strip()) for term in terms)


def matches_topic(terms: list[str] | None, version) -> bool:
    """주제어 중 하나라도 문서 이름·3줄 요약·변경 상세에 들어 있으면 참 (대소문자 무시, 부분 일치).
    산출물 ID가 있으면 ID로만 찾는다 ("TB_MEMBER 컬럼"의 '컬럼'처럼 함께 온 일반어가 다른 변경을 끌어오지 않게)."""
    if not terms:
        return True
    ids = [term for term in terms if ID_PATTERN.fullmatch(term.strip())]
    terms = ids or terms
    text = _topic_text(version)
    return any(term_in_text(term, text) for term in terms)


# 주제어를 낱말로 나눠 다시 찾을 때 빼는 일반어: 이것만 맞아서는 같은 주제라고 볼 수 없다
GENERIC_WORDS = frozenset({
    "기준", "정책", "규칙", "변경", "길이", "최소", "최대", "주기", "형식", "시간", "문구", "항목", "정보",
    "화면", "문서", "관련", "내용", "설명", "값", "개수", "수량", "방식", "처리", "기능", "기한", "범위",
    "한도", "금액", "기간", "횟수", "자릿수", "비율", "단위", "업무", "기획",
})


def filter_by_topic(terms: list[str] | None, rows: list, version_of=lambda row: row[1]) -> list:
    """주제어로 변경을 거른다. 정확히(낱말 모두) 찾아 0건이면, 주제어를 낱말로 나눠 일반어를 빼고
    가장 많은 낱말이 맞는 변경만 남긴다. 이때 일부 낱말만 맞는 변경이 섞일 수 있다 (partial_topic으로 가린다). 분류 LLM이 "비밀번호 최소 길이"를 한 덩어리로 주면
    요약("비밀번호 규칙 8~20자 → 10~20자")에 '최소'가 없어 0건이 되던 것을 막는다. ID는 정확히만 찾는다."""
    if not terms:
        return rows
    strict = [row for row in rows if matches_topic(terms, version_of(row))]
    if strict or _has_id(terms):
        return strict
    words = list(dict.fromkeys(word for term in terms for word in _core_words(term)))
    if not words:
        return []
    scored = [(sum(word in _squash(_topic_text(version_of(row))) for word in words), row) for row in rows]
    best = max((score for score, _ in scored), default=0)
    return [row for score, row in scored if best and score == best]


def _core_words(term: str) -> list[str]:
    """주제어에서 일반어를 뺀 낱말 ("비밀번호 최소 길이" → 비밀번호)."""
    return [_squash(word) for word in term.split() if len(word) >= 2 and word not in GENERIC_WORDS]


def partial_topic(terms: list[str], rows: list, version_of=lambda row: row[1]) -> bool:
    """찾은 변경이 모두 주제어의 일부 낱말만 맞는지. "협력사 평가"로 '협력사'만 있는 변경을 찾은 경우다.
    "파일럿 업체"로 '파일럿 협력사'를 찾은 것처럼 맞는 변경일 수도 있어 버리지 않고, 확정이 아니라고 알린다."""
    if not rows or any(matches_topic(terms, version_of(row)) for row in rows):
        return False
    cores = [words for term in terms if (words := _core_words(term))]
    texts = [_squash(_topic_text(version_of(row))) for row in rows]
    return not any(all(word in text for word in words) for text in texts for words in cores)


# 요약의 "→ 값"에서 바뀐 값을 뽑는다. 숫자와 단위가 있는 값만 쓴다 ("있음·없음" 같은 말로는 잇지 않는다)
_CHANGED_VALUE = re.compile(
    r"→\s*([±]?\d[\d,.~]*\s*(?:만\s*원|원|영업일|개월|일|자|분|시간|개사|개|%|명|건|초|회))"
)
FOLLOW_UPS = 3  # 같은 값을 반영한 후속 변경 수


FRAGMENT = re.compile(r",\s+|\s/\s|\n")  # 요약 한 줄에 여러 변경이 함께 적힌다 (천 단위 쉼표는 나누지 않는다)


# "폴링에서 웹훅으로 변경됐습니다". "BR-07에서 결재 구간은 …으로 변경"의 '에서'는 위치라 바꾸지 않는다
_FROM_TO = re.compile(
    r"(?P<old>\S+(?:\s\S+)?)에서\s+(?P<new>(?:(?!에서\s|→|[가-힣](?:을|를|은|는)\s)[^\n]){1,40}?)(?:으로|로)"
    r"(?=\s*(?:,|변경|바뀌|바뀐|바꾸|바꿨|조정|확대|축소|늘|줄|상향|하향|전환|연장|단축|강화|완화|수정))"
)
_LOCATION = re.compile(r"(?:[A-Z][A-Z0-9]*[-_][A-Z0-9_.-]+|문서|정의서|설계서|기준서|계획서|결과서|항목|목록|화면|테이블|컬럼|절|장|표|규칙)$")


def with_arrows(text: str) -> str:
    """변경 요약의 "A에서 B로 변경"을 "A → B"로 맞춘다. 요약은 AI가 써서 두 표현이 섞여 있다."""
    return _FROM_TO.sub(
        lambda found: found[0] if _LOCATION.search(found["old"]) else f"{found['old']} → {found['new']}", text)


def changed_values(version, terms: list[str] | None = None) -> list[str]:
    """바뀐 뒤의 값. terms가 있으면 그 주제의 변경 부분에서만 찾는다 (함께 적힌 다른 변경의 값으로 잇지 않는다)."""
    parts = [part for line in (version.summary or []) for part in FRAGMENT.split(with_arrows(line))]
    cores = [word for term in terms or [] for word in _core_words(term)]
    related = [part for part in parts if any(word in _squash(part) for word in cores)] or parts
    return list(dict.fromkeys(value.strip() for part in related for value in _CHANGED_VALUE.findall(part)))


def follow_up_rows(
    matched: list, rows: list, version_of=lambda row: row[1], *, terms: list[str] | None = None
) -> list[tuple]:
    """주제로 찾은 변경의 바뀐 값(예: 70,000원)을 다른 말로 반영한 승인 변경. (row, 값) 목록, 최대 FOLLOW_UPS개.
    예) "무료배송 기준 50,000원 → 70,000원" → "TB_ORDER.DLV_FEE 설명 70,000원 반영"(테이블정의서)"""
    values = list(dict.fromkeys(value for row in matched for value in changed_values(version_of(row), terms)))
    if not values:
        return []
    seen = {version_of(row).version_id for row in matched}
    found = []
    for row in rows:
        version = version_of(row)
        if version.version_id in seen:
            continue
        text = _squash(_topic_text(version))
        value = next((value for value in values if _squash(value) in text), None)
        if value:
            found.append((row, value))
            if len(found) == FOLLOW_UPS:
                break
    return found


def mentioned_team(question: str | None, teams: dict[int, str]) -> int | None:
    """질문에 프로젝트 팀이 나오면 그 팀 ID ("회원·상품팀 영향 있어?", "QA 영향 있어?").
    팀 이름 전체, 이름 조각 + '팀', 영문 약어(QA·PMO·DA) 중 하나로 찾는다. '우리 팀'은 팀 이름이 아니다.
    이름 조각만으로는 찾지 않는다 ("결제 기획 바뀐 거"의 '결제'·'기획'은 팀을 가리키지 않는다)."""
    if not question:
        return None
    squashed = _squash(question)
    for team_id, name in teams.items():
        if _squash(name) in squashed:
            return team_id
    for team_id, name in teams.items():
        for part in re.split(r"[·&\s()]+", name):
            if len(part) < 2 or part in ("업무개발", "업무", "데이터"):
                continue
            if part.isascii() and re.search(rf"(?<![A-Za-z]){re.escape(part)}(?![A-Za-z])", question, re.IGNORECASE):
                return team_id
            if not part.isascii() and _squash(part) + "팀" in squashed:
                return team_id
    return None


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text).lower()


def term_in_text(term: str, text: str) -> bool:
    """띄어쓰기를 무시하고 찾는다 ("전결 한도" = "전결한도"). 여러 낱말이면 낱말이 모두 들어 있어도 맞다
    ("ERP 재고 주기" → "ERP 재고 동기화 주기")."""
    squashed = _squash(text)
    if _squash(term) in squashed:
        return True
    words = term.split()
    return len(words) > 1 and all(_squash(word) in squashed for word in words)


def team_label(name: str) -> str:
    """팀 이름 뒤에 '팀'을 붙인다. 이미 '팀'으로 끝나면 그대로 ("기획팀 팀"이 되지 않게)."""
    return name if name.endswith("팀") else f"{name} 팀"


def format_kst(value: datetime | None) -> str:
    if value is None:
        return "-"
    if value.tzinfo is None:  # SQLite는 시간대 없이 돌려준다 (저장은 UTC)
        value = value.replace(tzinfo=ZoneInfo("UTC"))
    return value.astimezone(KST).strftime("%m/%d %H:%M")


def versioned_name(version) -> str:
    """'요구사항정의서.xlsx v3'. 승인 대기·반려된 제출본은 버전 번호가 없어 이름만 쓴다 ("vNone"이 답에 나오지 않게)."""
    return f"{version.name} v{version.version_number}" if version.version_number else version.name


def build_result(
    *, intro: str, lines: list[tuple[str, Source, dict]], total: int, empty_text: str, lead: str | None = None,
    max_items: int = MAX_ITEMS,
) -> ToolResult:
    """lines: (문장, 출처, 원본) 목록. 문장마다 출처 번호 [n]을 붙인다.
    lead가 있으면 규칙 답(text)의 첫 줄로 두고, LLM 답에서도 첫 문장으로 고정한다."""
    if not lines:
        text = f"{lead}\n{empty_text}" if lead and lead != empty_text else empty_text
        return ToolResult(text=text, empty=True, lead=lead)
    shown = lines[:max_items]
    body = [f"{number}. {sentence} [{number}]" for number, (sentence, _, _) in enumerate(shown, 1)]
    if total > len(shown):
        body.append(f"외 {total - len(shown)}건이 더 있습니다.")
    return ToolResult(
        items=[item for _, _, item in shown],
        sources=[{**source, **({"version_id": item["version_id"]} if item.get("version_id") is not None else {})}
                 for _, source, item in shown],
        text="\n".join([*([lead] if lead else []), intro, *body]),
        lead=lead,
    )
