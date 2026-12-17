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


def _setup_scan(monkeypatch, redis, versions):
    calls = []

    async def missing(after, revision):
        return versions

    monkeypatch.setattr(embedding, "get_sync_redis", lambda: redis)
    monkeypatch.setattr(embedding, "model_revision", lambda: "r")
    monkeypatch.setattr(embedding, "_missing_versions", missing)
    monkeypatch.setattr(embedding.embed_version, "delay", calls.append)
    return calls


def test_recovery_skips_empty_and_repeatedly_failing_versions_until_signature_changes(monkeypatch):
    redis = FakeRedis()
    calls = _setup_scan(monkeypatch, redis, [1, 2, 3, 4])
    now = embedding._signature("r")
    embedding._record_result(redis, 1, now, empty=True)  # 본문 없는 문서
    for _ in range(embedding.MAX_FAILURES):
        embedding._record_failure(redis, 2, now, ValueError("파싱 실패"))
    embedding._record_failure(redis, 3, now, ValueError("한 번 실패"))  # 아직 재시도 대상
    embedding._record_result(redis, 4, "old-signature", empty=True)  # 코드가 바뀌기 전 결과

    assert embedding.embed_missing() == 2
    assert calls == [3, 4]


def test_failure_count_resets_when_signature_changes_and_success_clears_state():
    redis = FakeRedis()
    assert embedding._record_failure(redis, 7, "a", RuntimeError("x")) == 1
    assert embedding._record_failure(redis, 7, "a", RuntimeError("x")) == 2
    assert embedding._record_failure(redis, 7, "b", RuntimeError("x")) == 1
    assert embedding._state(redis, 7)["error"] == "RuntimeError: x"

    embedding._record_result(redis, 7, "b", empty=False)
    assert not redis.exists(embedding.EMBED_STATE.format(7))


def test_embed_version_records_failure_and_reraises(monkeypatch):
    redis = FakeRedis()

    async def broken(version_id):
        raise ValueError("청킹 상한에 분할할 수 없는 문자")

    monkeypatch.setattr(embedding, "get_sync_redis", lambda: redis)
    monkeypatch.setattr(embedding, "model_revision", lambda: "r")
    monkeypatch.setattr(embedding, "_embed_version", broken)

    for _ in range(embedding.MAX_FAILURES):
        try:
            embedding.embed_version(5)
        except ValueError:
            pass
        else:
            raise AssertionError("실패는 그대로 올려야 한다")
    assert embedding._settled(redis, 5, embedding._signature("r"))


def test_missing_original_is_settled_after_first_failure():
    """원본이 저장소에 없으면 다시 해도 같다 → 첫 실패에 바로 자동 재요청을 멈춘다 (코드·모델이 바뀌면 다시 시도)."""
    redis = FakeRedis()
    error = FileNotFoundError("company_1/head/a.xlsx")
    assert embedding._record_failure(redis, 8, "a", error) == embedding.MAX_FAILURES
    assert embedding._settled(redis, 8, "a")
    assert not embedding._settled(redis, 8, "b")
