"""챗봇 답변 평가: 질문셋 B(구매·발주)의 '내용 질의' 질문을 실제 그래프(검색 + LLM)로 돌린다.

로컬 DB에 구매B 문서가 올라가 있어야 한다. OpenAI를 질문마다 2~4번 부르므로(비용 발생) pytest에 넣지 않는다.
backend 폴더에서:
    PYTHONPATH=. uv run python tests/assistant_eval/eval_answer.py --user 5 --project 1 [--limit 10]

- 자동으로 재는 것: 답의 출처(LLM 답 / 원문 답 / 거절), 재검색·재생성 횟수, 지연 시간
- 정답 비교는 사람이 본다: 답 옆에 질문셋의 '정답·비고'를 함께 출력한다
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections import Counter
from pathlib import Path

DOCSET = Path(__file__).resolve().parents[3] / "data" / "docset"
sys.path.insert(0, str(DOCSET))

from questions import QUESTIONS

from app.assistant import search
from app.assistant.graph import RECURSION_LIMIT, graph
from app.assistant.nodes import FALLBACK_ANSWER, OUT_OF_SCOPE_ANSWER
from app.assistant.prompts import ANSWER_PROMPT_VERSION
from app.assistant.state import ChatContext
from app.assistant.tracing import configure_tracing, flush_traces
from app.db.session import engine


def outcome(result: dict) -> str:
    if result["answer"] in (FALLBACK_ANSWER, OUT_OF_SCOPE_ANSWER):
        return "거절"
    return "LLM 답" if result.get("answer_source") == "llm" else "원문 답"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--user", type=int, required=True, help="질문하는 사용자 ID (프로젝트 멤버)")
    parser.add_argument("--project", type=int, required=True)
    parser.add_argument("--limit", type=int, default=0, help="앞에서 몇 개만")
    parser.add_argument("--trace", action="store_true", help="이 실행을 LangSmith에 기록한다 (LANGSMITH_API_KEY 필요)")
    options = parser.parse_args()
    traced = options.trace and configure_tracing(force=True)
    if options.trace and not traced:
        print("LANGSMITH_API_KEY가 없어 추적하지 않습니다.")

    rows = [row for row in QUESTIONS if row[0] in ("B", "미지정") and "내용 질의" in row[2].split(";")]
    rows = rows[: options.limit] if options.limit else rows
    await asyncio.to_thread(search.warm_up)  # 모델 로딩 시간을 지연에 넣지 않는다

    counts, latencies, attempts, retries = Counter(), [], Counter(), Counter()
    context = ChatContext(user_id=options.user, project_id=options.project)
    for row in rows:
        started = time.perf_counter()
        result = await graph.ainvoke(
            {"question": row[1]}, context=context, config={"recursion_limit": RECURSION_LIMIT, "run_name": "assistant", "tags": ["assistant", "eval_answer"]}
        )
        elapsed = time.perf_counter() - started
        kind = outcome(result)
        counts[kind] += 1
        latencies.append(elapsed)
        attempts[result.get("generate_attempts", 0)] += 1
        searched = result.get("retrieve_attempts", 0)
        if searched > 1:
            retries[kind] += 1
        sources = ", ".join(f"[{n}] {s['doc']} {s['section']}" for n, s in enumerate(result["sources"], 1))
        rewritten = f", 재검색어 '{result['search_query']}'" if searched > 1 else ""
        print(f"\n## {row[1]}  ({kind}, 의도 {result['intent']}{rewritten}, {elapsed:.1f}초)")
        print(f"답: {result['answer']}")
        print(f"출처: {sources or '-'}")
        print(f"정답·비고: {row[6]}")
    await engine.dispose()
    if traced:
        flush_traces()

    latencies.sort()
    print(f"\n# {ANSWER_PROMPT_VERSION} · 질문 {len(rows)}개")
    print(" · ".join(f"{kind} {n}" for kind, n in counts.most_common()))
    print("생성 횟수 " + " · ".join(f"{k}회 {v}" for k, v in sorted(attempts.items())))
    print("재검색한 질문 " + (" · ".join(f"{kind} {n}" for kind, n in retries.most_common()) or "없음"))
    print(f"지연 중앙값 {latencies[len(latencies) // 2]:.1f}초 · 최대 {latencies[-1]:.1f}초")


if __name__ == "__main__":
    asyncio.run(main())
