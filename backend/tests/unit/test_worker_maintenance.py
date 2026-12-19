"""Celery Beat 정리 작업 (app/worker/tasks/maintenance.py)."""

import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis
import pytest

from app.core.document_workflow import IMPACT_TASK, SUMMARY_TASK
from app.storage.local import LocalStorage
from app.worker.celery_app import celery_app
from app.worker.tasks import documents as doc_tasks
from app.worker.tasks import maintenance as tasks

COMPANY = "company_7"


@pytest.fixture
def env(tmp_path, monkeypatch):
    storage = LocalStorage(tmp_path)
    redis = fakeredis.FakeRedis(decode_responses=True)
    for module in (doc_tasks, tasks):
        monkeypatch.setattr(module, "get_sync_redis", lambda: redis)
    monkeypatch.setattr(tasks, "get_storage", lambda: storage)
    monkeypatch.setattr(doc_tasks, "get_storage", lambda: storage)
    monkeypatch.setattr(doc_tasks.settings, "PII_MASK_KEY", "test-only-fixed-key")
    monkeypatch.setattr(tasks, "company_ids", lambda: [7])

    async def cleanup_registered(storage, redis, keys):
        async def scalars(statement):
            return tasks.referenced_keys(keys)

        db = SimpleNamespace(scalars=scalars)
        return await tasks.cleanup_registered_uploads(db, storage, redis, keys)

    monkeypatch.setattr(tasks, "_cleanup_registered_uploads_async", cleanup_registered)
    monkeypatch.setattr(tasks.doc_repo, "lock_upload_submission", AsyncMock())
    monkeypatch.setattr(tasks.doc_repo, "lock_analysis_submission", AsyncMock())
    return storage, redis, monkeypatch


def analysis(redis, analysis_id, *, minutes_ago, status, impact_placeholder=True, **extra):
    record = {
        "created_at": (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat(),
        "result": {"version_id": analysis_id, "status": status},
        "impact": {"summary": [], "impactTeams": [], "placeholder": impact_placeholder},
        "impact_input": {"owner_team_id": 1, "teams": [{"team_id": 1, "name": "기획"}, {"team_id": 4, "name": "주문"}]},
        **extra,
    }
    redis.set(doc_tasks.analysis_key(analysis_id), json.dumps(record), ex=3600)


def load(redis, analysis_id):
    return json.loads(redis.get(doc_tasks.analysis_key(analysis_id)))


# ---- 멈춘 분석 ----


def test_stuck_analyses_fail_and_fresh_ones_are_left(env):
    _, redis, _ = env
    analysis(redis, 1, minutes_ago=45, status="RUNNING")
    analysis(redis, 2, minutes_ago=5, status="RUNNING")
    analysis(redis, 3, minutes_ago=45, status="COMPLETED", impact_placeholder=False)

    counts = tasks.expire_stuck_analyses.apply().get()

    assert counts == {"analysis_failed": 1, "impact_filled": 0}
    assert load(redis, 1)["result"]["status"] == "FAILED"
    assert load(redis, 1)["result"]["error"] == tasks.STUCK_MESSAGE
    assert load(redis, 2)["result"]["status"] == "RUNNING"
    assert 0 < redis.ttl(doc_tasks.analysis_key(1)) <= 3600  # 만료 시간 유지


def test_stuck_impact_is_marked_failed(env):
    _, redis, _ = env
    analysis(redis, 4, minutes_ago=45, status="COMPLETED")
    analysis(redis, 5, minutes_ago=45, status="COMPLETED", approval_request={"teams": []})

    counts = tasks.expire_stuck_analyses.apply().get()

    assert counts == {"analysis_failed": 0, "impact_filled": 1}
    impact = load(redis, 4)["impact"]
    assert impact["placeholder"] is False and impact["summaryReady"] and impact["teamsReady"]
    assert impact["teamsError"] == "failed"
    assert [(t["name"], t["checked"], t["confidence"]) for t in impact["impactTeams"]] == [("주문", False, None)]
    assert load(redis, 5)["impact"]["placeholder"] is True  # 승인 요청이 끝난 기록은 건드리지 않는다
    assert load(redis, 4)["impact_log"] == {"summary_error": "worker_timeout", "judge_error": "worker_timeout"}


def test_stuck_judgment_keeps_finished_summary(env):
    _, redis, _ = env
    analysis(redis, 6, minutes_ago=45, status="COMPLETED")
    record = load(redis, 6)
    record["impact"] = {"summary": ["요약"], "summaryReady": True, "impactTeams": [], "teamsReady": False,
                        "placeholder": True}
    redis.set(doc_tasks.analysis_key(6), json.dumps(record), ex=3600)

    tasks.expire_stuck_analyses.apply().get()

    impact = load(redis, 6)["impact"]
    assert impact["summary"] == ["요약"] and impact["placeholder"] is False
    assert [t["name"] for t in impact["impactTeams"]] == ["주문"]
    assert load(redis, 6)["impact_log"] == {"judge_error": "worker_timeout"}


def test_retried_judgment_is_timed_from_retry_not_creation(env):
    _, redis, _ = env
    # 분석은 45분 전이지만 판정은 방금 다시 시도했다 → 아직 멈춘 것이 아니다
    analysis(redis, 7, minutes_ago=45, status="COMPLETED")
    record = load(redis, 7)
    record["impact"] = {"summary": ["요약"], "summaryReady": True, "impactTeams": [], "teamsReady": False,
                        "teamsError": None, "placeholder": True}
    record["impact_retried_at"] = datetime.now(UTC).isoformat()
    redis.set(doc_tasks.analysis_key(7), json.dumps(record), ex=3600)

    counts = tasks.expire_stuck_analyses.apply().get()

    assert counts["impact_filled"] == 0
    assert load(redis, 7)["impact"]["placeholder"] is True


# ---- 버려진 업로드 ----


def put(storage, key):
    path = storage.root / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("본문\n", encoding="utf-8")


def register(redis, key, hours_ago):
    redis.zadd(doc_tasks.UPLOAD_REGISTRY, {key: time.time() - hours_ago * 3600})


def test_cleanup_deletes_only_unsubmitted_old_uploads(env):
    storage, redis, monkeypatch = env
    old, submitted, in_use, recent = (f"{COMPANY}/temp/{name}.md" for name in ("old", "sub", "use", "new"))
    for key in (old, submitted, in_use, recent):
        put(storage, key)
    register(redis, old, 72)
    register(redis, submitted, 72)
    register(redis, in_use, 72)
    register(redis, recent, 1)
    redis.set("documents:upload:use", "{}")  # 업로드 기록이 아직 살아 있음
    asked = []
    monkeypatch.setattr(tasks, "referenced_keys", lambda keys: asked.extend(keys) or {submitted})

    counts = tasks.cleanup_abandoned_uploads.apply().get()

    assert counts == {"deleted": 1, "kept_submitted": 1, "kept_in_use": 1}
    assert not storage.exists(old)
    assert storage.exists(submitted) and storage.exists(in_use) and storage.exists(recent)
    assert recent not in asked  # 48시간이 안 된 것은 DB에 묻지도 않는다
    assert set(redis.zrange(doc_tasks.UPLOAD_REGISTRY, 0, -1)) == {in_use, recent}


def test_cleanup_deletes_nothing_when_db_check_fails(env):
    storage, redis, monkeypatch = env
    key = f"{COMPANY}/temp/old.md"
    put(storage, key)
    register(redis, key, 72)

    def db_down(keys):
        raise ConnectionError("db down")

    monkeypatch.setattr(tasks, "referenced_keys", db_down)
    with pytest.raises(ConnectionError):
        tasks.cleanup_abandoned_uploads.apply().get()
    assert storage.exists(key)
    assert redis.zscore(doc_tasks.UPLOAD_REGISTRY, key) is not None


def test_cleanup_discovers_unregistered_uploads_and_waits_for_grace_period(env):
    storage, redis, monkeypatch = env
    orphan, submitted = (f"{COMPANY}/temp/{value * 32}.md" for value in ("a", "b"))
    unknown = f"{COMPANY}/temp/manual.md"
    for key in (orphan, submitted, unknown):
        put(storage, key)
    monkeypatch.setattr(tasks, "referenced_keys", lambda keys: {submitted} & set(keys))

    tasks.cleanup_abandoned_uploads()

    assert storage.exists(orphan)
    assert redis.zscore(doc_tasks.UPLOAD_REGISTRY, orphan) is not None
    assert redis.zscore(doc_tasks.UPLOAD_REGISTRY, submitted) is None
    assert redis.zscore(doc_tasks.UPLOAD_REGISTRY, unknown) is None
    register(redis, orphan, 49)

    assert tasks.cleanup_abandoned_uploads()["deleted"] == 1
    assert not storage.exists(orphan)
    assert storage.exists(submitted) and storage.exists(unknown)
    tasks.doc_repo.lock_upload_submission.assert_awaited_once()
    assert tasks.doc_repo.lock_upload_submission.call_args.args[1] == "a" * 32


def test_prepare_upload_registers_upload_once(env):
    storage, redis, _ = env
    key = f"{COMPANY}/temp/a.md"
    put(storage, key)
    doc_tasks.prepare_upload.apply(args=[key]).get()
    first = redis.zscore(doc_tasks.UPLOAD_REGISTRY, key)
    doc_tasks.prepare_upload.apply(args=[key]).get()
    assert first is not None and redis.zscore(doc_tasks.UPLOAD_REGISTRY, key) == first


def test_beat_schedule_and_queue():
    schedule = celery_app.conf.beat_schedule
    names = {
        "maintenance.expire_stuck_analyses", "maintenance.cleanup_abandoned_uploads",
        "maintenance.cleanup_stale_parsed_cache", "documents.embed_missing",
        "notifications.send_due_reminders", "maintenance.cleanup_deleted_documents",
        "maintenance.cleanup_retained_analyses", "maintenance.reconcile_promotions",
    }
    assert {entry["task"] for entry in schedule.values()} == names
    for name in names - {"documents.embed_missing"}:
        assert celery_app.amqp.router.route({}, name)["queue"].name == "default"
    for name in ("documents.embed_missing", "documents.embed_version"):
        assert celery_app.amqp.router.route({}, name)["queue"].name == "embedding"


# ---- 지난 파싱 캐시 ----


def test_parsed_cache_is_registered_and_stale_signatures_are_deleted(env):
    from app.worker import parsed_cache

    storage, redis, monkeypatch = env
    key = f"{COMPANY}/temp/a.md"
    (storage.root / key).parent.mkdir(parents=True)
    (storage.root / key).write_text("제목\n====\n\n본문", encoding="utf-8")
    parsed_cache.get_prepared(storage, parsed_cache.SourceFile(key), submitted=True, redis=redis)
    [(fresh, fresh_sig)] = redis.hgetall(tasks.PARSED_CACHE_REGISTRY).items()

    stale = f"{COMPANY}/parsed/{'0' * 64}/deadbeefdeadbeef.json"
    (storage.root / stale).parent.mkdir(parents=True)
    (storage.root / stale).write_text("{}", encoding="utf-8")
    redis.hset(tasks.PARSED_CACHE_REGISTRY, stale, "deadbeefdeadbeef")
    monkeypatch.setattr(tasks, "current_signature_ids", lambda: {fresh_sig})

    assert tasks.cleanup_stale_parsed_cache() == {"deleted": 1, "kept": 1}
    assert storage.exists(fresh) and not storage.exists(stale)
    assert set(redis.hkeys(tasks.PARSED_CACHE_REGISTRY)) == {fresh}


def test_stale_cache_cleanup_skips_when_current_signature_is_unknown(env):
    _, redis, monkeypatch = env
    redis.hset(tasks.PARSED_CACHE_REGISTRY, f"{COMPANY}/parsed/x/old.json", "old")
    monkeypatch.setattr(tasks, "current_signature_ids", lambda: None)

    assert tasks.cleanup_stale_parsed_cache()["skipped"] is True
    assert redis.hlen(tasks.PARSED_CACHE_REGISTRY) == 1


def test_cleanup_finds_unregistered_cache_and_preserves_current_signatures(env):
    storage, redis, monkeypatch = env
    old = f"{COMPANY}/parsed/{'a' * 64}/{'b' * 16}.json"
    current = f"shared/parsed/{'a' * 64}/{'c' * 16}.json"
    unrelated = f"{COMPANY}/parsed/{'a' * 64}/note.txt"
    for key in (old, current, unrelated):
        put(storage, key)
    monkeypatch.setattr(tasks, "current_signature_ids", lambda: {"c" * 16})

    assert tasks.cleanup_stale_parsed_cache() == {"deleted": 1, "kept": 1}
    assert not storage.exists(old)
    assert storage.exists(current) and storage.exists(unrelated)
    assert redis.hget(tasks.PARSED_CACHE_REGISTRY, current) == "c" * 16


@pytest.mark.asyncio
@pytest.mark.parametrize("status, snapshot, age, active, expected", [
    ("PENDING", True, 72, False, None),
    ("APPROVED", True, 72, False, "settled"),
    ("REJECTED", True, 72, False, "settled"),
    ("CANCELED", True, 72, False, "settled"),
    ("APPROVED", False, 72, False, None),
    (None, False, 72, False, "orphan"),
    (None, False, 12, False, None),
    (None, False, 72, True, None),
])
async def test_retained_analysis_ttl(env, status, snapshot, age, active, expected):
    _, redis, monkeypatch = env
    analysis(redis, 70, minutes_ago=age * 60, status="COMPLETED", approval_request={},
             upload_id="upload70", file_path=f"{COMPANY}/temp/upload70.md")
    key = doc_tasks.analysis_key(70)
    redis.persist(key)
    if active:
        redis.set("documents:upload:upload70", "{}", ex=3600)
    existing = (None, SimpleNamespace(analysis_metadata={"schema_version": 1} if snapshot else None),
                SimpleNamespace(status=status)) if status else None
    monkeypatch.setattr(tasks.doc_repo, "get_submission_by_path", AsyncMock(return_value=existing))
    db = SimpleNamespace()

    assert await tasks.expire_retained_analysis(db, redis, key, datetime.now(UTC)) == expected
    if expected is None:
        assert redis.ttl(key) == -1
    else:
        ttl = tasks.RETAINED_ANALYSIS_TTL if expected == "settled" else tasks.ORPHAN_ANALYSIS_TTL
        assert 0 < redis.ttl(key) <= ttl
        assert await tasks.expire_retained_analysis(db, redis, key, datetime.now(UTC)) is None
        assert redis.ttl(key) <= ttl
    assert load(redis, 70)["approval_request"] == {}


def test_current_signatures_need_every_parser(monkeypatch):
    from app.worker import parsed_cache

    monkeypatch.setattr(parsed_cache.settings, "PII_MASK_KEY", "k")
    monkeypatch.setattr(parsed_cache.settings, "KORDOC_CLI", None)
    monkeypatch.delenv("KORDOC_CLI", raising=False)
    assert parsed_cache.current_signature_ids() is None  # HWP 서명을 모르면 정리하지 않는다


def test_running_analysis_is_judged_from_its_start_time(env):
    _, redis, _ = env
    # 큐에서 오래 기다렸다 방금 시작한 분석은 멈춘 게 아니다
    analysis(redis, 41, minutes_ago=40, status="RUNNING", started_at=time.time() - 60)
    # 시작한 지 작업 시간 제한을 넘겨도 RUNNING이면 워커가 죽은 것
    analysis(redis, 42, minutes_ago=14, status="RUNNING", started_at=time.time() - 13 * 60)

    tasks.expire_stuck_analyses.apply().get()

    assert load(redis, 41)["result"]["status"] == "RUNNING"
    assert load(redis, 42)["result"]["status"] == "FAILED"


def test_queued_impact_gets_own_timeout_and_is_republished(env):
    _, redis, monkeypatch = env
    sent = []
    monkeypatch.setattr(celery_app, "send_task", lambda name, args: sent.append(name))
    analysis(redis, 81, minutes_ago=40, status="COMPLETED", impact_dispatch={}, impact_queued_at=time.time() - 30)
    counts = tasks.expire_stuck_analyses()
    assert counts == {"analysis_failed": 0, "impact_filled": 0}
    assert sent == [SUMMARY_TASK, IMPACT_TASK]
    assert not load(redis, 81)["impact"].get("teamsReady")


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [True, False])
async def test_promotion_recovery_preserves_db_referenced_file(env, committed):
    storage, redis, _ = env
    source, target = f"{COMPANY}/temp/file.txt", f"{COMPANY}/head/file.txt"
    put(storage, source)
    storage.copy(source, target)
    redis.hset(tasks.PROMOTION_REGISTRY, target, source)
    db = SimpleNamespace(scalars=AsyncMock(return_value=[target if committed else source]))
    assert await tasks.reconcile_promotion(db, storage, redis, target, source)
    assert storage.exists(target) is committed
    assert storage.exists(source) is not committed


def test_redis_loss_rediscovers_staged_head_copy(env):
    storage, redis, monkeypatch = env
    source = f"{COMPANY}/temp/{'a' * 32}.txt"
    target = source.replace('/temp/', '/head/', 1)
    put(storage, source)
    storage.copy(source, target)
    monkeypatch.setattr(tasks, "referenced_keys", lambda keys: {source} & set(keys))
    tasks._discover_abandoned_uploads(storage, redis, time.time())
    assert redis.hget(tasks.PROMOTION_REGISTRY, target) == source
