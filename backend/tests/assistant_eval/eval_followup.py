"""챗봇 후속 질문 평가: 2턴 대화를 실제 그래프(분류·검색·답변 LLM)로 돌린다.

질문셋에는 이어지는 대화가 없어 로컬 DB(구매B 문서 v2, 가나몰 업무규칙서)로 시나리오를 만들었다.
첫 질문의 답을 실제로 받은 뒤 그 답을 history로 넣어 둘째 질문을 보낸다 (화면과 같은 방식).
OpenAI를 부르므로(비용 발생) pytest에 넣지 않는다. backend 폴더에서:
    PYTHONPATH=. uv run python tests/assistant_eval/eval_followup.py --user 5 --project 1

자동으로 재는 것: 둘째 질문이 독립 질문으로 바뀌었는지(입력과 다른지), 결과 유형, 지연.
독립 질문이 맞게 바뀌었는지와 답이 맞는지는 사람이 본다 (기대 내용을 함께 출력한다).
"""

from __future__ import annotations

import argparse
import asyncio
import time
from collections import Counter

from app.assistant import search
from app.assistant.graph import RECURSION_LIMIT, graph
from app.assistant.nodes import FALLBACK_ANSWER, GREETING_ANSWER, OUT_OF_SCOPE_ANSWER
from app.assistant.prompts import PROMPT_VERSION
from app.assistant.schemas import HISTORY_ANSWER_CHARS
from app.assistant.state import ChatContext
from app.assistant.tracing import configure_tracing, flush_traces
from app.db.session import engine

# (첫 질문, 후속 질문, 기대: 독립 질문이 가리켜야 할 것)
SCENARIOS = [
    ("구매팀장 전결 한도 얼마야?", "그럼 구매본부장은?", "구매본부장 결재 한도 (2,000만~5,000만원 미만)"),
    ("요구사항정의서 v1이랑 v2 뭐가 달라?", "그 문서 최신본 보여줘", "요구사항정의서 최신본 (find_head)"),
    ("협력사 비밀번호 몇 번 틀리면 잠겨?", "잠기면 얼마 동안 못 써?", "협력사 계정 잠금 시간 (30분)"),
    ("긴급 발주는 최소 며칠 줘야 해?", "일반 발주는?", "일반 발주 표준 리드타임 (7영업일)"),
    ("수입검사 수량 허용 오차 기준 알려줘", "넘으면 어떻게 돼?", "허용 오차 초과 시 처리 (수량 불합격)"),
    ("견적 요청은 최소 몇 개사에 보내야 돼?", "예외는 없어?", "단일 협력사 품목 예외 (사유 입력)"),
    ("배송비 정책 알려줘", "제주도는?", "제주·도서산간 추가 배송비 (3,000원)"),
    ("내가 아직 확인 안 한 거 있어?", "그거 무슨 내용이야?", "미확인 알림 문서의 변경 내용 (change_history)"),
    ("발주번호 형식이 뭐야?", "고마워", "인사 (greeting)"),
    ("구매팀장 전결 한도 얼마야?", "협력사 비밀번호 몇 번 틀리면 잠겨?", "앞 대화와 무관한 새 질문 → 그대로"),
]


def outcome(result: dict) -> str:
    if result["answer"] == GREETING_ANSWER:
        return "인사"
    if result["answer"] == OUT_OF_SCOPE_ANSWER:
        return "범위 밖"
    if result["answer"] == FALLBACK_ANSWER:
        return "거절"
    return "LLM 답" if result.get("answer_source") == "llm" else "원문 답"


async def ask(question: str, history: list[dict], context: ChatContext) -> dict:
    return await graph.ainvoke(
        {"question": question, "history": history}, context=context, config={"recursion_limit": RECURSION_LIMIT, "run_name": "assistant", "tags": ["assistant", "eval_followup"]}
    )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--user", type=int, required=True)
    parser.add_argument("--project", type=int, required=True)
    parser.add_argument("--trace", action="store_true", help="이 실행을 LangSmith에 기록한다 (LANGSMITH_API_KEY 필요)")
    options = parser.parse_args()
    traced = options.trace and configure_tracing(force=True)
    if options.trace and not traced:
        print("LANGSMITH_API_KEY가 없어 추적하지 않습니다.")
    await asyncio.to_thread(search.warm_up)

    context = ChatContext(user_id=options.user, project_id=options.project)
    counts, rewritten, latencies = Counter(), 0, []
    for first, follow, expected in SCENARIOS:
        before = await ask(first, [], context)
        sources = [f"{source['doc']} {source['version']}" for source in before["sources"]]
        history = [{"question": first, "answer": before["answer"][:HISTORY_ANSWER_CHARS], "sources": sources}]
        started = time.perf_counter()
        after = await ask(follow, history, context)
        latencies.append(time.perf_counter() - started)
        kind = outcome(after)
        counts[kind] += 1
        changed = after.get("standalone_question", follow) != follow
        rewritten += changed
        print(f"\n## {first} → {follow}")
        print(f"첫 답: {before['answer'][:120]}")
        print(f"독립 질문: {after.get('standalone_question')}  ({'바뀜' if changed else '그대로'}, 의도 {after['intent']})")
        print(f"기대: {expected}")
        print(f"답 ({kind}): {after['answer'][:200]}")
    await engine.dispose()
    if traced:
        flush_traces()

    latencies.sort()
    print(f"\n# {PROMPT_VERSION} · 시나리오 {len(SCENARIOS)}개")
    print(f"독립 질문으로 바뀐 후속 질문 {rewritten}")
    print(" · ".join(f"{kind} {n}" for kind, n in counts.most_common()))
    print(f"후속 질문 지연 중앙값 {latencies[len(latencies) // 2]:.1f}초 · 최대 {latencies[-1]:.1f}초")


if __name__ == "__main__":
    asyncio.run(main())
