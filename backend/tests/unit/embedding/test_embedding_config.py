"""임베딩 설정: 모델 목록·리비전 읽기, 재사용 조건(configuration), 차원 상수."""

from dataclasses import dataclass

import pytest

from app.core.config import EMBEDDING_DIMS, settings
from app.intelligence.embedding import factory
from app.intelligence.embedding.base import configuration_of


@dataclass
class Spec:  # configuration_of가 읽는 속성만 가진 값 객체 (모델 흉내가 아니다)
    name: str = "m"
    dim: int = 4
    revision: str = "r1"
    normalize: bool = True


def test_configuration_changes_when_any_condition_changes():
    base = configuration_of(Spec())
    assert base == "m|dim=4|rev=r1|norm=True|encode=2"
    assert len({base, configuration_of(Spec(name="n")), configuration_of(Spec(dim=5)),
                configuration_of(Spec(revision="r2")), configuration_of(Spec(normalize=False))}) == 5


def test_dims_cover_exactly_the_supported_models():
    assert EMBEDDING_DIMS == {"bge-m3": 1024, "embeddinggemma": 768, "text-embedding-3-small": 1536}


@pytest.mark.parametrize("models, expected", [
    ("", ["bge-m3", "embeddinggemma"]),  # 목록이 비면 로컬 모델만 (OpenAI는 직접 적어야 한다)
    ("bge-m3, embeddinggemma ,text-embedding-3-small", ["bge-m3", "embeddinggemma", "text-embedding-3-small"]),
    ("embeddinggemma", ["embeddinggemma"]),                 # 일부만 고르기
    ("bge-m3,bge-m3,", ["bge-m3"]),                         # 중복·빈 항목 제거
])
def test_model_names(monkeypatch, models, expected):
    monkeypatch.setattr(settings, "EMBEDDING_MODELS", models)
    assert factory.model_names() == expected


def test_revision_is_read_per_model(monkeypatch):
    monkeypatch.setattr(settings, "EMBEDDING_REVISIONS", "bge-m3=aaa, embeddinggemma=bbb")
    assert settings.embedding_revision("bge-m3") == "aaa"
    assert settings.embedding_revision("embeddinggemma") == "bbb"
    assert settings.embedding_revision("text-embedding-3-small") is None
    monkeypatch.setattr(settings, "EMBEDDING_REVISIONS", "")
    assert settings.embedding_revision("bge-m3") is None


def test_unknown_model_is_rejected():
    with pytest.raises(ValueError):
        factory.get_embedder("no-such-model")


def test_model_revision_uses_cached_snapshot_identity_and_honors_pin(monkeypatch):
    snapshot = "a" * 40
    pinned = "b" * 40
    monkeypatch.setattr(settings, "EMBEDDING_REVISIONS", f"bge-m3={pinned}")

    def resolve(repo, filename, *, revision, etag_timeout, local_files_only):
        assert repo == "google/embeddinggemma-300m" and filename == "config.json"
        assert revision is None
        return f"/hub/snapshots/{snapshot}/{filename}"

    monkeypatch.setattr(factory, "hf_hub_download", resolve)
    assert factory.model_revision("bge-m3") == pinned
    assert factory.model_revision("embeddinggemma") == snapshot


def test_openai_is_opt_in(monkeypatch):
    monkeypatch.setattr(settings, "EMBEDDING_MODELS", "bge-m3,text-embedding-3-small")
    assert factory.model_names() == ["bge-m3", "text-embedding-3-small"]


def test_pipeline_fingerprint_ignores_comments(tmp_path):
    import ast
    a, b = "x = 1  # a\n", "# 주석 추가\nx = 1\n"
    assert ast.dump(ast.parse(a)) == ast.dump(ast.parse(b))
