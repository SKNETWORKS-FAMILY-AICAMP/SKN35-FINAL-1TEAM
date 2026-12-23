"""Build chunks for current HEADs and approved version history."""

import asyncio
import hashlib
import hmac
import logging

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.document_workflow import with_embedding_status
from app.core.enums import YN, ApprovalStatus
from app.core.redis_keys import EMBED_STATE
from app.documents.models import (
    Document,
    DocumentApproval,
    DocumentChunk,
    DocumentVersion,
)
from app.intelligence.embedding.factory import get_embedder, model_revision
from app.pipeline.analyze import (
    chunking_fingerprint,
    parse_stored_document,
    pipeline_fingerprint,
)
from app.pipeline.chunking.chunk import (
    MAX_TOKENS,
    TARGET_TOKENS,
    build_chunks,
    document_input,
)
from app.pipeline.chunking.hashing import embedding_input_hash
from app.projects.models import Project
from app.storage import get_storage
from app.storage.base import file_sha256
from app.worker.celery_app import EMBEDDING_TIME_LIMIT, celery_app
from app.worker.runtime import create_worker_engine, get_sync_redis

logger = logging.getLogger(__name__)
EMBED_BATCH = 16
REUSE_BATCH = 512
MISSING_BATCH = 20
REQUEUE_TTL = 60 * 60
SCAN_CURSOR = "documents:embedding_scan_cursor"
LOCK_NAMESPACE = 47021
# 버전별 적재 결과 (Redis 해시). 청크 행이 없으면 "끝남"을 알 수 없어서, 빈 문서·계속 실패하는 문서가
# embed_missing에 매번 다시 잡혀 한 시간마다 파싱되던 것을 막는다.
# signature가 지금과 같을 때만 유효하다 → 코드·모델·마스킹 키가 바뀌면 자동으로 다시 시도한다.
# 테이블이 아니라 Redis에 두는 이유: 완료 테이블(document_embedding)을 합쳐 없앤 구조를 유지하고, 지워져도 한 번 더 시도할 뿐이다.
STATE_TTL = 30 * 24 * 60 * 60
MAX_FAILURES = 3


def _source_hashes() -> dict[str, str]:
    """청크를 다시 만들어야 하는 조건. 컬럼마다 값 하나씩 담는다."""
    return {
        "parser_hash": pipeline_fingerprint(),
        "chunker_hash": chunking_fingerprint(),
        # 키 원문은 저장하지 않는다
        "mask_key_hash": hmac.new(settings.PII_MASK_KEY.encode(), b"mask-key", hashlib.sha256).hexdigest(),
    }


def _signature(revision: str) -> str:
    """청크를 다시 만들어야 하는 조건 전부 (모델 리비전 + 파서·청킹·마스킹 키 해시)."""
    return ":".join((revision, *_source_hashes().values()))


def _state(redis, version_id: int) -> dict[str, str]:
    raw = redis.hgetall(EMBED_STATE.format(version_id))
    return {
        (k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
        for k, v in raw.items()
    }


def _settled(redis, version_id: int, signature: str) -> bool:
    """지금 서명으로 이미 결론 난 버전: 청크가 0개였거나, MAX_FAILURES번 실패했다. embed_missing이 다시 넣지 않는다."""
    state = _state(redis, version_id)
    if state.get("signature") != signature:
        return False
    return state.get("empty") == "1" or int(state.get("failures") or 0) >= MAX_FAILURES


def _record_result(redis, version_id: int, signature: str, *, empty: bool) -> None:
    key = EMBED_STATE.format(version_id)
    if not empty:
        redis.delete(key)  # 청크 행이 완료 기록이다
        return
    redis.hset(key, mapping={"signature": signature, "empty": 1, "failures": 0, "error": ""})
    redis.expire(key, STATE_TTL)


def _record_failure(redis, version_id: int, signature: str, exc: BaseException) -> int:
    """실패 횟수를 올린다. 원본이 없으면(FileNotFoundError) 다시 해도 같으므로 바로 MAX_FAILURES로 둔다."""
    key = EMBED_STATE.format(version_id)
    state = _state(redis, version_id)
    same = state.get("signature") == signature
    failures = (int(state.get("failures") or 0) if same else 0) + 1
    if isinstance(exc, FileNotFoundError):
        failures = max(failures, MAX_FAILURES)
    redis.hset(key, mapping={
        "signature": signature, "empty": 0, "failures": failures,
        "error": f"{type(exc).__name__}: {exc}"[:300],
    })
    redis.expire(key, STATE_TTL)
    return failures


def _eligible_version():
    # 최신 HEAD와 승인된 이력 모두 적재한다. 빠르게 새 버전이 승인되어도 이전 버전을 놓치지 않는다.
    return and_(Document.is_deleted == YN.N, DocumentVersion.s3_path.is_not(None), or_(
        Document.head_version_id == DocumentVersion.version_id,
        exists().where(DocumentApproval.version_id == DocumentVersion.version_id,
                       DocumentApproval.status == ApprovalStatus.APPROVED),
    ))


def _set_version_status(version, status: str, error: str | None = None) -> None:
    version.analysis_metadata = with_embedding_status(version.analysis_metadata, status, error)


async def _record_version_status(engine, version_id: int, status: str, error: str | None = None) -> None:
    async with AsyncSession(engine) as db, db.begin():
        version = await db.scalar(
            select(DocumentVersion).join(Document, Document.document_id == DocumentVersion.document_id)
            .where(DocumentVersion.version_id == version_id, _eligible_version()).with_for_update(of=Document)
        )
        if version is not None:
            _set_version_status(version, status, error)


async def _embed_version(version_id: int) -> int:
    engine = create_worker_engine()
    try:
        # The connection owns a session advisory lock without an open transaction.
        # Closing it releases the lock, including after worker loss.
        async with engine.connect() as connection:
            connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
            if not await connection.scalar(select(func.pg_try_advisory_lock(LOCK_NAMESPACE, version_id))):
                return 0
            return await _embed_locked(engine, version_id)
    finally:
        await engine.dispose()


async def _embed_locked(engine, version_id: int) -> int:
    async with AsyncSession(engine) as db:
        row = (await db.execute(
            select(DocumentVersion, Project.company_id)
            .join(Document, Document.document_id == DocumentVersion.document_id)
            .join(Project, Project.project_id == Document.project_id)
            .where(DocumentVersion.version_id == version_id, _eligible_version())
        )).one_or_none()
        if row is None:
            return 0
        version, company_id = row
    try:
        revision = model_revision()
        async with AsyncSession(engine) as db:
            indexed = await db.scalar(select(exists().where(_indexed(version_id, revision))))
        if indexed:
            await _record_version_status(engine, version_id, "READY")
            return 0
        await _record_version_status(engine, version_id, "RUNNING")
        with get_storage().open(version.s3_path) as path:
            if version.file_hash and file_sha256(path) != version.file_hash:
                raise ValueError("승인 문서 원본의 해시가 일치하지 않습니다.")
            _, original = parse_stored_document(path, label=version.name, kordoc_cli=settings.KORDOC_CLI)
        embedder = get_embedder(revision)
        limit = min(MAX_TOKENS, embedder.max_input_tokens)
        chunks = build_chunks(
            original, embedder.count_tokens, source_is_original=True,
            mask_key=settings.PII_MASK_KEY, target=min(TARGET_TOKENS, limit), max_tokens=limit,
        )
        embedded = await _store(engine, version_id, company_id, chunks, embedder)
    except Exception as exc:
        try:
            await _record_version_status(engine, version_id, "FAILED", type(exc).__name__)
        except Exception:
            logger.exception("문서 임베딩 상태 저장 실패: version=%s", version_id)
        raise
    # 적재 결과는 DB에 확정했다. Redis의 재요청 제어 기록은 별도로 보존한다.
    try:
        _record_result(get_sync_redis(), version_id, _signature(revision), empty=not chunks)
    except Exception:
        logger.exception("문서 임베딩 재요청 제어 기록 저장 실패: version=%s", version_id)
    return embedded


def _indexed(version_id, revision: str):
    return and_(
        DocumentChunk.version_id == version_id,
        DocumentChunk.model_revision == revision,
        *(getattr(DocumentChunk, name) == value for name, value in _source_hashes().items()),
    )


async def _store(engine, version_id, company_id, chunks, embedder) -> int:
    inputs = {chunk.hash: document_input(chunk.text, chunk.heading) for chunk in chunks}
    if any(embedding_input_hash(value) != key for key, value in inputs.items()):
        raise ValueError("청크 해시와 실제 임베딩 입력이 일치하지 않습니다.")
    hashes = list(inputs)
    vectors = {}
    if hashes:
        async with AsyncSession(engine) as db:
            for start in range(0, len(hashes), REUSE_BATCH):
                # 모델 리비전과 최종 입력 해시가 일치할 때만 재사용한다.
                found = await db.execute(
                    select(DocumentChunk.text_hash, DocumentChunk.embedding)
                    .join(DocumentVersion, DocumentVersion.version_id == DocumentChunk.version_id)
                    .join(Document, Document.document_id == DocumentVersion.document_id)
                    .join(Project, Project.project_id == Document.project_id)
                    .where(
                        Project.company_id == company_id,
                        DocumentChunk.model_revision == embedder.revision,
                        DocumentChunk.text_hash.in_(hashes[start:start + REUSE_BATCH]),
                    )
                    .distinct(DocumentChunk.text_hash)
                    .order_by(DocumentChunk.text_hash, DocumentChunk.chunk_id)
                )
                vectors.update(found.tuples().all())

    missing = [key for key in hashes if key not in vectors]
    for start in range(0, len(missing), EMBED_BATCH):
        batch = missing[start:start + EMBED_BATCH]
        encoded = embedder.embed_documents([inputs[key] for key in batch])
        if any(len(vector) != embedder.dim for vector in encoded):
            raise ValueError("임베딩 벡터 차원이 모델 설정과 다릅니다.")
        vectors.update(zip(batch, encoded, strict=True))

    async with AsyncSession(engine) as db, db.begin():
        eligible = await db.scalar(
            select(DocumentVersion)
            .join(Document, Document.document_id == DocumentVersion.document_id)
            .where(DocumentVersion.version_id == version_id, _eligible_version())
            .with_for_update(of=Document)
        )
        if eligible is None:
            return 0
        await db.execute(delete(DocumentChunk).where(DocumentChunk.version_id == version_id))
        for start in range(0, len(chunks), REUSE_BATCH):
            await db.execute(DocumentChunk.__table__.insert(), [
                {
                    "version_id": version_id, "chunk_idx": chunk.chunk_idx,
                    "heading": chunk.heading,
                    "text": chunk.text, "metadata": [source.to_dict() for source in chunk.sources],
                    "embedding": vectors[chunk.hash], "text_hash": chunk.hash,
                    "model_revision": embedder.revision, **_source_hashes(),
                }
                for chunk in chunks[start:start + REUSE_BATCH]
            ])
        _set_version_status(eligible, "READY" if chunks else "EMPTY")
    return len(missing)


async def _missing_versions(after: int, revision: str) -> list[int]:
    engine = create_worker_engine()
    try:
        async with AsyncSession(engine) as db:
            # shortcut: 청크가 0개인 버전은 매번 다시 파싱된다. 많아지면 완료 기록을 따로 둔다.
            rows = await db.scalars(select(DocumentVersion.version_id).join(
                Document, Document.document_id == DocumentVersion.document_id,
            ).where(
                DocumentVersion.version_id > after, _eligible_version(),
                ~exists().where(_indexed(DocumentVersion.version_id, revision)),
            ).order_by(DocumentVersion.version_id).limit(MISSING_BATCH))
            return list(rows)
    finally:
        await engine.dispose()


@celery_app.task(
    name="documents.embed_version",
    time_limit=EMBEDDING_TIME_LIMIT, soft_time_limit=EMBEDDING_TIME_LIMIT - 60,
)
def embed_version(version_id: int) -> int:
    try:
        return asyncio.run(_embed_version(version_id))
    except Exception as exc:  # 파싱 실패, 원본 없음, 청킹 상한 오류, 시간 초과(SoftTimeLimitExceeded)
        try:
            failures = _record_failure(get_sync_redis(), version_id, _signature(model_revision()), exc)
        except Exception:
            logger.exception("임베딩 실패 기록을 남기지 못했습니다: version=%s", version_id)
        else:
            if isinstance(exc, FileNotFoundError):
                logger.error(
                    "임베딩할 원본이 저장소에 없어 자동 재요청을 멈춥니다. 원본을 복구한 뒤 다시 요청하세요: version=%s",
                    version_id,
                )
            elif failures >= MAX_FAILURES:
                logger.error(
                    "임베딩이 %s번 실패해 자동 재요청을 멈춥니다 (코드·모델이 바뀌면 다시 시도): version=%s",
                    failures, version_id,
                )
        raise


@celery_app.task(name="documents.embed_missing")
def embed_missing() -> int:
    redis = get_sync_redis()
    after = int(redis.get(SCAN_CURSOR) or 0)
    revision = model_revision()
    signature = _signature(revision)
    versions = asyncio.run(_missing_versions(after, revision))
    requested = 0
    for version_id in versions:
        if _settled(redis, version_id, signature):
            continue
        lease = redis.lock(f"documents:embed_requested:{version_id}", timeout=REQUEUE_TTL)
        if not lease.acquire(blocking=False):
            continue
        try:
            embed_version.delay(version_id)
        except SoftTimeLimitExceeded:
            lease.release()
            raise
        except Exception:
            lease.release()
            logger.exception("임베딩 재요청 실패: version=%s", version_id)
        else:
            requested += 1
    # Advance past failures and cooldowns as well as published jobs.
    redis.set(SCAN_CURSOR, versions[-1] if len(versions) == MISSING_BATCH else 0)
    return requested
