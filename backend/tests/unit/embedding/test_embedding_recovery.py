from fakeredis import FakeRedis

from app.worker.tasks import embedding


def test_recovery_advances_past_cooldowns_and_releases_failed_publication(monkeypatch):
    redis = FakeRedis()
    calls = []

    async def missing(after, specs):
        return [1, 2, 3] if after == 0 else [4]

    def publish(version_id):
        calls.append(version_id)
        if version_id == 2:
            raise ConnectionError("broker unavailable")

    monkeypatch.setattr(embedding, "MISSING_BATCH", 3)
    monkeypatch.setattr(embedding, "get_sync_redis", lambda: redis)
    monkeypatch.setattr(embedding, "model_revision", lambda: "r")
    monkeypatch.setattr(embedding, "_missing_versions", missing)
    monkeypatch.setattr(embedding.embed_version, "delay", publish)
    redis.set("documents:embed_requested:1", 1, ex=60)

    assert embedding.embed_missing() == 1
    assert redis.get(embedding.SCAN_CURSOR) == b"3"
    assert not redis.exists("documents:embed_requested:2")
    assert embedding.embed_missing() == 1
    assert calls == [2, 3, 4]
