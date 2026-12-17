from __future__ import annotations

import asyncio
import logging
import time

from langsmith import traceable
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.assistant.tracing import search_inputs, search_outputs
from app.core.config import settings
from app.intelligence.embedding.factory import get_embedder, model_revision
from app.intelligence.retrieval import reranker, retriever
from app.intelligence.retrieval.hybrid_search import ChunkHit
from app.organizations.models import User

logger = logging.getLogger(__name__)

FINAL_LIMIT = retriever.FINAL_LIMIT


def warm_up() -> None:
    """임베딩 모델과 재랭커를 미리 올린다. 실패해도 첫 질문 때 다시 시도하므로 기록만 남긴다."""
    started = time.perf_counter()
    try:
        get_embedder(model_revision())
        reranker._load_reranker()
    except Exception:
        logger.warning(
            "챗봇 검색 모델을 미리 올리지 못했습니다. 첫 질문 때 다시 시도합니다.",
            exc_info=True,
        )
        return
    logger.info("챗봇 검색 모델 준비 완료 (%.1f초)", time.perf_counter() - started)


async def _retrieve_in_own_loop(
    user: User, project_id: int, question: str, limit: int, *, rewritten: bool
) -> list[ChunkHit]:
    """스레드 안의 새 이벤트 루프에서 실행된다. DB 연결은 루프마다 따로여야 해서 이 루프 전용 엔진을 쓴다."""
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            return await retriever.retrieve(
                db, question, project_id=project_id, user=user, limit=limit, rewritten=rewritten
            )
    finally:
        await engine.dispose()


def _to_dict(hit: ChunkHit) -> dict:
    return {
        "chunk_id": hit.chunk_id,
        "document_id": hit.document_id,
        "version_id": hit.version_id,
        "document_name": hit.document_name,
        "version_number": hit.version_number,
        "heading": hit.heading,
        "text": hit.text,
        "metadata": hit.metadata,
        "similarity": hit.similarity,
        "rerank_score": hit.rerank_score,
        "rrf_rank": hit.rrf_rank,
    }


@traceable(
    run_type="retriever",
    name="search_documents",
    process_inputs=search_inputs,
    process_outputs=search_outputs,
)
async def search_documents(
    user: User, project_id: int, question: str, *, limit: int = FINAL_LIMIT, rewritten: bool = False
) -> list[dict]:
    """retrieve() 결과를 순서 그대로 dict로. 권한(멤버·팀 내부) 조건은 retrieve() 안의 search_chunks에 있다."""
    hits = await asyncio.to_thread(
        lambda: asyncio.run(
            _retrieve_in_own_loop(user, project_id, question, limit, rewritten=rewritten)
        )
    )
    return [_to_dict(hit) for hit in hits]
