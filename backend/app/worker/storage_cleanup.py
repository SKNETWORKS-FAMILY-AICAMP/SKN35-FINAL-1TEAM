"""Storage discovery, reference checks and reconciliation of document files."""

import asyncio
import logging
import re
from pathlib import PurePosixPath

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis_keys import (
    PARSED_CACHE_REGISTRY,
    PROMOTION_REGISTRY,
    UPLOAD_REGISTRY,
    upload_key,
)
from app.documents import repository as doc_repo
from app.storage.base import file_sha256
from app.worker.runtime import create_worker_engine

logger = logging.getLogger(__name__)
CLEANUP_BATCH = 500
UPLOAD_FILENAME = re.compile(r"[0-9a-f]{32}\.[a-z0-9]+")
PARSED_FILENAME = re.compile(r"[0-9a-f]{64}/[0-9a-f]{16}\.json")


async def _referenced_keys_async(keys: list[str]) -> set[str]:
    from app.documents.models import DocumentVersion

    engine = create_worker_engine()
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(select(DocumentVersion.s3_path).where(DocumentVersion.s3_path.in_(keys)))
            return {row[0] for row in rows}
    finally:
        await engine.dispose()


def referenced_keys(keys: list[str]) -> set[str]:
    """DB 버전이 쓰고 있는 저장 키. 워커 프로세스에는 돌고 있는 이벤트 루프가 없어 asyncio.run을 쓸 수 있다."""
    return asyncio.run(_referenced_keys_async(keys))


async def _company_ids_async() -> list[int]:
    from app.organizations.models import Company

    engine = create_worker_engine()
    try:
        async with engine.connect() as conn:
            return list(await conn.scalars(select(Company.company_id)))
    finally:
        await engine.dispose()


def company_ids() -> list[int]:
    return asyncio.run(_company_ids_async())


def discover_abandoned_uploads(storage, redis, now: float, *, company_ids, referenced_keys) -> None:
    """Redis 목록이 유실되어도 예전 파일을 찾는다. 최초 발견일부터 48시간을 다시 센다."""
    for company_id in company_ids():
        prefix = f"company_{company_id}/temp"
        temp_keys = [key for key in storage.list_keys(prefix) if UPLOAD_FILENAME.fullmatch(key.removeprefix(f"{prefix}/"))]
        # Redis가 유실되어도 같은 UUID의 temp/head 사본을 다시 정리 목록에 등록한다.
        head_prefix = f"company_{company_id}/head"
        heads = set(storage.list_keys(head_prefix)) if temp_keys else set()
        for source in temp_keys:
            target = f"{head_prefix}/{PurePosixPath(source).name}"
            if target not in heads or redis.hexists(PROMOTION_REGISTRY, target):
                continue
            try:
                with storage.open(source) as original, storage.open(target) as copied:
                    if file_sha256(original) == file_sha256(copied):
                        redis.hsetnx(PROMOTION_REGISTRY, target, source)
            except OSError:
                logger.warning("승인 파일 복구 목록 확인 실패: %s", target, exc_info=True)
        candidates = [
            key for key in temp_keys if redis.zscore(UPLOAD_REGISTRY, key) is None
        ]
        for start in range(0, len(candidates), CLEANUP_BATCH):
            batch = candidates[start:start + CLEANUP_BATCH]
            referenced = referenced_keys(batch)
            unreferenced = {key: now for key in batch if key not in referenced}
            if unreferenced:
                redis.zadd(UPLOAD_REGISTRY, unreferenced, nx=True)


async def cleanup_registered_uploads(db: AsyncSession, storage, redis, keys: list[str]) -> dict:
    from app.documents.models import DocumentVersion

    counts = {"deleted": 0, "kept_submitted": 0, "kept_in_use": 0}
    # 승인 요청의 중복 업로드 잠금과 같은 잠금을 잡아 DB 저장 직전에 원본을 지우지 않도록 한다.
    for upload_id in sorted({PurePosixPath(key).stem for key in keys}):
        await doc_repo.lock_upload_submission(db, upload_id)
    referenced = set(await db.scalars(select(DocumentVersion.s3_path).where(DocumentVersion.s3_path.in_(keys))))
    for key in keys:
        if key in referenced:
            counts["kept_submitted"] += 1  # 승인 요청된 원본 (DB 버전이 쓴다)
            redis.zrem(UPLOAD_REGISTRY, key)
            continue
        upload_id = PurePosixPath(key).stem  # 저장 이름 = {upload_id}{확장자}
        if redis.exists(upload_key(upload_id)):
            counts["kept_in_use"] += 1  # 업로드 기록이 아직 살아 있다 → 다음 정리 때 다시 본다
            continue
        storage.delete(key)  # 없으면 조용히 넘어간다 (이미 지워졌거나 옮겨짐)
        redis.zrem(UPLOAD_REGISTRY, key)
        counts["deleted"] += 1
    logger.info("버려진 업로드 정리: %s", counts)
    return counts


async def _cleanup_registered_uploads_async(storage, redis, keys: list[str]) -> dict:
    engine = create_worker_engine()
    try:
        async with AsyncSession(engine) as db, db.begin():
            return await cleanup_registered_uploads(db, storage, redis, keys)
    finally:
        await engine.dispose()


async def reconcile_promotion(db, storage, redis, target: str, source: str) -> bool:
    from app.documents.models import DocumentVersion

    await doc_repo.lock_upload_submission(db, PurePosixPath(source).stem)
    if redis.hget(PROMOTION_REGISTRY, target) != source:
        return False
    referenced = set(await db.scalars(select(DocumentVersion.s3_path).where(DocumentVersion.s3_path.in_([source, target]))))
    if target in referenced:
        if source not in referenced:
            storage.delete(source)
    elif source in referenced and not storage.exists(source):
        # 이전 배포에서 이동 도중 종료된 원본을 보존한다.
        return False
    else:
        storage.delete(target)
    redis.hdel(PROMOTION_REGISTRY, target)
    return True


def cleanup_parsed_cache(storage, redis, current: set[str], company_ids: list[int]) -> dict:
    """Discover and remove only cache entries with outdated signatures."""
    counts = {"deleted": 0, "kept": 0}
    owners = [f"company_{company_id}" for company_id in company_ids] + ["shared"]
    for owner in owners:
        prefix = f"{owner}/parsed"
        for key in storage.list_keys(prefix):
            if PARSED_FILENAME.fullmatch(key.removeprefix(f"{prefix}/")):
                redis.hsetnx(PARSED_CACHE_REGISTRY, key, PurePosixPath(key).stem)
    for key, sig in redis.hscan_iter(PARSED_CACHE_REGISTRY, count=500):
        if sig in current:
            counts["kept"] += 1
            continue
        storage.delete(key)  # 없으면 조용히 넘어간다
        redis.hdel(PARSED_CACHE_REGISTRY, key)
        counts["deleted"] += 1
    logger.info("지난 파싱 캐시 정리: %s", counts)
    return counts
