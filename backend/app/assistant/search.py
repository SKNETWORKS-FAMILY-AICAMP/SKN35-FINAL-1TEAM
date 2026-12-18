from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace

from langsmith import traceable
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.assistant.tracing import search_inputs, search_outputs
from app.core.config import settings
from app.intelligence.embedding.factory import get_embedder, model_revision
from app.intelligence.retrieval import hybrid_search, reranker, retriever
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


# ── 보조 검색 (변경 이력·영향의 주제 문단, 가정형 영향) ──
# retrieve()는 검색어마다 후보 20개를 재랭킹한다(CPU, 1번에 약 2초). 보조 검색은 검색어가 여럿이라
# 후보를 먼저 다 모으고 겹치는 문단을 뺀 뒤 재랭킹을 한 번만 한다 (26.12.18 실측: 가정형 12.8초).
# 질문 나누기 LLM은 쓰지 않는다: 검색어를 이미 주제어로 나눠 넘긴다.
POOL_PER_QUERY = 6  # 검색어마다 RRF 상위 후보 수


async def _candidates_in_own_loop(
    user: User, project_id: int, queries: list[str], per_query: int
) -> list[ChunkHit]:
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    revision = model_revision()
    embedder = get_embedder(revision)
    seen: dict[int, ChunkHit] = {}
    try:
        async with AsyncSession(engine) as db:
            for query in queries:
                found = await hybrid_search.search_chunks(  # 권한(멤버·팀 내부)은 이 쿼리 안에서 거른다
                    db, embedder.embed_query(query), project_id=project_id, user=user,
                    revision=revision, query_text=query, limit=per_query, per_search_limit=per_query,
                )
                for rank, hit in enumerate(found, 1):
                    seen.setdefault(hit.chunk_id, replace(hit, rrf_rank=rank))
    finally:
        await engine.dispose()
    return list(seen.values())


async def gather_candidates(
    user: User, project_id: int, queries: list[str], *, per_query: int = POOL_PER_QUERY
) -> list[dict]:
    """검색어마다 하이브리드 검색 상위 per_query개를 모아 겹치는 문단을 뺀다. 재랭킹 전이라 점수는 없다."""
    queries = [query.strip() for query in queries if query and query.strip()]
    if not queries:
        return []
    hits = await asyncio.to_thread(
        lambda: asyncio.run(_candidates_in_own_loop(user, project_id, queries, per_query))
    )
    return [_to_dict(hit) for hit in hits]


@traceable(run_type="retriever", name="rerank_pooled", process_outputs=search_outputs)
async def rerank(question: str, hits: list[dict]) -> list[dict]:
    """모은 후보를 질문 하나로 한 번에 재랭킹한다. 점수 높은 순."""
    if not hits:
        return []
    passages = ["\n".join(filter(None, (hit.get("heading"), hit["text"]))) for hit in hits]
    scores = await asyncio.to_thread(reranker.score_passages, question, passages)
    scored = [{**hit, "rerank_score": float(score)} for hit, score in zip(hits, scores, strict=True)]
    return sorted(scored, key=lambda hit: hit["rerank_score"], reverse=True)
