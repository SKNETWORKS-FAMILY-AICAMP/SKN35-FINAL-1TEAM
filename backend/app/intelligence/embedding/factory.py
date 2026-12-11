import re
from functools import lru_cache
from pathlib import Path

from huggingface_hub import hf_hub_download
from huggingface_hub.constants import HF_HUB_OFFLINE

from app.core.config import EMBEDDING_DIMS, settings
from app.intelligence.embedding.base import Embedder

LOCAL_CHECKPOINTS = {
    "bge-m3": "BAAI/bge-m3",
    "embeddinggemma": "google/embeddinggemma-300m",
}


def model_names() -> list[str]:
    """저장할 모델 목록. EMBEDDING_MODELS(쉼표 구분)가 비면 로컬 모델만.
    OpenAI는 문서가 외부 API로 나가므로 EMBEDDING_MODELS에 직접 적었을 때만 쓴다."""
    names = [n.strip() for n in settings.EMBEDDING_MODELS.split(",") if n.strip()]
    return list(dict.fromkeys(names)) or list(LOCAL_CHECKPOINTS)


def model_revision(name: str) -> str:
    if name == "text-embedding-3-small":
        return settings.embedding_revision(name) or "api"
    if name not in LOCAL_CHECKPOINTS:
        raise ValueError(f"지원하지 않는 임베딩 모델: {name}")
    revision = settings.embedding_revision(name)
    if revision and re.fullmatch(r"[0-9a-f]{40}", revision):
        return revision
    return _resolve_snapshot(name, revision)


@lru_cache(maxsize=None)
def _resolve_snapshot(name: str, revision: str | None) -> str:
    # 프로세스 안에서는 한 번만 조회한다 (작업·스캔마다 HF 네트워크를 부르지 않게). 재시작하면 새로 확인한다.
    config = hf_hub_download(
        LOCAL_CHECKPOINTS[name], "config.json", revision=revision,
        etag_timeout=5, local_files_only=HF_HUB_OFFLINE,
    )
    return Path(config).parent.name


def get_embedder(name: str, revision: str | None = None) -> Embedder:
    return _load_embedder(name, revision or model_revision(name))


@lru_cache(maxsize=len(EMBEDDING_DIMS))
def _load_embedder(name: str, revision: str) -> Embedder:
    device = settings.EMBEDDING_DEVICE or "cpu"
    if name == "bge-m3":
        from app.intelligence.embedding.bge_m3 import BgeM3Embedder

        return BgeM3Embedder(device, revision)
    if name == "embeddinggemma":
        from app.intelligence.embedding.gemma import GemmaEmbedder

        return GemmaEmbedder(device, revision)
    if name == "text-embedding-3-small":
        from app.intelligence.embedding.openai import OpenAIEmbedder

        return OpenAIEmbedder(settings.OPENAI_API_KEY, revision)
    raise ValueError(f"지원하지 않는 임베딩 모델: {name}")
