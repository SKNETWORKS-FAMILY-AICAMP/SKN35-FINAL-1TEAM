"""챗봇 검색: 재랭커 점수순 정렬과 모델 호출을 스레드에서 하는지."""

import threading
from types import SimpleNamespace

import pytest

from app.assistant import search


@pytest.mark.asyncio
async def test_search_documents_ranks_by_rerank_score_off_the_event_loop(monkeypatch):
    main_thread = threading.get_ident()
    threads = {}

    class Embedder:
        def embed_query(self, text):
            threads["embed"] = threading.get_ident()
            return [0.1, 0.2]

    def score_passages(question, passages):
        threads["rerank"] = threading.get_ident()
        return [0.1, 2.0, -1.0]

    candidates = [
        SimpleNamespace(chunk_id=i, document_id=1, version_id=1, document_name="문서", version_number=1,
                        heading=f"제목{i}", text=f"본문{i}", metadata=[], similarity=0.5)
        for i in (1, 2, 3)
    ]
    received = {}

    async def search_chunks(db, vector, **kwargs):
        received.update(vector=vector, **kwargs)
        return candidates

    monkeypatch.setattr(search, "model_revision", lambda: "rev")
    monkeypatch.setattr(search, "get_embedder", lambda revision: Embedder())
    monkeypatch.setattr(search.reranker, "_load_reranker", lambda: None)
    monkeypatch.setattr(search.reranker, "score_passages", score_passages)
    monkeypatch.setattr(search, "search_chunks", search_chunks)

    hits = await search.search_documents(None, SimpleNamespace(), 7, "질문", limit=2)

    assert [hit["chunk_id"] for hit in hits] == [2, 1]
    assert hits[0]["rerank_score"] == 2.0
    assert received["vector"] == [0.1, 0.2] and received["project_id"] == 7 and received["revision"] == "rev"
    assert received["query_text"] == "질문" and received["limit"] == search.RRF_LIMIT
    assert threads["embed"] != main_thread and threads["rerank"] != main_thread


def test_warm_up_logs_and_survives_failure(monkeypatch, caplog):
    def broken():
        raise RuntimeError("HF 접근 불가")

    monkeypatch.setattr(search, "model_revision", broken)
    search.warm_up()  # 예외가 밖으로 나오지 않는다
    assert "미리 올리지 못했습니다" in caplog.text
