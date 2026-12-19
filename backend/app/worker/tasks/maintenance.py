"""Celery Beat가 정해진 시각에 돌리는 정리 작업 (default 큐). 일정은 celery_app.beat_schedule.

expire_stuck_analyses (5분마다)
    워커가 죽었거나 작업 등록이 유실돼 분석이 PENDING·RUNNING에 오래 머물면 프론트가 끝없이 기다린다.
    대기(PENDING)는 만든 지 STUCK_MINUTES, 실행 중(RUNNING)은 시작한 지 RUNNING_STUCK_MINUTES가 지나면
    FAILED("다시 시도")로, 판정·요약 중 안 채워진 칸은 (만든 지 STUCK_MINUTES 뒤) 대체 결과로 바꾼다
    (판정 → 판정 실패 teamsError="failed", 후보 팀 체크 해제 / 요약 → 빈 요약).
    판정을 다시 시도했으면(impact_retried_at) 만든 시각 대신 그 시각부터 잰다.

cleanup_abandoned_uploads (매일 04:00)
    업로드만 하고 승인 요청하지 않은 원본은 Redis 기록(24시간)이 사라져도 저장소 temp/에 남는다.
    업로드 API가 등록한 정리 목록에서 ABANDON_HOURS가 지난 것 중
    DB 버전이 쓰지 않는 원본만 지운다. 파일 삭제는 되돌릴 수 없어서:
      - 지우기 직전에 DB(document_version.s3_path)를 확인한다. DB를 못 읽으면 아무것도 지우지 않는다.
      - 업로드 기록이 아직 살아 있으면(사용 중) 건너뛴다.
      - 누락된 예전 업로드는 발견 시점부터 유예 기간을 적용해 정리 목록에 등록한다.
    파싱 캐시(parsed/)는 파일 내용 기준이라 다른 업로드·HEAD와 공유될 수 있어 지우지 않는다.

cleanup_stale_parsed_cache (매일 04:30)
    파싱 캐시는 서명(파서 버전·파싱 코드 지문·마스킹 키)이 바뀌면 다시 쓰이지 않는데 기한이 없어 계속 쌓인다.
    정리 목록(documents:parsed_cache, 워커가 캐시를 저장할 때 올림)에서 지금 서명이 아닌 캐시만 지운다.
      - 지금 서명을 하나라도 못 구하면(이 워커에 kordoc·마스킹 키 설정이 없음) 아무것도 지우지 않는다.
      - 지운 캐시가 다시 필요하면 다음 분석 때 한 번 다시 파싱할 뿐이라 되돌릴 일이 없다.
      - 회사별 저장소에서 이전에 목록에 등록되지 않은 캐시도 찾아 같은 규칙으로 정리한다.

cleanup_retained_analyses (매일 05:00)
    승인 대기·레거시 분석은 보존한다. DB에 스냅샷이 있는 승인/반려/취소 기록은 30일 TTL을 적용하고,
    DB에 연결되지 않은 오래된 승인 요청은 24시간 TTL로 정리한다.

cleanup_deleted_documents (매시간 15분)
    HEAD 논리 삭제 후 30일이 지난 문서의 원본과 관련 DB 데이터를 영구 삭제한다. 감사 로그는 유지한다.
    저장소 정리가 실패한 문서는 다음 실행에서 재시도한다.

워커는 평소 DB를 읽지 않는다. 이 작업만 지울지 판단하려고 잠깐 연결하고 끊는다 (작업마다 새 엔진, 연결 풀 없음).
"""

import asyncio
import json
import logging
import time
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.document_workflow import (
    DISPATCH_RETRY_SECONDS,
    IMPACT_RUN_SECONDS,
    QUEUE_WAIT_SECONDS,
    ready_flags,
)
from app.core.enums import AnalysisStatus, ApprovalStatus
from app.core.redis_keys import (
    ANALYSIS_PREFIX,
    PARSED_CACHE_REGISTRY,  # noqa: F401 - 기존 호출 호환
    PROMOTION_REGISTRY,
    UPLOAD_REGISTRY,
    upload_key,
)
from app.documents import repository as doc_repo
from app.storage import get_storage
from app.worker.analysis_state import (
    TEAMS_FAILED,
    dispatch_pending_impact,
    failed_teams,
    fill_impact,
    update_record,
)
from app.worker.celery_app import celery_app
from app.worker.document_purge import purge_expired_documents
from app.worker.parsed_cache import current_signature_ids
from app.worker.runtime import create_worker_engine, get_sync_redis
from app.worker.storage_cleanup import (
    CLEANUP_BATCH,
    _cleanup_registered_uploads_async,
    cleanup_parsed_cache,
    cleanup_registered_uploads,  # noqa: F401 - 기존 호출 호환
    company_ids,
    discover_abandoned_uploads,
    reconcile_promotion,
    referenced_keys,
)

logger = logging.getLogger(__name__)

# 이전 레코드에는 큐 대기와 작업 시작 시각이 없으므로 기존 15분 정책을 유지한다.
STUCK_MINUTES = 15
# 실행 중(RUNNING): 시작 시각(started_at)부터 작업 시간 제한(10분) + 여유. 그 뒤에도 RUNNING이면 워커가 죽은 것
RUNNING_STUCK_MINUTES = 12
STUCK_MESSAGE = "분석이 오래 걸려 중단되었습니다. 다시 시도해 주세요."
ABANDON_HOURS = 48
RETAINED_ANALYSIS_TTL = 30 * 24 * 60 * 60
ORPHAN_ANALYSIS_TTL = 24 * 60 * 60
DOCUMENT_PURGE_LOCK = 47022


def _age_minutes(record: dict, now: datetime) -> float | None:
    try:
        created = datetime.fromisoformat(record["created_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (now - created).total_seconds() / 60


@celery_app.task(name="maintenance.expire_stuck_analyses")
def expire_stuck_analyses(stuck_minutes: int = STUCK_MINUTES, running_stuck_minutes: int = RUNNING_STUCK_MINUTES) -> dict:
    redis = get_sync_redis()
    now = datetime.now(UTC)
    counts = {"analysis_failed": 0, "impact_filled": 0}
    outcome: list[str] = []
    followups: list[str] = []

    def change(record):
        outcome.clear()
        followups.clear()
        age = _age_minutes(record, now)
        if age is None:
            return None
        result = record.get("result", {})
        status = result.get("status")
        started_at = record.get("started_at")
        timestamp = now.timestamp()
        if status in {AnalysisStatus.PENDING, AnalysisStatus.RUNNING}:
            queued_at = record.get("analysis_queued_at")
            if status == AnalysisStatus.RUNNING and isinstance(started_at, int | float):
                stuck = (timestamp - started_at) / 60 >= running_stuck_minutes
            elif queued_at is not None:
                stuck = timestamp - queued_at >= QUEUE_WAIT_SECONDS
                last_dispatch = record.get("analysis_redispatched_at", queued_at)
                if not stuck and timestamp - last_dispatch >= DISPATCH_RETRY_SECONDS:
                    record["analysis_redispatched_at"] = timestamp
                    followups.append("analysis")
                    return record
            else:
                stuck = age >= stuck_minutes
            if stuck:
                record["result"] = {**result, "status": AnalysisStatus.FAILED, "error": STUCK_MESSAGE, "placeholder": False}
                outcome.append("analysis_failed")
                return record
            return None

        impact = record.get("impact", {})
        if status != AnalysisStatus.COMPLETED or not impact.get("placeholder", False) or "approval_request" in record:
            return None
        summary_ready, teams_ready = ready_flags(impact)
        if "impact_dispatch" in record:
            running = record.get("impact_running", {})
            queued_at = record.get("impact_queued_at", timestamp)

            def timed_out(part):
                if part in running:
                    return timestamp - running[part]["started_at"] >= IMPACT_RUN_SECONDS
                return timestamp - queued_at >= QUEUE_WAIT_SECONDS

            summary_failed = not summary_ready and timed_out("summary")
            teams_failed = not teams_ready and timed_out("judge")
            followups.append("impact")
        else:
            if record.get("impact_retried_at"):
                age = _age_minutes({"created_at": record["impact_retried_at"]}, now)
            if age is None or age < stuck_minutes:
                return None
            summary_failed, teams_failed = not summary_ready, not teams_ready
        if not (summary_failed or teams_failed):
            return None
        record["impact"] = fill_impact(
            impact,
            summary=[] if summary_failed else None,
            teams=failed_teams(record.get("impact_input") or {}) if teams_failed else None,
            teams_error=TEAMS_FAILED if teams_failed else None,
        )
        log = record.setdefault("impact_log", {})
        running = record.get("impact_running", {})
        if summary_failed:
            log["summary_error"] = "worker_timeout"
            running.pop("summary", None)
        if teams_failed:
            log["judge_error"] = "worker_timeout"
            running.pop("judge", None)
        outcome.append("impact_filled")
        return record

    for key in redis.scan_iter(f"{ANALYSIS_PREFIX}:*", count=200):
        updated = update_record(redis, key, change)
        if updated is not None and outcome:
            counts[outcome[0]] += 1
        if followups:
            analysis_id = int(key.rsplit(":", 1)[1])
            if followups[0] == "impact":
                dispatch_pending_impact(redis, analysis_id)
            else:
                try:
                    celery_app.send_task("documents.analyze_version", args=[analysis_id])
                except Exception:
                    logger.exception("대기 분석 재등록 실패: %s", analysis_id)
    if any(counts.values()):
        logger.warning("멈춘 분석 정리: %s", counts)
    return counts


def _discover_abandoned_uploads(storage, redis, now: float) -> None:
    discover_abandoned_uploads(storage, redis, now, company_ids=company_ids, referenced_keys=referenced_keys)


@celery_app.task(name="maintenance.cleanup_abandoned_uploads")
def cleanup_abandoned_uploads(abandon_hours: int = ABANDON_HOURS) -> dict:
    redis = get_sync_redis()
    storage = get_storage()
    now = time.time()
    _discover_abandoned_uploads(storage, redis, now)
    cutoff = now - abandon_hours * 3600
    keys = redis.zrangebyscore(UPLOAD_REGISTRY, 0, cutoff, start=0, num=CLEANUP_BATCH)
    if not keys:
        return {"deleted": 0, "kept_submitted": 0, "kept_in_use": 0}
    return asyncio.run(_cleanup_registered_uploads_async(storage, redis, keys))


async def _reconcile_promotions_async() -> int:
    redis, storage = get_sync_redis(), get_storage()
    engine = create_worker_engine()
    count = 0
    try:
        async with AsyncSession(engine) as db:
            for target, source in redis.hscan_iter(PROMOTION_REGISTRY, count=100):
                try:
                    async with db.begin():
                        count += await reconcile_promotion(db, storage, redis, target, source)
                except OSError:
                    logger.exception("승인 파일 정리 재시도 예정: %s", target)
        return count
    finally:
        await engine.dispose()


@celery_app.task(name="maintenance.reconcile_promotions")
def reconcile_promotions() -> int:
    return asyncio.run(_reconcile_promotions_async())


@celery_app.task(name="maintenance.cleanup_stale_parsed_cache")
def cleanup_stale_parsed_cache() -> dict:
    counts = {"deleted": 0, "kept": 0}
    current = current_signature_ids()
    if current is None:
        logger.warning("지금 파싱 캐시 서명을 구하지 못해 정리하지 않습니다 (kordoc·마스킹 키 설정 확인)")
        return {**counts, "skipped": True}
    redis = get_sync_redis()
    storage = get_storage()
    return cleanup_parsed_cache(storage, redis, current, company_ids())



async def expire_retained_analysis(db: AsyncSession, redis, key: str, now: datetime) -> str | None:
    """제출과 같은 DB 잠금으로 승인 요청 저장 도중에 TTL을 바꾸지 않는다."""
    try:
        analysis_id = int(key.rsplit(":", 1)[1])
    except (ValueError, IndexError):
        return None
    await doc_repo.lock_analysis_submission(db, analysis_id)
    raw = redis.get(key)
    if raw is None or redis.ttl(key) != -1:
        return None
    try:
        record = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(record, dict) or "approval_request" not in record:
        return None
    file_path = record.get("file_path")
    if not isinstance(file_path, str):
        return None
    response = record.get("approval_response") or {}
    if not isinstance(response, dict):
        return None
    existing = await doc_repo.get_submission_by_path(
        db, file_path, response.get("version_id"), analysis_id=analysis_id,
    )
    if existing is not None:
        _, version, approval = existing
        # 구버전 분석은 DB에 스냅샷이 없을 수 있으므로 Redis가 유일한 상세 기록이다.
        if approval.status == ApprovalStatus.PENDING or not (version.analysis_metadata or {}).get("schema_version"):
            return None
        ttl, result = RETAINED_ANALYSIS_TTL, "settled"
    else:
        age = _age_minutes(record, now)
        if age is None or age < ABANDON_HOURS * 60:
            return None
        if record.get("upload_id") and redis.exists(upload_key(record["upload_id"])):
            return None
        ttl, result = ORPHAN_ANALYSIS_TTL, "orphan"
    # 이미 부여된 TTL을 예약 실행 때마다 연장하지 않는다.
    return result if redis.expire(key, ttl, nx=True) else None


async def _cleanup_retained_analyses_async() -> dict:
    redis = get_sync_redis()
    engine = create_worker_engine()
    counts = {"settled": 0, "orphan": 0}
    now = datetime.now(UTC)
    try:
        async with engine.connect() as connection, AsyncSession(bind=connection) as db:
            for key in redis.scan_iter(f"{ANALYSIS_PREFIX}:*", count=200):
                if redis.ttl(key) != -1:
                    continue
                async with db.begin():
                    result = await expire_retained_analysis(db, redis, key, now)
                if result is not None:
                    counts[result] += 1
    finally:
        await engine.dispose()
    return counts


@celery_app.task(name="maintenance.cleanup_retained_analyses")
def cleanup_retained_analyses() -> dict:
    counts = asyncio.run(_cleanup_retained_analyses_async())
    logger.info("영속 분석 기록 만료 설정: %s", counts)
    return counts


async def _cleanup_deleted_documents_async() -> dict:
    engine = create_worker_engine()
    try:
        # 예약 작업이 중복 실행되어도 하나만 파일을 정리한다. 연결 종료 시 잠금이 풀린다.
        async with engine.connect() as connection:
            connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
            if not await connection.scalar(select(func.pg_try_advisory_lock(DOCUMENT_PURGE_LOCK, 0))):
                return {"deleted": 0, "failed": 0, "skipped": True}
            async with AsyncSession(engine) as db:
                return await purge_expired_documents(db, get_storage(), get_sync_redis(), now=datetime.now(UTC))
    finally:
        await engine.dispose()


@celery_app.task(name="maintenance.cleanup_deleted_documents")
def cleanup_deleted_documents() -> dict:
    counts = asyncio.run(_cleanup_deleted_documents_async())
    logger.info("30일 경과 논리 삭제 문서 정리: %s", counts)
    return counts
