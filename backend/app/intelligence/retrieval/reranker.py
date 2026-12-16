"""질문과 청크를 함께 입력해 관련도 점수를 계산한다."""

from functools import lru_cache
from pathlib import Path

from huggingface_hub import try_to_load_from_cache

from app.core.config import settings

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
