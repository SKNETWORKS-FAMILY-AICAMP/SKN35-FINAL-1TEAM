from functools import cache

from app.core.config import settings
from app.intelligence.embedding.base import Embedder


def get_embedder(name: str | None = None) -> Embedder:
    return _load(name or settings.EMBEDDING_MODEL)


@cache  # 모델 로딩이 무거워 이름별로 한 번만
def _load(name: str) -> Embedder:
    if name == "bge-m3":
        from app.intelligence.embedding.bge_m3 import BgeM3Embedder

        return BgeM3Embedder(settings.EMBEDDING_DEVICE)
    # gemma, openai 분기는 구현체가 생기면 추가
    raise ValueError(f"지원하지 않는 임베딩 모델: {name}")