"""Run the existing end-to-end chatbot evaluation with an explicitly selected model composition."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import openai
from compare_llm_models import (
    MODELS,
    RecordingClient,
    decision_answers,
    predicate,
    usage_metrics,
)
from eval_chatbot import JUDGE_PROMPT, Judgement, judge_all, report, run_questions
from load_eval_org import BUSINESS_DATE

from app.assistant import llm, search
from app.core.config import settings
from app.db.session import engine
from app.intelligence.retrieval import query_planner, retriever


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    generative = [key for key, model in MODELS.items() if model.endpoint == "responses"]
    parser.add_argument("--route", choices=MODELS, required=True)
    parser.add_argument("--split", choices=generative, required=True)
    parser.add_argument("--answer", choices=generative, required=True)
    parser.add_argument("--verify", choices=MODELS, required=True)
    parser.add_argument("--route-fallback", choices=generative, default="luna-medium")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--intent", default="내용 질의")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--prices", type=Path)
    args = parser.parse_args()
    if args.out.exists() and any(args.out.iterdir()):
        parser.error("새 결과 폴더를 지정하세요.")
    prices = json.loads(args.prices.read_text(encoding="utf-8")) if args.prices else {}
    args.out.mkdir(parents=True, exist_ok=True)
    route, split, answer, verify = (MODELS[key] for key in (args.route, args.split, args.answer, args.verify))
    route_response = MODELS[args.route_fallback] if route.endpoint == "decisions" else route
    original_classify, original_answer, original_verify = llm.classify, llm.answer, llm.check_grounding
    key = settings.OPENAI_API_KEY or settings.LLM_API_KEY
    if not key:
        parser.error("OPENAI_API_KEY 또는 LLM_API_KEY가 필요합니다")
    split_calls = []
    async with openai.AsyncOpenAI(api_key=key, timeout=120, max_retries=0) as api:
        clients = {name: RecordingClient(api) for name in ("route", "answer", "verify", "rewrite_and_other")}

        async def classify(*pos, **kwargs):
            return await original_classify(*pos, **{**kwargs, "client": clients["route"],
                                                    "model": route_response.model, "effort": route_response.effort})

        async def generate(*pos, **kwargs):
            return await original_answer(*pos, **{**kwargs, "client": clients["answer"],
                                                   "model": answer.model, "effort": answer.effort})

        async def verify_answer(body, evidence, common, **kwargs):
            client = clients["verify"]
            if verify.endpoint == "responses":
                return await original_verify(body, evidence, common, client=client, model=verify.model, effort=verify.effort)
            try:
                response = await client.decisions.create(
                    model=verify.model, input=[{"role": "developer", "content": llm.GROUNDING_INSTRUCTIONS},
                                               {"role": "user", "content": json.dumps({"answer": body, "citations": dict(enumerate(evidence, 1)), "common_evidence": common}, ensure_ascii=False)}],
                    questions=[{"name": "supported", "type": "predicate", "instructions": "모든 사실 주장이 각각 인용한 근거에서 뒷받침되는가?"}])
                return predicate(decision_answers(response), "supported")
            except openai.OpenAIError:
                return None

        async def plan(question):
            # Retrieval runs in another thread/event loop. Use a loop-local HTTP client.
            async with openai.AsyncOpenAI(api_key=key, timeout=120, max_retries=0) as split_api:
                recorder = RecordingClient(split_api)
                try:
                    return await query_planner.classify_question(question, client=recorder, model=split.model, effort=split.effort)
                except (openai.OpenAIError, ValueError):
                    return [query_planner.SearchQuery(question)]
                finally:
                    split_calls.extend(recorder.calls)

        original_decide = llm.decide_route

        async def decide(*pos, **kwargs):
            return await original_decide(*pos, **{**kwargs, "client": clients["route"]})

        await asyncio.to_thread(search.warm_up)
        # Decisions keeps the application's confidence/compound fallback policy. The
        # chosen fallback is recorded. Rewrite/SQL retain the Luna service baseline.
        try:
            with patch.object(settings, "LLM_ASSISTANT_DECISIONS", route.endpoint == "decisions"), \
                 patch.object(settings, "LLM_ASSISTANT_MODEL", "gpt-6-luna"), \
                 patch.object(llm, "get_client", lambda: clients["rewrite_and_other"]), \
                 patch.object(llm, "decide_route", decide), patch.object(llm, "classify", classify), \
                 patch.object(llm, "answer", generate), patch.object(llm, "check_grounding", verify_answer), \
                 patch.object(retriever, "split_question", plan):
                items = await run_questions(args.limit, None if args.intent == "all" else args.intent, full_evidence=True)
        finally:
            await engine.dispose()
        for item in items:
            if "asker" in item:
                item["today"] = BUSINESS_DATE[item["project"]].isoformat()
        targets = [item for item in items if "skipped" not in item and item["outcome"] != "접근 거부"]
        await judge_all(targets, JUDGE_PROMPT, Judgement,
                        ("question", "asker", "today", "gold", "answer", "evidence", "cited_evidence", "virtual_data"))
        calls = {name: client.calls for name, client in clients.items()}
        calls["split"] = split_calls
        all_calls = [call for stage_calls in calls.values() for call in stage_calls]
        usage = usage_metrics(all_calls, prices)
        count = sum("skipped" not in item for item in items)
        usage["cost_per_1000_usd"] = usage["cost_usd"] * 1000 / count if usage["cost_usd"] is not None and count else None
    (args.out / "chatbot_results.json").write_text(json.dumps(items, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (args.out / "chatbot_report.md").write_text(report(items), encoding="utf-8")
    (args.out / "composition.json").write_text(json.dumps({"route": args.route, "route_fallback": args.route_fallback,
        "split": args.split, "answer": args.answer, "verify": args.verify, "rewrite_and_other": "gpt-6-luna",
        "service_usage": usage, "stage_usage": {name: usage_metrics(stage_calls, prices) for name, stage_calls in calls.items()},
        "calls": calls}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
