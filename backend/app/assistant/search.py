"""챗봇 문서 검색: 하이브리드 검색(벡터+BM25) → 재랭킹.

순서는 intelligence.retrieval.retriever.retrieve()와 같다. 다만 API 서버에서 부르므로
CPU를 쓰는 모델 호출(질문 임베딩·재랭킹)은 스레드에서 돌려 이벤트 루프가 막히지 않게 한다.
(retrieve()는 임베딩을 이벤트 루프에서 바로 해서, 첫 호출의 모델 로딩 동안 서버의 다른 요청이 멈춘다)

모델은 API 프로세스에 올라간다 (EmbeddingGemma + KURE 재랭커). warm_up()을 API 시작 때 백그라운드로 부른다.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time

from langsmith import traceable
from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tracing import search_inputs, search_outputs
from app.intelligence.embedding.factory import get_embedder, model_revision
from app.intelligence.retrieval import reranker
from app.intelligence.retrieval.hybrid_search import search_chunks
from app.organizations.models import User

logger = logging.getLogger(__name__)

RRF_LIMIT = 20  # 재랭킹할 후보 수 (retriever.RRF_LIMIT와 같다)
FINAL_LIMIT = 5

_load_lock = threading.Lock()  # 두 요청이 동시에 와도 모델을 한 번만 올린다


def _models(revision: str):
    with _load_lock:
        embedder = get_embedder(revision)
        reranker._load_reranker()
    return embedder


def warm_up() -> None:
    """임베딩 모델과 재랭커를 미리 올린다. 실패해도 첫 질문 때 다시 시도하므로 기록만 남긴다."""
    started = time.perf_counter()
    try:
        _models(model_revision())
    except Exception:
        logger.warning("챗봇 검색 모델을 미리 올리지 못했습니다. 첫 질문 때 다시 시도합니다.", exc_info=True)
        return
    logger.info("챗봇 검색 모델 준비 완료 (%.1f초)", time.perf_counter() - started)


def _embed_query(question: str) -> tuple[str, list[float]]:
    revision = model_revision()
    return revision, _models(revision).embed_query(question)


@traceable(run_type="retriever", name="search_documents", process_inputs=search_inputs, process_outputs=search_outputs)
async def search_documents(
    db: AsyncSession, user: User, project_id: int, question: str, *, limit: int = FINAL_LIMIT
) -> list[dict]:
    """HEAD 청크를 찾아 재랭커 점수 높은 순으로 limit개. 권한(멤버·팀 내부) 조건은 search_chunks에 있다."""
    revision, vector = await asyncio.to_thread(_embed_query, question)
    candidates = await search_chunks(
        db, vector, project_id=project_id, user=user, revision=revision,
        query_text=question, limit=RRF_LIMIT,
    )
    if not candidates:
        return []
    passages = ["\n".join(filter(None, (hit.heading, hit.text))) for hit in candidates]
    scores = await asyncio.to_thread(reranker.score_passages, question, passages)
    ranked = sorted(zip(candidates, scores, strict=True), key=lambda pair: pair[1], reverse=True)
    return [
        {
            "chunk_id": hit.chunk_id,
            "document_id": hit.document_id,
            "version_id": hit.version_id,
            "document_name": hit.document_name,
            "version_number": hit.version_number,
            "heading": hit.heading,
            "text": hit.text,
            "metadata": hit.metadata,
            "similarity": hit.similarity,
            "rerank_score": score,
        }
        for hit, score in ranked[:limit]
    ]
