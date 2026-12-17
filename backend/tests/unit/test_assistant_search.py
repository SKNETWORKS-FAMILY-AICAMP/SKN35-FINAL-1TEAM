"""챗봇 검색: RAG 담당 retrieve()를 그대로 부르는지, 서버 이벤트 루프 밖에서 실행하는지."""

import asyncio
import threading
from types import SimpleNamespace

import pytest

from app.assistant import search
from app.intelligence.retrieval.hybrid_search import ChunkHit


def _hit(chunk_id, score, rank):
    return ChunkHit(
        chunk_id=chunk_id, document_id=1, version_id=2, document_name="문서", chunk_idx=0,
        heading=f"제목{chunk_id}", text=f"본문{chunk_id}", metadata=[], similarity=0.5,
        version_number=3, rerank_score=score, rrf_rank=rank,
    )


@pytest.mark.asyncio
async def test_search_documents_calls_retrieve_off_the_server_loop(monkeypatch):
    server_loop = asyncio.get_running_loop()
    received = {}

    async def retrieve(db, question, *, project_id, user, limit, rewritten):
        received.update(question=question, project_id=project_id, user=user, limit=limit, db=db,
                        thread=threading.get_ident(), loop=asyncio.get_running_loop())
        received["rewritten"] = rewritten
        return [_hit(2, 2.0, 1), _hit(1, 0.1, 3)]

    monkeypatch.setattr(search.retriever, "retrieve", retrieve)
    user = SimpleNamespace(user_id=5, company_id=1)

    hits = await search.search_documents(user, 7, "질문", limit=2, rewritten=True)
    assert received["rewritten"] is True

    # retrieve()가 정한 순서와 점수를 그대로 쓴다
    assert [hit["chunk_id"] for hit in hits] == [2, 1]
    assert hits[0]["rerank_score"] == 2.0 and hits[0]["rrf_rank"] == 1
    assert hits[0]["document_name"] == "문서" and hits[0]["version_number"] == 3 and hits[0]["heading"] == "제목2"
    assert received["question"] == "질문" and received["project_id"] == 7 and received["limit"] == 2
    assert received["user"] is user and received["db"] is not None
    # 서버 이벤트 루프를 막지 않도록 다른 스레드·다른 루프에서 실행한다
    assert received["thread"] != threading.get_ident() and received["loop"] is not server_loop


@pytest.mark.asyncio
async def test_search_documents_returns_empty_list(monkeypatch):
    async def retrieve(db, question, **kwargs):
        return []

    monkeypatch.setattr(search.retriever, "retrieve", retrieve)
    assert await search.search_documents(SimpleNamespace(user_id=5), 7, "질문") == []


@pytest.mark.asyncio
async def test_search_documents_raises_retrieve_errors(monkeypatch):
    async def retrieve(db, question, **kwargs):
        raise ValueError("하이브리드 검색에는 질문이 필요합니다.")

    monkeypatch.setattr(search.retriever, "retrieve", retrieve)
    with pytest.raises(ValueError):
        await search.search_documents(SimpleNamespace(user_id=5), 7, " ")


def test_warm_up_logs_and_survives_failure(monkeypatch, caplog):
    def broken():
        raise RuntimeError("HF 접근 불가")

    monkeypatch.setattr(search, "model_revision", broken)
    search.warm_up()  # 예외가 밖으로 나오지 않는다
    assert "미리 올리지 못했습니다" in caplog.text
