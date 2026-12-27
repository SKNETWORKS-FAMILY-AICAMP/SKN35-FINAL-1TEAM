"""챗봇용 하이브리드 검색과 재랭킹."""

from itertools import zip_longest

from sqlalchemy.ext.asyncio import AsyncSession

from app.intelligence.embedding.factory import get_embedder, model_revision
from app.intelligence.retrieval.hybrid_search import (
    ChunkHit,
    search_chunks,
)
from app.intelligence.retrieval.query_planner import split_question
from app.intelligence.retrieval.reranker import rerank_hits
from app.organizations.models import User

RRF_LIMIT = 20
FINAL_LIMIT = 5

_CANDIDATE_LIMITS = {"narrow": 10, "standard": RRF_LIMIT}


async def retrieve(
    db: AsyncSession, question: str, *, project_id: int, user: User, limit: int = FINAL_LIMIT,
    rewritten: bool = False,
) -> list[ChunkHit]:
    """검색 결과가 있는 각 질문의 1순위 근거를 포함하도록 필요하면 결과 수를 늘린다."""
    question = question.strip()
    if not question:
        raise ValueError("하이브리드 검색에는 질문이 필요합니다.")
    if not 0 < limit <= FINAL_LIMIT:
        raise ValueError(f"limit은 1~{FINAL_LIMIT} 사이여야 합니다.")

    revision = model_revision()
    if rewritten:
        return await _retrieve_one(
            db, question, project_id=project_id, user=user, limit=limit, revision=revision,
            candidate_limit=RRF_LIMIT,
        )

    parts = await split_question(question)
    rankings = [await _retrieve_one(db, part.question, project_id=project_id, user=user,
                                    candidate_limit=_CANDIDATE_LIMITS[part.scope],
                                    limit=limit, revision=revision) for part in parts]
    result_limit = max(limit, sum(bool(ranking) for ranking in rankings))
    merged = {}
    for row in zip_longest(*rankings):
        for hit in row:
            if hit is not None:
                merged.setdefault(_content_key(hit), hit)
            if len(merged) == result_limit:
                return list(merged.values())
    return list(merged.values())


async def _retrieve_one(db, question, *, project_id, user, limit, revision, candidate_limit):
    vector = get_embedder(revision).embed_query(question)
    candidates = await search_chunks(
        db, vector, project_id=project_id, user=user, revision=revision, query_text=question,
        limit=candidate_limit,
        per_search_limit=candidate_limit,
    )
    if not candidates:
        return []

    ranked = await rerank_hits(question, candidates)
    unique = {}
    for hit in ranked:
        unique.setdefault(_content_key(hit), hit)
    return list(unique.values())[:limit]


def _content_key(hit) -> tuple[str, str]:
    """같은 문서를 형식만 바꿔 올린 복사본은 근거 한 칸만 쓴다 (다른 문서의 문단이 밀려난다).
    제목의 마지막 두 단계까지 같아야 같은 문단이다: 인터페이스마다 반복되는 같은 표는 남긴다."""
    heading = hit.heading or ""
    body = (hit.text or "").removeprefix(heading)
    return " ".join(" > ".join(heading.split(" > ")[-2:]).split()), " ".join(body.split())
