"""Offline regression checks for evaluator metrics, fixtures and API dispatch."""

from types import SimpleNamespace

import pytest
from compare_llm_models import (
    MODELS,
    AnswerJudgement,
    RecordingClient,
    SplitJudgement,
    evaluate_answer,
    evaluate_grounding,
    evaluate_intent,
    evaluate_split,
    plan_metrics,
    stage_metrics,
    usage_metrics,
    write_report,
)
from model_compare_data import answer_cases, grounding_cases, split_cases
from model_compare_metrics import (
    classification_metrics,
    grounding_metrics,
    retrieval_metrics,
)

from app.assistant.llm import ConditionedAnswerOutput, RouteOutput
from app.intelligence.retrieval.query_planner import SearchQuery


def test_retrieval_scores_distinguish_recall_and_all_evidence():
    result = retrieval_metrics([2, None], [0, 1, 0], 2)
    assert result["hit@5"] == 1
    assert result["recall@5"] == 0.5
    assert result["all_evidence@5"] == 0
    assert result["mrr"] == 0.5
    assert 0 < result["ndcg@5"] < 1
    assert retrieval_metrics([None], [0], 0)["ndcg@5"] is None


def test_primary_and_compound_classification_are_separate():
    result = classification_metrics([{"gold_intents": ["doc_qa", "change_history"],
                                       "prediction": "doc_qa", "represented_intents": ["doc_qa"]}])
    assert result["accuracy_primary"] == 1
    assert result["compound_all_intents"] == 0


def test_grounding_no_decision_is_not_a_correct_negative():
    result = grounding_metrics([{"gold_supported": False, "supported": None},
                                {"gold_supported": False, "supported": False},
                                {"gold_supported": True, "supported": True}])
    assert result["recall"] == 0.5
    assert result["decision_coverage"] == pytest.approx(2 / 3)
    assert result["false_acceptance"] == 0


def test_controlled_fixtures_and_baseline_are_present():
    split = split_cases()
    assert len(split) == 57
    assert len([case for case in split if case["parts"]]) == 12
    assert len(answer_cases()) == 52
    ground = grounding_cases()
    controlled = [case for case in ground if case["source"] == "controlled"]
    assert len(controlled) == 24
    assert {case["gold_supported"] for case in controlled} == {True, False}


def test_plan_metrics_detect_missing_independent_query():
    expected = [{"anchors": ["배송비"], "scope": "narrow"}, {"anchors": ["로그인"], "scope": "narrow"}]
    metrics = plan_metrics([SearchQuery("배송비", "narrow")], expected)
    assert metrics["under_split"] == 1
    assert metrics["anchor_preservation"] == 0.5
    assert metrics["split_exact"] == 0


def test_usage_pricing_never_double_counts_reasoning_or_reuses_responses_price_for_decisions():
    raw = {"input_tokens": 100, "output_tokens": 30, "input_tokens_details": {"cached_tokens": 20},
           "output_tokens_details": {"reasoning_tokens": 15}}
    call = {"model": "gpt-6-luna", "endpoint": "responses", "usage": raw}
    prices = {"gpt-6-luna": {"input": 1, "cached_input": 0.5, "output": 2}}
    metrics = usage_metrics([call], prices)
    assert metrics["cost_usd"] == pytest.approx(150 / 1_000_000)
    assert metrics["reasoning_tokens"] == 15
    assert usage_metrics([{**call, "endpoint": "decisions"}], prices)["cost_usd"] is None


@pytest.mark.asyncio
async def test_medium_intent_calls_requested_model_and_effort():
    requests = []

    async def parse(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(output_parsed=RouteOutput(standalone_question="배송비", intent="doc_qa",
                               document_name=None, period=None, team=None), usage={"input_tokens": 8, "output_tokens": 4})

    client = RecordingClient(SimpleNamespace(responses=SimpleNamespace(parse=parse)))
    result = await evaluate_intent({"question": "배송비", "project": "A", "gold_intents": ["doc_qa"]},
                                   MODELS["sol-medium"], client)
    assert result["prediction"] == "doc_qa"
    assert requests[0]["model"] == "gpt-6.2-sol"
    assert requests[0]["reasoning"] == {"effort": "medium"}
    assert client.calls[0]["usage"]["input_tokens"] == 8


@pytest.mark.asyncio
async def test_decisions_uses_predicate_and_never_fabricates_free_text():
    requests = []

    async def create(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(answers=[SimpleNamespace(name="supported", type="predicate", probability=0.9)], usage=None)

    client = RecordingClient(SimpleNamespace(decisions=SimpleNamespace(create=create)))
    model = MODELS["luna-decisions"]
    case = {"answer": "5회 실패 [1]", "evidence": ["5회 실패"], "common_evidence": "", "question": "로그인"}
    result = await evaluate_grounding(case, model, client)
    assert result["supported"] is True
    assert requests[0]["model"] == "gpt-6-luna"
    assert "reasoning" not in requests[0]
    answer = await evaluate_answer({}, model, client, None, "unused")
    assert answer["status"] == "unsupported"
    split = await evaluate_split({"question": "질문", "parts": None}, model, client, {})
    assert split["status"] == "unsupported"
    assert len(requests) == 1


def test_split_partial_reports_no_retrieval_score():
    result = stage_metrics("split", [{"status": "partial", "seconds": 1.0, "needs_split_correct": 1.0}])
    assert result["needs_split_correct"] == 1
    assert result["retrieval_scored"] == 0
    assert "ndcg@5" not in result


@pytest.mark.asyncio
async def test_split_medium_keeps_scope_and_supports_offline_search_fallback():
    requests = []

    async def create(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(output_text='{"queries":[{"question":"배송비","scope":"narrow"}]}', usage=None)

    async def grade(**kwargs):
        return SimpleNamespace(output_parsed=SplitJudgement(meaning_preserved=True, split_correct=True), usage=None)

    client = RecordingClient(SimpleNamespace(responses=SimpleNamespace(create=create)))
    grader = RecordingClient(SimpleNamespace(responses=SimpleNamespace(parse=grade)))
    case = {"question": "배송비", "parts": [{"anchors": ["배송비"], "scope": "narrow"}]}
    result = await evaluate_split(case, MODELS["terra-medium"], client, {}, "DB unavailable", grader)
    assert result["status"] == "partial"
    assert result["metrics"]["meaning_preserved"] == 1
    assert requests[0]["model"] == "gpt-6.1-terra"
    assert requests[0]["reasoning"] == {"effort": "medium"}


@pytest.mark.asyncio
async def test_answer_uses_frozen_input_and_independent_judge():
    requests = []
    materials = [{"n": 1, "doc": "정책서", "content": "무료배송 70,000원"}]

    async def generate(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(output_parsed=ConditionedAnswerOutput(conditions=[], answer_sentence="무료배송 70,000원",
                               alongside=[], insufficient=False, answer="70,000원입니다 [1]."), usage=None)

    async def grade(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(output_parsed=AnswerJudgement(reason="일치", correctness="correct", faithful=True,
                               citation_supported=True, unsupported=[], relevant=True, complete=True,
                               factual_claims=1, cited_claims=1, citation_required_claims=1), usage=None)

    client = RecordingClient(SimpleNamespace(responses=SimpleNamespace(parse=generate)))
    grader = RecordingClient(SimpleNamespace(responses=SimpleNamespace(parse=grade)))
    case = {"question": "배송비", "gold": "70,000원", "materials": materials,
            "common_evidence": "", "virtual_data": False}
    result = await evaluate_answer(case, MODELS["sol-medium"], client, grader, "gpt-6.1-terra")
    assert result["status"] == "ok"
    assert result["citation_valid"] is True
    assert requests[0]["model"] == "gpt-6.2-sol"
    assert requests[0]["reasoning"] == {"effort": "medium"}
    assert requests[1]["model"] == "gpt-6.1-terra"


def test_report_writes_comparable_columns_without_inventing_unsupported_metrics(tmp_path):
    rows = [{"stage": "answer", "model": "luna-decisions", "status": "unsupported", "repeat": 1,
             "type": "단일", "seconds": 0.0, "calls": [], "judge_calls": []}]
    write_report(tmp_path, rows, {})
    assert (tmp_path / "summary.csv").is_file()
    assert "luna-decisions" in (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "N/A" in (tmp_path / "report.md").read_text(encoding="utf-8")
