"""변경 3줄 요약 LLM 호출

summarize(입력) → 3줄. 판정(judge/llm.py)과 같은 규칙을 따른다.
- DB를 모른다. 결과 저장은 부르는 쪽(app/worker/tasks/impact.py)이 한다.
- OpenAI 클라이언트는 부르는 쪽이 만들어 넘긴다. 테스트에서는 가짜 클라이언트를 넣는다.
- API 오류는 잡지 않고 그대로 올린다. 실패했을 때 무엇을 보여 줄지는 부르는 쪽이 정한다.
- 글은 마스킹된 것만 받는다 (analyze() 결과의 행).
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from openai import OpenAI
from pydantic import BaseModel, Field

from app.intelligence.prompts.summary import PROMPT_VERSION, SYSTEM_PROMPT
from app.pipeline.models import ROW_AFTER, ROW_BEFORE, ROW_ITEM, ROW_LOCATION, ROW_TYPE

SUMMARY_LINES = 3
# 입력이 너무 길면 비용·시간이 늘고 요약 품질도 떨어진다. 앞쪽(문서 순서) 변경부터 넣는다
MAX_CHANGES = 60
MAX_VALUE_CHARS = 300
# 한국어 요약인데 모델이 가끔 일본·중국식 마침표(。, 반각 ｡)를 붙인다
_CJK_STOPS = "。｡"


class SummaryOutput(BaseModel):
    """요약 답안지 양식 (구조화 출력)."""

    lines: list[str] = Field(
        description="변경 요약 정확히 3줄. 한 줄은 한 문장, 60자 안팎. 중요한 변경부터.",
    )  # 줄 수 제약(minItems)은 구조화 출력 strict 모드 지원이 모델마다 달라 코드에서 자른다


@dataclass(frozen=True)
class SummaryResult:
    lines: list[str]
    model: str
    prompt_version: str
    latency_ms: int
    input_tokens: int
    output_tokens: int


def _clip(text: object) -> str:
    value = "" if text is None else str(text)
    return value if len(value) <= MAX_VALUE_CHARS else value[:MAX_VALUE_CHARS] + "…"


def build_summary_input(*, document_name: str, is_new: bool, rows: Iterable[Mapping[str, object]]) -> dict:
    """요약 입력. rows는 analyze()의 행 (유형·위치·항목·이전 값·이후 값)."""
    rows = list(rows)
    changes = [
        {
            "type": _clip(row.get(ROW_TYPE)),
            "location": _clip(row.get(ROW_LOCATION)),
            "item": _clip(row.get(ROW_ITEM)),
            "before": _clip(row.get(ROW_BEFORE)),
            "after": _clip(row.get(ROW_AFTER)),
        }
        for row in rows[:MAX_CHANGES]
    ]
    return {
        "document": {"name": document_name, "is_new": is_new},
        "changes": changes,
        "truncated": len(rows) > MAX_CHANGES,
    }


def clean_line(line: str) -> str:
    """요약 한 줄 정리. 줄 끝의 。는 지우고, 줄 안의 。는 '.'로 바꾼다."""
    text = line.strip().rstrip(_CJK_STOPS + " ").strip()
    for stop in _CJK_STOPS:
        text = text.replace(stop, ".")
    return text


def summarize(problem: dict, *, client: OpenAI, model: str) -> SummaryResult:
    """요약 3줄. 변경이 하나도 없으면 LLM을 부르지 않고 빈 목록을 돌려준다."""
    if not problem["changes"]:
        return SummaryResult([], model, PROMPT_VERSION, 0, 0, 0)
    started = time.perf_counter()
    response = client.responses.parse(
        model=model,
        instructions=SYSTEM_PROMPT,
        input=json.dumps(problem, ensure_ascii=False),
        text_format=SummaryOutput,
    )
    output = response.output_parsed
    lines = [text for line in (output.lines if output else []) if line and (text := clean_line(line))]
    usage = response.usage
    return SummaryResult(
        lines=lines[:SUMMARY_LINES],
        model=model,
        prompt_version=PROMPT_VERSION,
        latency_ms=round((time.perf_counter() - started) * 1000),
        input_tokens=usage.input_tokens if usage else 0,
        output_tokens=usage.output_tokens if usage else 0,
    )
