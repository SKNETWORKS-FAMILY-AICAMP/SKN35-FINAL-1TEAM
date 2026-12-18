"""논리 삭제 후 30일이 지난 문서를 영구 삭제한다."""

import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import PurePosixPath

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import YN
from app.core.redis_keys import (
    ANALYSIS_PREFIX,
    EMBED_STATE,
    PARSED_CACHE_REGISTRY,
    analysis_key,
    upload_key,
)
from app.documents.models import (
    Document,
    DocumentApproval,
    DocumentChunk,
    DocumentVersion,
    VersionTeamImpact,
)
from app.notifications.models import Notification
from app.projects.models import Project
from app.storage import FileStorage
from app.storage.keys import company_key, document_key
from app.worker.parsed_cache import file_sha256
from app.worker.tasks.documents import UPLOAD_REGISTRY

logger = logging.getLogger(__name__)
RETENTION_DAYS = 30
PURGE_BATCH = 100


def _original_keys(
    versions: list[DocumentVersion], company_id: int, storage: FileStorage
) -> set[str]:
    keys = set()
    for version in versions:
        metadata = version.analysis_metadata or {}
        candidates = [version.s3_path, *(metadata.get("rejected_storage_keys") or [])]
        if canceled := metadata.get("canceled_storage_key"):
            source = document_key(
                canceled, company_id, area="temp", legacy_local=storage.name == "local"
            )
            candidates.extend(
                (
                    source,
                    company_key(
                        company_id,
                        "temp",
                        f".{PurePosixPath(source).name}.{version.version_id}.canceled",
                    ),
                )
            )
        keys.update(
            document_key(key, company_id, legacy_local=storage.name == "local")
            for key in candidates
            if key is not None
        )
    return keys


def _legacy_analysis_keys(redis, document_ids: list[int]) -> dict[int, set[str]]:
    # 예전 버전은 analysis_id가 없을 수 있고, 승인 요청 실패 뒤 남은 기록도 DB 버전에 연결되지 않을 수 있다.
    found = {document_id: set() for document_id in document_ids}
    for key in redis.scan_iter(f"{ANALYSIS_PREFIX}:*", count=200):
        raw = redis.get(key)
        if raw is None:
            continue
        try:
            record = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        document_id = record.get("document_id")
        if not document_id and isinstance(record.get("approval_response"), dict):
            document_id = record["approval_response"].get("document_id")
        if not isinstance(document_id, int) or document_id not in found:
            continue
        found[document_id].add(key)
        if upload_id := record.get("upload_id"):
            found[document_id].add(upload_key(upload_id))
    return found


async def _unshared_original_keys(
    db: AsyncSession,
    document_id: int,
    company_id: int,
    keys: set[str],
    storage: FileStorage,
) -> set[str]:
    if not keys:
        return set()
    aliases = keys | {
        f"storage/{key}" for key in keys if key.startswith(("temp/", "head/"))
    }
    referenced = await db.scalars(
        select(DocumentVersion.s3_path).where(
            DocumentVersion.document_id != document_id,
            DocumentVersion.s3_path.in_(aliases),
        )
    )
    # 레거시 로컬 경로는 storage/ 유무와 상관없이 같은 파일을 가리킨다.
    return keys - {
        document_key(key, company_id, legacy_local=storage.name == "local")
        for key in referenced
    }


async def _unshared_cache_keys(
    db: AsyncSession,
    document_id: int,
    company_id: int,
    versions: list[DocumentVersion],
    storage: FileStorage,
) -> set[str]:
    hashes = set()
    for version in versions:
        value = version.file_hash
        if value is None and version.s3_path:
            key = document_key(
                version.s3_path, company_id, legacy_local=storage.name == "local"
            )
            try:
                with storage.open(key) as path:
                    value = file_sha256(path)
            except FileNotFoundError:
                pass
        if value and re.fullmatch(r"[0-9a-f]{64}", value):
            hashes.add(value)
    if not hashes:
        return set()

    # 파싱 캐시는 파일 내용 해시로 공유하므로 같은 바이트의 다른 버전이 남으면 보존한다.
    referenced = (
        await db.execute(
            select(DocumentVersion.file_hash, Project.company_id)
            .join(Document, Document.document_id == DocumentVersion.document_id)
            .join(Project, Project.project_id == Document.project_id)
            .where(
                DocumentVersion.document_id != document_id,
                DocumentVersion.file_hash.in_(hashes),
            )
        )
    ).all()
    company_hashes = {value for value, owner in referenced if owner == company_id}
    keys = {
        key
        for value in hashes - company_hashes
        for key in storage.list_keys(f"company_{company_id}/parsed/{value}")
    }
    if storage.name == "local":
        # 이전 로컬 파싱 캐시는 회사 구분 없이 shared 아래에 저장됐다.
        shared_hashes = {value for value, _ in referenced}
        keys.update(
            key
            for value in hashes - shared_hashes
            for key in storage.list_keys(f"shared/parsed/{value}")
        )
    return keys


async def _purge_document(
    db: AsyncSession,
    document: Document,
    company_id: int,
    storage: FileStorage,
    redis,
    legacy_redis_keys: set[str],
) -> None:
    document_id = document.document_id
    versions = list(
        await db.scalars(
            select(DocumentVersion).where(DocumentVersion.document_id == document_id)
        )
    )
    original_keys = await _unshared_original_keys(
        db,
        document_id,
        company_id,
        _original_keys(versions, company_id, storage),
        storage,
    )
    cache_keys = await _unshared_cache_keys(
        db, document_id, company_id, versions, storage
    )
    redis_keys = legacy_redis_keys | {
        EMBED_STATE.format(version.version_id) for version in versions
    }
    for version in versions:
        if version.analysis_id is not None:
            redis_keys.add(analysis_key(version.analysis_id))
        if upload_id := (version.analysis_metadata or {}).get("upload_id"):
            redis_keys.add(upload_key(upload_id))

    # 외래 키 문제가 있으면 저장소를 건드리기 전에 실패하게 한다. 감사 로그는 FK가 없고 삭제 대상에도 넣지 않는다.
    version_ids = select(DocumentVersion.version_id).where(
        DocumentVersion.document_id == document_id
    )
    approval_ids = select(DocumentApproval.approval_id).where(
        DocumentApproval.version_id.in_(version_ids)
    )
    await db.execute(
        delete(Notification).where(Notification.approval_id.in_(approval_ids))
    )
    await db.execute(
        delete(DocumentApproval).where(DocumentApproval.version_id.in_(version_ids))
    )
    await db.execute(
        delete(VersionTeamImpact).where(VersionTeamImpact.version_id.in_(version_ids))
    )
    await db.execute(
        delete(DocumentChunk).where(DocumentChunk.version_id.in_(version_ids))
    )
    document.head_version_id = None
    await db.flush()
    await db.execute(
        delete(DocumentVersion).where(DocumentVersion.document_id == document_id)
    )
    await db.execute(delete(Document).where(Document.document_id == document_id))

    # DB commit은 파일과 Redis 정리가 끝난 뒤에만 한다. 도중 실패하면 DB에 키가 남고 다음 예약 작업에서 재시도한다.
    # 해시가 없는 레거시 파일은 재시도할 때도 원본에서 해시를 구할 수 있도록 캐시를 먼저 지운다.
    for key in sorted(cache_keys):
        storage.delete(key)
    for key in sorted(original_keys):
        storage.delete(key)
    if redis_keys:
        redis.delete(*redis_keys)
    if original_keys:
        redis.zrem(UPLOAD_REGISTRY, *original_keys)
    if cache_keys:
        redis.hdel(PARSED_CACHE_REGISTRY, *cache_keys)


async def purge_expired_documents(
    db: AsyncSession, storage: FileStorage, redis, *, now: datetime
) -> dict:
    cutoff = now - timedelta(days=RETENTION_DAYS)
    due = (Document.is_deleted == YN.Y, Document.deleted_at <= cutoff)
    counts = {"deleted": 0, "failed": 0}
    after_id = 0
    while True:
        ids = list(
            await db.scalars(
                select(Document.document_id)
                .where(
                    *due,
                    Document.document_id > after_id,
                )
                .order_by(Document.document_id)
                .limit(PURGE_BATCH)
            )
        )
        if not ids:
            return counts
        after_id = ids[-1]
        legacy_keys = _legacy_analysis_keys(redis, ids)
        for document_id in ids:
            try:
                row = (
                    await db.execute(
                        select(Document, Project.company_id)
                        .join(Project, Project.project_id == Document.project_id)
                        .where(Document.document_id == document_id, *due)
                        .with_for_update(of=Document, skip_locked=True)
                    )
                ).one_or_none()
                if row is None:
                    await db.rollback()
                    continue
                await _purge_document(
                    db, *row, storage, redis, legacy_keys[document_id]
                )
                await db.commit()
                counts["deleted"] += 1
            except SoftTimeLimitExceeded:
                await db.rollback()
                raise
            except Exception:
                await db.rollback()
                counts["failed"] += 1
                logger.exception(
                    "문서 영구 삭제 실패 (다음 예약 작업에서 재시도): document_id=%s",
                    document_id,
                )
