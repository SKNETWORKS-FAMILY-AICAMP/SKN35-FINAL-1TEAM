import re
from functools import lru_cache
from pathlib import Path

from huggingface_hub import hf_hub_download
from huggingface_hub.constants import HF_HUB_OFFLINE

from app.core.config import settings
from app.intelligence.embedding.base import Embedder

# 임베딩 모델은 하나만 쓴다. 바꾸면 임베더, core/config.py의 EMBEDDING_DIM, 청크의 문서 접두어를 함께 본다.
CHECKPOINT = "google/embeddinggemma-300m"


def model_revision() -> str:
    revision = settings.EMBEDDING_REVISION or None
    if revision and re.fullmatch(r"[0-9a-f]{40}", revision):
        return revision
    return _resolve_snapshot(revision)


@lru_cache(maxsize=None)
def _resolve_snapshot(revision: str | None) -> str:
    # 프로세스 안에서는 한 번만 조회한다 (작업·스캔마다 HF 네트워크를 부르지 않게). 재시작하면 새로 확인한다.
    config = hf_hub_download(
        CHECKPOINT, "config.json", revision=revision, etag_timeout=5, local_files_only=HF_HUB_OFFLINE,
    )
    return Path(config).parent.name


def get_embedder(revision: str | None = None) -> Embedder:
    return _load_embedder(revision or model_revision())


@lru_cache(maxsize=1)
def _load_embedder(revision: str) -> Embedder:
    from app.intelligence.embedding.gemma import GemmaEmbedder

    return GemmaEmbedder(settings.EMBEDDING_DEVICE or "cpu", revision)
