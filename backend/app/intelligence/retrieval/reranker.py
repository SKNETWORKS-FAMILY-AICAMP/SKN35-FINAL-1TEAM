"""질문과 청크를 함께 입력해 관련도 점수를 계산한다."""

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from huggingface_hub import try_to_load_from_cache

from app.core.config import settings
from app.intelligence.retrieval.hybrid_search import ChunkHit

CHECKPOINT = "nlpai-lab/KURE-Reranker-nano"
# 256으로 줄이면 표 뒤쪽에 있는 정답 문단이 하한 아래로 떨어진다 (26.12.24 실측). 지금 청크는 모두 이 길이 안이다.
MAX_LENGTH = 1024


@lru_cache(maxsize=1)
def _load_reranker():
    from sentence_transformers import CrossEncoder

    cached_weights = try_to_load_from_cache(CHECKPOINT, "model.safetensors")
    model_path = str(Path(cached_weights).parent) if isinstance(cached_weights, str) else CHECKPOINT
    model = CrossEncoder(model_path, device=settings.EMBEDDING_DEVICE or "cpu", max_length=MAX_LENGTH)
    if model.device.type == "cpu":
        model = _quantize(model)
        model.predict([("준비", "준비")], show_progress_bar=False)  # 스레드가 나눠 쓰기 전에 토크나이저 설정을 끝낸다
    return model


def _quantize(model):
    """CPU용 int8 압축. mlp.Wo까지 압축하면 1위 정확도가 떨어져 그 층은 원본으로 둔다 (26.12.24 실측)."""
    import torch
    from torch.ao.quantization import per_channel_dynamic_qconfig, quantize_dynamic

    if torch.backends.quantized.engine == "qnnpack":  # ARM(Mac)은 재보지 않아 원본 모델을 쓴다
        return model
    layers = {
        name: per_channel_dynamic_qconfig
        for name, module in model.named_modules()
        if isinstance(module, torch.nn.Linear) and not name.endswith("mlp.Wo")
    }
    return quantize_dynamic(model, layers, dtype=torch.qint8)


@lru_cache(maxsize=1)
def _cpu_pool() -> ThreadPoolExecutor:
    """문단을 코어마다 하나씩 계산한다. 짧은 문단은 여러 코어로 쪼개는 것보다 빠르다."""
    import torch

    return ThreadPoolExecutor(os.cpu_count() or 1, initializer=torch.set_num_threads, initargs=(1,))


def passage_text(heading: str | None, text: str) -> str:
    """청크 본문은 보통 제목으로 시작한다. 제목을 두 번 넣지 않는다."""
    return text if not heading or text.startswith(heading) else f"{heading}\n{text}"


def score_passages(question: str, passages: list[str]) -> list[float]:
    model = _load_reranker()
    pairs = [(question, passage) for passage in passages]
    if model.device.type != "cpu":
        return [float(score) for score in model.predict(pairs, batch_size=4, show_progress_bar=False)]

    order = sorted(range(len(pairs)), key=lambda index: len(passages[index]), reverse=True)  # 긴 문단부터
    scores = [0.0] * len(pairs)
    results = _cpu_pool().map(lambda index: model.predict([pairs[index]], show_progress_bar=False)[0], order)
    for index, score in zip(order, results, strict=True):
        scores[index] = float(score)
    return scores


async def rerank_hits(question: str, candidates: list[ChunkHit]) -> list[ChunkHit]:
    """청크를 관련도순으로 정렬하고 기존 RRF 순위를 기록한다."""
    if not candidates:
        return []

    passages = [passage_text(hit.heading, hit.text) for hit in candidates]
    scores = await asyncio.to_thread(score_passages, question, passages)
    scored = zip(range(1, len(candidates) + 1), candidates, scores, strict=True)
    # 점수가 같으면 기존 RRF 순서가 유지된다.
    ranked = sorted(scored, key=lambda candidate: candidate[2], reverse=True)
    return [
        replace(hit, rerank_score=score, rrf_rank=rank)
        for rank, hit, score in ranked
    ]
