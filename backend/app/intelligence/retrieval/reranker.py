"""질문과 청크를 함께 입력해 관련도 점수를 계산한다."""

import asyncio
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from huggingface_hub import try_to_load_from_cache

from app.core.config import settings
from app.intelligence.retrieval.hybrid_search import ChunkHit

CHECKPOINT = "nlpai-lab/KURE-Reranker-nano"


@lru_cache(maxsize=1)
def _load_reranker():
    from sentence_transformers import CrossEncoder

    cached_weights = try_to_load_from_cache(CHECKPOINT, "model.safetensors")
    model_path = str(Path(cached_weights).parent) if isinstance(cached_weights, str) else CHECKPOINT
    return CrossEncoder(model_path, device=settings.EMBEDDING_DEVICE or "cpu", max_length=1024)


def score_passages(question: str, passages: list[str]) -> list[float]:
    pairs = [(question, passage) for passage in passages]
    scores = _load_reranker().predict(pairs, batch_size=4, show_progress_bar=False)
    return [float(score) for score in scores]


async def rerank_hits(question: str, candidates: list[ChunkHit]) -> list[ChunkHit]:
    """청크를 관련도순으로 정렬하고 기존 RRF 순위를 기록한다."""
    if not candidates:
        return []

    passages = ["\n".join(filter(None, (hit.heading, hit.text))) for hit in candidates]
    scores = await asyncio.to_thread(score_passages, question, passages)
    scored = zip(range(1, len(candidates) + 1), candidates, scores, strict=True)
    # 점수가 같으면 기존 RRF 순서가 유지된다.
    ranked = sorted(scored, key=lambda candidate: candidate[2], reverse=True)
    return [
        replace(hit, rerank_score=score, rrf_rank=rank)
        for rank, hit, score in ranked
    ]
