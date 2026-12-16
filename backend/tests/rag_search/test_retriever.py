from unittest.mock import AsyncMock, Mock

import pytest

from app.intelligence.retrieval import retriever
from app.intelligence.retrieval.hybrid_search import ChunkHit


@pytest.mark.asyncio
async def test_reranks_all_twenty_rrf_candidates_before_returning_five(monkeypatch):
    hits = [
        ChunkHit(
            chunk_id=rank, document_id=1, version_id=1, document_name="process.pdf",
            chunk_idx=rank, heading="절차", text=f"본문 {rank}", metadata=[],
            similarity=0.5, hybrid_score=1 / (60 + rank),
        )
        for rank in range(1, 21)
    ]
    vector = [0.5]
    monkeypatch.setattr(retriever, "model_revision", lambda: "revision")
    monkeypatch.setattr(retriever, "get_embedder", lambda _: Mock(embed_query=Mock(return_value=vector)))
    search = AsyncMock(return_value=hits)
    score = Mock(return_value=[0.0] * 19 + [1.0])
    monkeypatch.setattr(retriever, "search_chunks", search)
    monkeypatch.setattr(retriever, "score_passages", score)
    db, user = object(), object()

    result = await retriever.retrieve(db, "  질문  ", project_id=4, user=user)

    search.assert_awaited_once_with(
        db, vector, project_id=4, user=user, revision="revision", query_text="질문", limit=20,
    )
    score.assert_called_once_with("질문", [f"절차\n본문 {rank}" for rank in range(1, 21)])
    assert [hit.chunk_id for hit in result] == [20, 1, 2, 3, 4]
    assert result[0].rrf_rank == 20
    assert result[0].hybrid_score == hits[-1].hybrid_score
    assert result[0].rerank_score == 1.0
