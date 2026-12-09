"""Build model-specific chunks for HEADs and restore sources for indexed approval history."""

import asyncio
import hashlib
import logging
from dataclasses import asdict

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import EMBEDDING_DIMS, settings
from app.core.enums import ApprovalStatus, YN
from app.documents.models import Document, DocumentApproval, DocumentChunk, DocumentEmbedding, DocumentVersion
from app.intelligence.embedding.base import configuration_of, embedding_configuration
from app.intelligence.embedding.factory import get_embedder, model_names, model_revision
from app.pipeline.analyze import parse_stored_document, pipeline_fingerprint
from app.pipeline.chunking.chunk import MAX_TOKENS, MODEL_LIMITS, TARGET_TOKENS, build_chunks
from app.projects.models import Project
from app.storage import get_storage
from app.worker.celery_app import EMBEDDING_TIME_LIMIT, celery_app
from app.worker.tasks.documents import get_sync_redis

logger = logging.getLogger(__name__)
EMBED_BATCH = 16
REUSE_BATCH = 512
MISSING_BATCH = 20
REQUEUE_TTL = 60 * 60
SCAN_CURSOR = "documents:embedding_scan_cursor"
LOCK_NAMESPACE = 47021


def _model_specs() -> dict[str, tuple[str, str]]:
    specs = {}
    for name in model_names():
        try:
            revision = model_revision(name)
            specs[name] = (revision, embedding_configuration(name, EMBEDDING_DIMS[name], revision, True))
        except SoftTimeLimitExceeded:
            raise
        except Exception:
            logger.exception("임베딩 모델 리비전 확인 실패: %s", name)
    return specs


def _pipeline_signature() -> str:
    return hashlib.sha256(
        f"embedding:{pipeline_fingerprint()}:{settings.PII_MASK_KEY}".encode()
    ).hexdigest()


def _eligible_version():
    # Restore source coordinates on historical versions that already had an index.
    return and_(Document.is_deleted == YN.N, or_(
        Document.head_version_id == DocumentVersion.version_id,
        and_(
            exists().where(DocumentApproval.version_id == DocumentVersion.version_id,
                           DocumentApproval.status == ApprovalStatus.APPROVED),
            exists().where(DocumentChunk.version_id == DocumentVersion.version_id),
        ),
    ))


async def _embed_version(version_id: int) -> int:
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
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
    signature = _pipeline_signature()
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
        done = dict((await db.execute(
            select(DocumentEmbedding.model, DocumentEmbedding.configuration).where(
                DocumentEmbedding.version_id == version_id,
                DocumentEmbedding.pipeline_signature == signature,
            )
        )).tuples().all())

    specs = _model_specs()
    failed = set(model_names()) - specs.keys()
    pending = {name: spec for name, spec in specs.items() if done.get(name) != spec[1]}
    embedded = 0
    if pending:
        with get_storage().open(version.s3_path) as path:
            _, original = parse_stored_document(path, label=version.name, kordoc_cli=settings.KORDOC_CLI)
        for name, (revision, config) in pending.items():
            try:
                embedder = get_embedder(name, revision)
                if configuration_of(embedder) != config:
                    raise ValueError("임베더 설정이 요청한 모델 설정과 다릅니다.")
                limit = min(MAX_TOKENS, MODEL_LIMITS[name], embedder.max_input_tokens)
                chunks = build_chunks(
                    original, {name: embedder.count_tokens}, source_is_original=True,
                    mask_key=settings.PII_MASK_KEY, target=min(TARGET_TOKENS, limit), max_tokens=limit,
                )
                embedded += await _store(engine, version_id, company_id, chunks, embedder, config, signature)
            except SoftTimeLimitExceeded:
                raise
            except Exception:
                logger.exception("임베딩 실패: version=%s model=%s", version_id, name)
                failed.add(name)
    if failed:
        raise RuntimeError("임베딩 실패: " + ", ".join(sorted(failed)))
    return embedded


async def _store(engine, version_id, company_id, chunks, embedder, config, signature) -> int:
    model = embedder.name
    keyed = [(chunk, chunk.cache_key(model, config)[2]) for chunk in chunks]
    inputs = {key: chunk.input_for(model) for chunk, key in keyed}
    hashes = list(inputs)
    vectors = {}
    if hashes:
        async with AsyncSession(engine) as db:
            for start in range(0, len(hashes), REUSE_BATCH):
                found = await db.execute(
                    select(DocumentChunk.input_hash, DocumentChunk.embedding)
                    .join(DocumentVersion, DocumentVersion.version_id == DocumentChunk.version_id)
                    .join(Document, Document.document_id == DocumentVersion.document_id)
                    .join(Project, Project.project_id == Document.project_id)
                    .where(
                        Project.company_id == company_id,
                        DocumentChunk.model == model,
                        DocumentChunk.configuration == config,
                        DocumentChunk.input_hash.in_(hashes[start:start + REUSE_BATCH]),
                    )
                    .distinct(DocumentChunk.input_hash)
                    .order_by(DocumentChunk.input_hash, DocumentChunk.chunk_id)
                )
                vectors.update((key, vector) for key, vector in found if len(vector) == embedder.dim)

    missing = [key for key in hashes if key not in vectors]
    for start in range(0, len(missing), EMBED_BATCH):
        batch = missing[start:start + EMBED_BATCH]
        encoded = embedder.embed_documents([inputs[key] for key in batch])
        if any(len(vector) != embedder.dim for vector in encoded):
            raise ValueError("임베딩 벡터 차원이 모델 설정과 다릅니다.")
        vectors.update(zip(batch, encoded, strict=True))

    state = {
        "version_id": version_id, "model": model, "configuration": config,
        "pipeline_signature": signature, "chunk_count": len(keyed),
    }
    async with AsyncSession(engine) as db, db.begin():
        eligible = await db.scalar(
            select(Document.document_id)
            .join(DocumentVersion, DocumentVersion.document_id == Document.document_id)
            .where(DocumentVersion.version_id == version_id, _eligible_version())
            .with_for_update(of=Document)
        )
        if eligible is None:
            return 0
        await db.execute(delete(DocumentChunk).where(
            DocumentChunk.version_id == version_id, DocumentChunk.model == model,
        ))
        for start in range(0, len(keyed), REUSE_BATCH):
            await db.execute(DocumentChunk.__table__.insert(), [
                {
                    "version_id": version_id, "chunk_idx": chunk.chunk_idx, "text": chunk.text,
                    "text_hash": chunk.hash, "sources": [asdict(source) for source in chunk.sources],
                    "model": model, "configuration": config,
                    "input_hash": key, "embedding": vectors[key],
                }
                for chunk, key in keyed[start:start + REUSE_BATCH]
            ])
        await db.execute(insert(DocumentEmbedding).values(**state).on_conflict_do_update(
            index_elements=["version_id", "model"],
            set_={key: state[key] for key in ("configuration", "pipeline_signature", "chunk_count")},
        ))
    return len(missing)


async def _missing_versions(after: int, specs: dict[str, tuple[str, str]]) -> list[int]:
    if not specs:
        return []
    signature = _pipeline_signature()
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            rows = await db.scalars(select(DocumentVersion.version_id).join(
                Document, Document.document_id == DocumentVersion.document_id,
            ).where(
                DocumentVersion.version_id > after, _eligible_version(),
                or_(*(
                    ~exists().where(
                        DocumentEmbedding.version_id == DocumentVersion.version_id,
                        DocumentEmbedding.model == model,
                        DocumentEmbedding.configuration == config,
                        DocumentEmbedding.pipeline_signature == signature,
                    )
                    for model, (_, config) in specs.items()
                )),
            ).order_by(DocumentVersion.version_id).limit(MISSING_BATCH))
            return list(rows)
    finally:
        await engine.dispose()


@celery_app.task(
    name="documents.embed_version",
    time_limit=EMBEDDING_TIME_LIMIT, soft_time_limit=EMBEDDING_TIME_LIMIT - 60,
)
def embed_version(version_id: int) -> int:
    return asyncio.run(_embed_version(version_id))


@celery_app.task(name="documents.embed_missing")
def embed_missing() -> int:
    redis = get_sync_redis()
    after = int(redis.get(SCAN_CURSOR) or 0)
    versions = asyncio.run(_missing_versions(after, _model_specs()))
    requested = 0
    for version_id in versions:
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
