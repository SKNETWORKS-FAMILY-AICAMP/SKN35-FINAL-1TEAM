"""Celery Beat 정리 작업 (app/worker/tasks/maintenance.py)."""

import json
import time
from datetime import UTC, datetime, timedelta

import fakeredis
import pytest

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


def test_stuck_impact_is_filled_with_fallback(env):
    _, redis, _ = env
    analysis(redis, 4, minutes_ago=45, status="COMPLETED")
    analysis(redis, 5, minutes_ago=45, status="COMPLETED", approval_request={"teams": []})

    counts = tasks.expire_stuck_analyses.apply().get()

    assert counts == {"analysis_failed": 0, "impact_filled": 1}
    impact = load(redis, 4)["impact"]
    assert impact["placeholder"] is False and impact["summaryReady"] and impact["teamsReady"]
    assert [(t["name"], t["checked"], t["confidence"]) for t in impact["impactTeams"]] == [("주문", True, "낮음")]
    assert load(redis, 5)["impact"]["placeholder"] is True  # 승인 요청이 끝난 기록은 건드리지 않는다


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
    assert {entry["task"] for entry in schedule.values()} == {
        "maintenance.expire_stuck_analyses", "maintenance.cleanup_abandoned_uploads",
    }
    for name in ("maintenance.expire_stuck_analyses", "maintenance.cleanup_abandoned_uploads"):
        assert celery_app.amqp.router.route({}, name)["queue"].name == "default"
