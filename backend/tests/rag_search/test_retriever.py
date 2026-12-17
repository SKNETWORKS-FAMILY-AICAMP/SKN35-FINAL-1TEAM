from unittest.mock import AsyncMock, Mock

import pytest
from eval_query_strategies import CASES
from regex_split_baseline import split_question as regex_split

from app.intelligence.retrieval import retriever
from app.intelligence.retrieval.hybrid_search import ChunkHit


@pytest.mark.parametrize(("question", "count"), [
    ("재고는 언제 갱신되나요? PG 응답이 없으면 어떻게 하나요?", 2),
    ("재고는 언제 갱신되고, 결제 요청은 언제 보내나요?", 2),
    ("재고는 언제 갱신되나요? 그때도 같은가요?", 1),
    ("결제가 실패했나요? 결제 요청을 다시 해도 되나요?", 1),
    ("ERP에 환불 전표는 언제 보내고, 어느 인터페이스를 쓰나요?", 1),
    ("온실 센서는 언제 교정하나요? 우주복은 어디서 검사하나요?", 2),
    ("온실 센서는 언제 교정하고, 우주복은 어디서 검사하나요?", 2),
    ("온실 센서는 언제 교정하나요? 그 경우 장비는 어디에 두나요?", 1),
])
def test_split_question(question, count):
    assert len(regex_split(question)) == count


@pytest.mark.parametrize("question", [question for question, markers in CASES.values() if len(markers) == 1])
def test_existing_single_questions_are_preserved(question):
    assert regex_split(question) == [question]


@pytest.mark.asyncio
async def test_split_falls_back_on_invalid_model_output(monkeypatch):
    monkeypatch.setattr(retriever.settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(retriever.settings, "LLM_API_KEY", "test")
    classify = AsyncMock(side_effect=ValueError)
    monkeypatch.setattr(retriever, "classify_question", classify)
    assert await retriever.split_question("원문") == [retriever.SearchQuery("원문")]
    classify.assert_awaited_once_with("원문")


@pytest.mark.asyncio
@pytest.mark.parametrize(("scope", "budget"), [("narrow", 10), ("standard", 20), ("broad", 20)])
async def test_reranks_scoped_rrf_candidates_before_returning_five(monkeypatch, scope, budget):
    monkeypatch.setattr(retriever.settings, "LLM_API_KEY", "")
    hits = [
        ChunkHit(
            chunk_id=rank, document_id=1, version_id=1, document_name="process.pdf",
            chunk_idx=rank, heading="절차", text=f"본문 {rank}", metadata=[],
            similarity=0.5, hybrid_score=1 / (60 + rank),
        )
        for rank in range(1, budget + 1)
    ]
    vector = [0.5]
    monkeypatch.setattr(retriever, "model_revision", lambda: "revision")
    monkeypatch.setattr(retriever, "get_embedder", lambda _: Mock(embed_query=Mock(return_value=vector)))
    search = AsyncMock(return_value=hits)
    score = Mock(return_value=[0.0] * (budget - 1) + [1.0])
    monkeypatch.setattr(retriever, "split_question", AsyncMock(return_value=[retriever.SearchQuery("질문", scope)]))
    monkeypatch.setattr(retriever, "search_chunks", search)
    monkeypatch.setattr(retriever, "score_passages", score)
    db, user = object(), object()

    result = await retriever.retrieve(db, "  질문  ", project_id=4, user=user)

    search.assert_awaited_once_with(
        db, vector, project_id=4, user=user, revision="revision", query_text="질문",
        limit=budget, per_search_limit=budget,
    )
    score.assert_called_once_with("질문", [f"절차\n본문 {rank}" for rank in range(1, budget + 1)])
    assert [hit.chunk_id for hit in result] == [budget, 1, 2, 3, 4]
    assert result[0].rrf_rank == budget
    assert result[0].hybrid_score == hits[-1].hybrid_score
    assert result[0].rerank_score == 1.0
