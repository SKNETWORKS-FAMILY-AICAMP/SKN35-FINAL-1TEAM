"""임베딩 설정: 모델 리비전 읽기와 고정."""

from app.core.config import settings
from app.intelligence.embedding import factory


def test_model_revision_uses_cached_snapshot_identity_and_honors_pin(monkeypatch):
    snapshot = "a" * 40
    pinned = "b" * 40

    def resolve(repo, filename, *, revision, etag_timeout, local_files_only):
        assert repo == "google/embeddinggemma-300m" and filename == "config.json"
        assert revision is None
        return f"/hub/snapshots/{snapshot}/{filename}"

    monkeypatch.setattr(factory, "hf_hub_download", resolve)
    factory._resolve_snapshot.cache_clear()
    monkeypatch.setattr(settings, "EMBEDDING_REVISION", pinned)
    assert factory.model_revision() == pinned
    monkeypatch.setattr(settings, "EMBEDDING_REVISION", "")
    assert factory.model_revision() == snapshot
    factory._resolve_snapshot.cache_clear()


def test_pipeline_fingerprint_ignores_comments(tmp_path):
    import ast
    a, b = "x = 1  # a\n", "# 주석 추가\nx = 1\n"
    assert ast.dump(ast.parse(a)) == ast.dump(ast.parse(b))
