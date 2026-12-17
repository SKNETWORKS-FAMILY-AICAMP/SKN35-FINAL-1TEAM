"""챗봇 DB 도구 공통: 인자, 결과, 기간 계산, 결과 문장 만들기.

도구 함수는 그래프 상태를 모른다. (db, user, project_id, team_id, args)만 받아 ToolResult를 돌려주므로
MCP 도구도 같은 함수를 감싸 쓸 수 있다.
"""

from __future__ import annotations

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

Period = Literal["today", "this_week", "last_week", "recent"]


class ToolArgs(BaseModel):
    """도구 인자. 3단계는 키워드 규칙이, 4단계부터는 LLM 구조화 출력이 채운다."""

    period: Period | None = None  # since·until이 없을 때 쓰는 기간 이름
    since: datetime | None = None
    until: datetime | None = None
    document_name: str | None = Field(default=None, max_length=255)  # 부분 일치
    team: Literal["mine", "all"] | None = None


class ToolResult(BaseModel):
    """items: 원본 데이터 (5단계 LLM 답변 재료), sources: 출처 [n] 순서,
    text: 규칙으로 만든 답 (LLM 없이도 답이 나가게), empty: 결과 없음 (출처 없이 답해도 된다)."""

    items: list[dict] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)
    text: str
    empty: bool = False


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
    if args.period == "this_week":
        return monday, None, "이번 주"
    if args.period == "last_week":
        return monday - timedelta(days=7), monday, "지난주"
    if args.period == "recent" or default_days is not None:
        days = default_days or 7
        return now - timedelta(days=days), None, f"최근 {days}일"
    return None, None, "전체 기간"


def format_kst(value: datetime | None) -> str:
    if value is None:
        return "-"
    if value.tzinfo is None:  # SQLite는 시간대 없이 돌려준다 (저장은 UTC)
        value = value.replace(tzinfo=ZoneInfo("UTC"))
    return value.astimezone(KST).strftime("%m/%d %H:%M")


def build_result(
    *, intro: str, lines: list[tuple[str, Source, dict]], total: int, empty_text: str
) -> ToolResult:
    """lines: (문장, 출처, 원본) 목록. 문장마다 출처 번호 [n]을 붙인다."""
    if not lines:
        return ToolResult(text=empty_text, empty=True)
    shown = lines[:MAX_ITEMS]
    body = [f"{number}. {sentence} [{number}]" for number, (sentence, _, _) in enumerate(shown, 1)]
    if total > len(shown):
        body.append(f"외 {total - len(shown)}건이 더 있습니다.")
    return ToolResult(
        items=[item for _, _, item in shown],
        sources=[source for _, source, _ in shown],
        text="\n".join([intro, *body]),
    )
