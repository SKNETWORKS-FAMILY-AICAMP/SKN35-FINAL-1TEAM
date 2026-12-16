"""챗봇용 하이브리드 검색과 재랭킹."""

import asyncio
from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncSession

from app.intelligence.embedding.factory import get_embedder, model_revision
from app.intelligence.retrieval.hybrid_search import (
    ChunkHit,
    search_chunks,
)
from app.intelligence.retrieval.reranker import score_passages
from app.organizations.models import User

RRF_LIMIT = 20
FINAL_LIMIT = 5


async def retrieve(
    db: AsyncSession, question: str, *, project_id: int, user: User, limit: int = FINAL_LIMIT,
) -> list[ChunkHit]:
    question = question.strip()
    if not question:
        raise ValueError("하이브리드 검색에는 질문이 필요합니다.")
    if not 0 < limit <= FINAL_LIMIT:
        raise ValueError(f"limit은 1~{FINAL_LIMIT} 사이여야 합니다.")

    revision = model_revision()
    vector = get_embedder(revision).embed_query(question)
    candidates = await search_chunks(
        db, vector, project_id=project_id, user=user, revision=revision, query_text=question,
        limit=RRF_LIMIT,
    )
    if not candidates:
        return []

    print(f"\n[RRF 후보] {len(candidates)}건")
    for rank, hit in enumerate(candidates, start=1):
        print(f"{rank:>2}위 | 청크 {hit.chunk_id} | {hit.document_name}")

    passages = ["\n".join(filter(None, (hit.heading, hit.text))) for hit in candidates]
    scores = await asyncio.to_thread(score_passages, question, passages)
    scored = zip(range(1, len(candidates) + 1), candidates, scores, strict=True)
    # 점수가 같으면 기존 RRF 순서가 유지된다.
    ranked = sorted(scored, key=lambda candidate: candidate[2], reverse=True)
    return [
        replace(hit, rerank_score=score, rrf_rank=rank)
        for rank, hit, score in ranked[:limit]
    ]
