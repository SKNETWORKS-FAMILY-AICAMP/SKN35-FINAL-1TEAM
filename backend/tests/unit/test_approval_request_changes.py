import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from app.auth.dependencies import get_current_user
from app.core.enums import YN, ApprovalStatus
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    app_error_handler,
)
from app.db.session import get_db
from app.documents import approval_service, service, storage_service, workflow_state
from app.documents.router import router
from app.storage.local import LocalStorage


@pytest_asyncio.fixture
async def submission(monkeypatch, tmp_path):
    storage = LocalStorage(tmp_path / "storage")
    monkeypatch.setattr(storage_service, "get_storage", lambda: storage)
    monkeypatch.setattr(storage_service.settings, "STORAGE_BACKEND", "local")
    source = storage.root / "company_1/temp/test.txt"
    source.parent.mkdir(parents=True)
    source.write_text("submitted content", encoding="utf-8")
    redis = FakeRedis(decode_responses=True)
    monkeypatch.setattr(workflow_state, "redis_client", redis)
    user = SimpleNamespace(user_id=1, company_id=1)
    record = {
        "user_id": 1,
        "company_id": 1,
        "file_path": "company_1/temp/test.txt",
        "to_user_id": 20,
        "result": {"status": "COMPLETED"},
        "impact": {"impactTeams": []},
        "approval_request": {"teams": [], "excludeReason": "", "summaryOverride": ""},
        "approval_response": {"version_id": 100, "status": "PENDING"},
    }
    await workflow_state.save_analysis(123, record)
    document = SimpleNamespace(
        document_id=10, project_id=1, is_deleted=YN.N, head_version_id=50
    )
    version = SimpleNamespace(
        version_id=100,
        document_id=10,
        analysis_metadata={"parser": None},
        upload_user=10,
        project_team_id=3,
        version_number=None,
        base_version_id=50,
        s3_path="company_1/temp/test.txt",
    )
    approval = SimpleNamespace(
        approval_id=200,
        version_id=100,
        from_user_id=10,
        to_user_id=20,
        status=ApprovalStatus.PENDING,
        decided_at=None,
    )
    for name, value in {
        "get_approval": approval,
        "get_version": version,
        "get_version_for_update": version,
        "get_document_for_update": document,
        "get_approval_for_version": approval,
    }.items():
        monkeypatch.setattr(workflow_state.doc_repo, name, AsyncMock(return_value=value))

    async def member_for_user(db, project_id, user_id):
        return SimpleNamespace(project_member_id=10 if user_id == 1 else 99, is_deleted=YN.N)

    async def company_project(db, project_id, company_id):
        if company_id == 1 and project_id == document.project_id:
            return SimpleNamespace(company_id=1, project_id=project_id)
        return None

    monkeypatch.setattr(workflow_state.project_repo, "get_company_project", company_project)
    monkeypatch.setattr(workflow_state.project_repo, "get_project_member", member_for_user)
    # 승인 요청 알림 닫기는 test_notifications에서 실제 SQL로 검증한다.
    monkeypatch.setattr(
        approval_service.notification_service,
        "close_approval_request",
        AsyncMock(return_value=[]),
    )
    db = SimpleNamespace(flush=AsyncMock(), commit=AsyncMock(), rollback=AsyncMock())
    yield SimpleNamespace(
        redis=redis,
        user=user,
        record=record,
        document=document,
        version=version,
        approval=approval,
        db=db,
        source=source,
        storage=storage,
    )
    await redis.aclose()


@pytest.mark.asyncio
async def test_cancel_is_idempotent_and_preserves_head_and_analysis(submission):
    s = submission
    await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    decided_at = s.approval.decided_at
    await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    assert s.approval.status == ApprovalStatus.CANCELED
    assert s.approval.decided_at == decided_at
    assert decided_at is not None
    assert s.document.head_version_id == 50
    stored = json.loads(await s.redis.get(workflow_state.analysis_key(123)))
    # 상태의 원본은 DB이고 분석 캐시는 변경하지 않는다.
    assert stored["approval_response"]["status"] == "PENDING"
    assert stored["result"] == s.record["result"]
    assert s.version.s3_path is None
    assert not s.source.exists()
    assert list(s.source.parent.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("new_document", [True, False])
async def test_cancel_new_and_updated_document(submission, new_document):
    s = submission
    s.version.base_version_id = None if new_document else 50
    s.document.head_version_id = None if new_document else 50
    head = s.storage.root / "company_1/head/head.txt"
    head.parent.mkdir()
    head.write_text("approved content", encoding="utf-8")
    await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    assert s.approval.status == ApprovalStatus.CANCELED
    assert s.version.s3_path is None
    assert s.document.is_deleted == (YN.Y if new_document else YN.N)
    assert s.document.head_version_id == (None if new_document else 50)
    assert head.read_text(encoding="utf-8") == "approved content"
    assert list(s.source.parent.iterdir()) == []

    # 새 문서는 삭제 표시 이후에도 반복 취소로 파일 정리를 재시도할 수 있다.
    await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    assert s.document.is_deleted == (YN.Y if new_document else YN.N)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["flush", "commit"])
async def test_db_failure_restores_temp_file(submission, failure):
    s = submission
    getattr(s.db, failure).side_effect = RuntimeError("database failure")
    with pytest.raises(RuntimeError, match="database failure"):
        await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    s.db.rollback.assert_awaited_once()
    assert s.source.read_text(encoding="utf-8") == "submitted content"
    assert list(s.source.parent.iterdir()) == [s.source]
    stored = json.loads(await s.redis.get(workflow_state.analysis_key(123)))
    assert stored["approval_response"]["status"] == "PENDING"


@pytest.mark.asyncio
async def test_missing_temp_file_does_not_block_cancellation(submission):
    s = submission
    s.source.unlink()
    await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    assert s.approval.status == ApprovalStatus.CANCELED
    assert s.version.s3_path is None


@pytest.mark.asyncio
@pytest.mark.parametrize("new_document", [True, False])
async def test_file_delete_failure_can_be_retried(
    submission, monkeypatch, new_document
):
    s = submission
    s.version.base_version_id = None if new_document else 50
    s.document.head_version_id = None if new_document else 50
    with monkeypatch.context() as patch:
        patch.setattr(
            s.storage,
            "delete",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                PermissionError("file locked")
            ),
        )
        with pytest.raises(ServiceUnavailableError):
            await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    s.db.commit.assert_awaited_once()
    s.db.rollback.assert_not_awaited()
    assert s.approval.status == ApprovalStatus.CANCELED
    assert s.version.s3_path is None
    assert len(list(s.source.parent.iterdir())) == 1
    await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    assert list(s.source.parent.iterdir()) == []
    stored = json.loads(await s.redis.get(workflow_state.analysis_key(123)))
    assert stored["result"] == s.record["result"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path", ["storage/head/head.txt", "../outside.txt", "storage/temp"]
)
async def test_cannot_delete_outside_temp(submission, path):
    s = submission
    s.version.s3_path = path
    with pytest.raises(AppError):
        await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    s.db.commit.assert_not_awaited()
    assert s.source.exists()


@pytest.mark.asyncio
async def test_pending_head_cannot_be_cancelled(submission):
    s = submission
    s.document.head_version_id = s.version.version_id
    with pytest.raises(ConflictError):
        await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    assert s.source.exists()
    s.db.commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [ApprovalStatus.APPROVED, ApprovalStatus.REJECTED])
async def test_decided_requests_cannot_be_cancelled(submission, status):
    s = submission
    s.approval.status = status
    with pytest.raises(ConflictError):
        await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    s.db.commit.assert_not_awaited()
    s.db.rollback.assert_awaited_once()
    assert s.approval.status == status


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user_id,company_id,error",
    [
        (2, 1, ForbiddenError),
        (1, 2, NotFoundError),
    ],
)
async def test_db_ownership_is_enforced(submission, user_id, company_id, error):
    s = submission
    s.user.user_id, s.user.company_id = user_id, company_id
    with pytest.raises(error):
        await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    s.db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_db_submitter_is_checked(submission):
    s = submission
    s.approval.from_user_id = 99
    with pytest.raises(ForbiddenError):
        await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    s.db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_approval_cannot_be_cancelled(submission, monkeypatch):
    monkeypatch.setattr(
        workflow_state.doc_repo, "get_approval", AsyncMock(return_value=None)
    )
    with pytest.raises(NotFoundError):
        await service.cancel_approval_request(submission.db, submission.approval.approval_id, submission.user)


@pytest.mark.asyncio
async def test_cancellation_does_not_require_redis(submission, monkeypatch):
    s = submission
    monkeypatch.setattr(s.redis, "get", AsyncMock(side_effect=RedisError("unavailable")))
    monkeypatch.setattr(s.redis, "set", AsyncMock(side_effect=RedisError("unavailable")))
    await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    assert s.approval.status == ApprovalStatus.CANCELED
    s.db.rollback.assert_not_awaited()
    await service.cancel_approval_request(s.db, s.approval.approval_id, s.user)
    assert list(s.source.parent.iterdir()) == []
    s.redis.get.assert_not_awaited()
    s.redis.set.assert_not_awaited()


@pytest.fixture
def api(monkeypatch):
    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id=1)
    app.dependency_overrides[get_db] = lambda: object()
    cancel = AsyncMock()
    monkeypatch.setattr(service, "cancel_approval_request", cancel)
    with TestClient(app) as client:
        yield client, cancel, app


def test_api_contract(api):
    client, cancel, _ = api
    response = client.delete("/documents/approval-request/123")
    assert response.status_code == 204
    assert response.content == b""
    assert cancel.await_args.args[1] == 123


def test_update_api_is_available(api):
    client, cancel, app = api
    path = "/documents/approval-request/{approval_id}"
    assert "patch" in app.openapi()["paths"][path]
    assert client.patch("/documents/approval-request/123").status_code == 422
    cancel.assert_not_awaited()


@pytest.mark.parametrize("approval_id", ["0", "-1", "abc"])
def test_invalid_approval_id(api, approval_id):
    client, cancel, _ = api
    assert client.delete(f"/documents/approval-request/{approval_id}").status_code == 422
    cancel.assert_not_awaited()


def test_authentication_required(api):
    client, cancel, app = api
    del app.dependency_overrides[get_current_user]
    assert client.delete("/documents/approval-request/123").status_code == 401
    cancel.assert_not_awaited()
