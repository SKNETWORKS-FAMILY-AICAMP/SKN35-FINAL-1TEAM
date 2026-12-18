"""실제 DB FK와 로컬·S3 모의 저장소로 문서 영구 삭제를 검증한다."""

import io
import json
from datetime import UTC, datetime, timedelta

import fakeredis
import pytest
from sqlalchemy import select
from test_submission_approval import env as submission_env

from app.audit import service as audit_service
from app.audit.models import AuditLog
from app.core.enums import (
    YN,
    ApprovalStatus,
    AuditAction,
    AuditChannel,
    NotificationType,
)
from app.core.redis_keys import (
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
from app.projects.models import ProjectMemberRole
from app.worker.document_purge import purge_expired_documents
from app.worker.tasks.documents import UPLOAD_REGISTRY

NOW = datetime(2026, 12, 18, tzinfo=UTC)
env = submission_env


def seed_document(env, name, *, deleted_at, deleted=YN.Y, file_hash=None):
    document = Document(project_id=1, is_deleted=deleted, deleted_at=deleted_at)
    env.session.add(document)
    env.session.flush()
    key = f"company_1/head/{name}.txt"
    env.storage.save(key, io.BytesIO(name.encode()))
    version = DocumentVersion(
        document_id=document.document_id,
        project_team_id=10,
        name=f"{name}.txt",
        upload_user=102,
        version_number=1,
        s3_path=key,
        file_hash=file_hash,
    )
    env.session.add(version)
    env.session.flush()
    document.head_version_id = version.version_id
    env.session.commit()
    return document, version


@pytest.mark.asyncio
async def test_purge_after_30_days_removes_versions_objects_and_keeps_audit(env):
    old, first = seed_document(
        env, "old", deleted_at=NOW - timedelta(days=30), file_hash="a" * 64
    )
    fresh, fresh_version = seed_document(
        env, "fresh", deleted_at=NOW - timedelta(days=30) + timedelta(seconds=1)
    )
    active, active_version = seed_document(
        env,
        "active",
        deleted_at=NOW - timedelta(days=60),
        deleted=YN.N,
        file_hash="b" * 64,
    )
    legacy, legacy_version = seed_document(env, "legacy", deleted_at=None)
    second_key = "company_1/head/old-v2.txt"
    env.storage.save(second_key, io.BytesIO(b"new"))
    second = DocumentVersion(
        document_id=old.document_id,
        project_team_id=10,
        name="old-v2.txt",
        upload_user=102,
        version_number=2,
        base_version_id=first.version_id,
        s3_path=second_key,
        file_hash="b" * 64,
        analysis_id=1234,
        analysis_metadata={"upload_id": "old-upload"},
    )
    env.session.add(second)
    env.session.flush()
    old.head_version_id = second.version_id
    approval = DocumentApproval(
        version_id=second.version_id,
        from_user_id=102,
        to_user_id=101,
        status=ApprovalStatus.APPROVED,
        decided_at=NOW,
    )
    env.session.add(approval)
    env.session.flush()
    env.session.add_all(
        [
            Notification(
                project_id=1,
                approval_id=approval.approval_id,
                from_user_id=101,
                to_user_id=102,
                title="approved",
                type=NotificationType.APPROVAL_RESULT,
            ),
            DocumentChunk(
                version_id=second.version_id,
                chunk_idx=0,
                text="body",
                embedding=[0.0] * 768,
                text_hash="c" * 64,
                model_revision="revision",
                parser_hash="parser",
                chunker_hash="chunker",
                mask_key_hash="mask",
            ),
            VersionTeamImpact(
                version_id=second.version_id,
                project_team_id=20,
                ai_affected=YN.Y,
                ai_confidence="높음",
                ai_model="model",
                ai_prompt_version="v1",
                ai_prompt_hash="hash",
            ),
            AuditLog(
                company_id=1,
                project_id=1,
                actor_user_id=2,
                actor_name="PL",
                actor_role=ProjectMemberRole.PL,
                action=AuditAction.DELETE,
                channel=AuditChannel.WEB,
                document_id=old.document_id,
                version_id=second.version_id,
                target_name=second.name,
                detail={"version_number": 2},
            ),
        ]
    )
    env.session.commit()

    private_cache = f"company_1/parsed/{'a' * 64}/cache.json"
    shared_cache = f"company_1/parsed/{'b' * 64}/cache.json"
    nearby_key = f"{second_key}.backup"
    for key in (private_cache, shared_cache, nearby_key):
        env.storage.save(key, io.BytesIO(b"cached"))
    if env.storage.name == "s3":
        # 현재 객체가 삭제 마커여도 이전 S3 객체 버전까지 지워야 한다.
        env.storage.client.delete_object(Bucket="test-bucket", Key=second_key)
        env.storage.save(second_key, io.BytesIO(b"new version"))
        env.storage.client.delete_object(Bucket="test-bucket", Key=private_cache)

    redis = fakeredis.FakeRedis(decode_responses=True)
    keys = [
        analysis_key(1234),
        upload_key("old-upload"),
        EMBED_STATE.format(second.version_id),
    ]
    for key in keys:
        redis.set(key, "snapshot")
    redis.set(
        analysis_key(5678),
        json.dumps({"document_id": old.document_id, "upload_id": "legacy-upload"}),
    )
    redis.set(upload_key("legacy-upload"), "snapshot")
    redis.set(analysis_key(9999), json.dumps({"document_id": active.document_id}))
    keys.extend((analysis_key(5678), upload_key("legacy-upload")))
    redis.hset(PARSED_CACHE_REGISTRY, shared_cache, "sig")
    redis.zadd(UPLOAD_REGISTRY, {second_key: 1})
    old_id, version_ids = old.document_id, [first.version_id, second.version_id]
    retained = [
        (doc.document_id, version.s3_path)
        for doc, version in (
            (fresh, fresh_version),
            (active, active_version),
            (legacy, legacy_version),
        )
    ]
    old_keys = [first.s3_path, second_key, private_cache]

    assert await purge_expired_documents(env.db, env.storage, redis, now=NOW) == {
        "deleted": 1,
        "failed": 0,
    }
    assert env.session.get(Document, old_id) is None
    for version_id in version_ids:
        assert env.session.get(DocumentVersion, version_id) is None
    for model in (DocumentApproval, DocumentChunk, VersionTeamImpact, Notification):
        assert env.session.scalars(select(model)).all() == []
    for doc_id, key in retained:
        assert env.session.get(Document, doc_id) is not None and env.storage.exists(key)
    assert all(not env.storage.exists(key) for key in old_keys)
    if env.storage.name == "s3":
        assert all(not env.storage.client.objects.get(key) for key in old_keys)
    assert env.storage.exists(shared_cache) and env.storage.exists(nearby_key)
    assert not redis.exists(*keys) and redis.zscore(UPLOAD_REGISTRY, second_key) is None
    assert redis.exists(analysis_key(9999))
    audit = env.session.scalar(select(AuditLog))
    assert (audit.document_id, audit.version_id, audit.action) == (
        old_id,
        version_ids[-1],
        AuditAction.DELETE,
    )
    items = await audit_service.list_audit_logs(
        env.db, env.user(2), 1, action=AuditAction.DELETE
    )
    assert [(item.action, item.target) for item in items] == [("삭제", "old-v2.txt v2")]
    assert await purge_expired_documents(env.db, env.storage, redis, now=NOW) == {
        "deleted": 0,
        "failed": 0,
    }


@pytest.mark.asyncio
async def test_purge_failure_preserves_db_for_retry_and_continues_other_documents(
    env, monkeypatch
):
    monkeypatch.setattr("app.worker.document_purge.PURGE_BATCH", 1)
    old, version = seed_document(
        env, "failed", deleted_at=NOW - timedelta(days=31), file_hash="a" * 64
    )
    other, other_version = seed_document(
        env, "other", deleted_at=NOW - timedelta(days=31), file_hash="b" * 64
    )
    second_key = "company_1/head/failed-v2.txt"
    env.storage.save(second_key, io.BytesIO(b"second"))
    env.session.add(
        DocumentVersion(
            document_id=old.document_id,
            project_team_id=10,
            name="failed-v2.txt",
            upload_user=102,
            version_number=2,
            base_version_id=version.version_id,
            s3_path=second_key,
            file_hash="a" * 64,
        )
    )
    env.session.commit()
    old_id, other_id = old.document_id, other.document_id
    original_key, other_key = version.s3_path, other_version.s3_path
    delete = env.storage.delete

    def fail_on_second(key):
        if key == original_key:
            raise OSError("storage is temporarily unavailable")
        delete(key)

    redis = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(env.storage, "delete", fail_on_second)
    assert await purge_expired_documents(env.db, env.storage, redis, now=NOW) == {
        "deleted": 1,
        "failed": 1,
    }
    assert env.session.get(Document, old_id) is not None
    assert env.session.get(DocumentVersion, version.version_id).s3_path == original_key
    assert env.storage.exists(original_key) and not env.storage.exists(second_key)
    assert env.session.get(Document, other_id) is None and not env.storage.exists(
        other_key
    )

    monkeypatch.setattr(env.storage, "delete", delete)
    assert await purge_expired_documents(env.db, env.storage, redis, now=NOW) == {
        "deleted": 1,
        "failed": 0,
    }
    assert env.session.get(Document, old_id) is None and not env.storage.exists(
        original_key
    )


@pytest.mark.asyncio
async def test_purge_rejected_and_canceled_files_but_keeps_shared_original(env):
    old, head = seed_document(env, "shared", deleted_at=NOW - timedelta(days=31))
    retained, retained_version = seed_document(
        env, "retained", deleted_at=None, deleted=YN.N
    )
    env.storage.delete(retained_version.s3_path)
    retained_version.s3_path = head.s3_path
    rejected_key = "company_1/temp/.rejected-file.rejected"
    canceled_key = "company_1/temp/canceled.txt"
    rejected = DocumentVersion(
        document_id=old.document_id,
        name="rejected.txt",
        upload_user=102,
        base_version_id=head.version_id,
        analysis_metadata={"rejected_storage_keys": [rejected_key]},
    )
    canceled = DocumentVersion(
        document_id=old.document_id,
        name="canceled.txt",
        upload_user=102,
        base_version_id=head.version_id,
        analysis_metadata={"canceled_storage_key": canceled_key},
    )
    env.session.add_all([rejected, canceled])
    env.session.flush()
    staged = f"company_1/temp/.canceled.txt.{canceled.version_id}.canceled"
    env.session.commit()
    for key in (rejected_key, canceled_key, staged):
        env.storage.save(key, io.BytesIO(b"residual"))
    old_id, retained_id, shared_key = (
        old.document_id,
        retained.document_id,
        head.s3_path,
    )

    redis = fakeredis.FakeRedis(decode_responses=True)
    assert await purge_expired_documents(env.db, env.storage, redis, now=NOW) == {
        "deleted": 1,
        "failed": 0,
    }
    assert env.session.get(Document, old_id) is None
    assert env.session.get(Document, retained_id) is not None and env.storage.exists(
        shared_key
    )
    assert all(
        not env.storage.exists(key) for key in (rejected_key, canceled_key, staged)
    )
