"""챗봇 의도 분류 평가: 질문셋(data/docset/questions.py) 165개를 실제 LLM으로 분류한다.

OpenAI를 질문 수만큼 부르므로(비용 발생) pytest에 넣지 않고 필요할 때 직접 실행한다.
backend 폴더에서:
    PYTHONPATH=. uv run python tests/assistant_eval/eval_route_intent.py [--model 모델] [--rule]

- 정답 의도가 둘(복합 질문)이면 그중 하나를 맞히면 정답으로 친다.
- 문서 목록은 질문 프로젝트(A·B)의 문서 이름을 넣는다 ('미지정'은 둘 다).
- --rule: LLM 대신 키워드 규칙(대체 경로)의 정확도를 잰다.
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

import project_a
import project_b
from questions import QUESTIONS

from app.assistant import llm
from app.assistant.prompts import PROMPT_VERSION
from app.assistant.routing import rule_intent

LABELS = {
    "최신본 조회": "find_head", "변경 이력": "change_history", "내용 질의": "doc_qa",
    "영향 질문": "impact", "내 할 일": "my_todo", "범위 밖": "out_of_scope",
}
DOCUMENTS = {
    "A": sorted(doc["name"] for doc in project_a.DOCS.values()),
    "B": sorted(doc["name"] for doc in project_b.DOCS.values()),
}
DOCUMENTS["미지정"] = sorted(set(DOCUMENTS["A"]) | set(DOCUMENTS["B"]))
CONCURRENCY = 8


async def classify_all(use_rule: bool) -> list[tuple]:
    semaphore = asyncio.Semaphore(CONCURRENCY)

    async def one(row):
        project, question = row[0], row[1]
        if use_rule:
            return row, rule_intent(question), None, 0.0
        async with semaphore:
            started = time.perf_counter()
            output = await llm.classify(question, DOCUMENTS[project])
            elapsed = time.perf_counter() - started
        return row, (output.intent if output else "실패"), output, elapsed

    return await asyncio.gather(*(one(row) for row in QUESTIONS))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", help="LLM_ASSISTANT_MODEL 대신 쓸 모델")
    parser.add_argument("--rule", action="store_true", help="키워드 규칙의 정확도")
    options = parser.parse_args()
    if options.model:
        llm.settings.LLM_ASSISTANT_MODEL = options.model
    if not options.rule and llm.get_client() is None:
        sys.exit("OPENAI_API_KEY가 없습니다.")

    results = asyncio.run(classify_all(options.rule))
    correct, total, wrong, latencies = Counter(), Counter(), [], []
    for row, predicted, _output, elapsed in results:
        golds = [LABELS[label] for label in row[2].split(";")]
        total[golds[0]] += 1
        latencies.append(elapsed)
        if predicted in golds:
            correct[golds[0]] += 1
        else:
            wrong.append((row, predicted))

    name = "키워드 규칙" if options.rule else f"{llm.assistant_model()} · {PROMPT_VERSION}"
    hits = sum(correct.values())
    print(f"# {name}\n전체 {hits}/{len(results)} = {hits / len(results):.1%}")
    for intent in LABELS.values():
        print(f"  {intent:15} {correct[intent]}/{total[intent]}")
    if not options.rule:
        latencies.sort()
        print(f"지연 중앙값 {latencies[len(latencies) // 2]:.2f}초 · 최대 {latencies[-1]:.2f}초")
    print(f"\n# 틀린 질문 {len(wrong)}개 (정답 → 예측 | 유형 | 비고)")
    for row, predicted in wrong:
        print(f"- {row[1]} | {row[2]} → {predicted} | {row[3]} | {row[6][:40]}")


if __name__ == "__main__":
    main()
