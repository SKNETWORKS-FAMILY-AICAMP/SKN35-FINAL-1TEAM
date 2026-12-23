from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_submission_approval import BODY, analyzed, existing_document
from test_submission_approval import env as submission_env

from app.auth.dependencies import get_current_user
from app.core.enums import YN, ApprovalMode, ApprovalStatus, DocumentGrade
from app.core.exceptions import (
    AppError,
    ForbiddenError,
    NotFoundError,
    app_error_handler,
)
from app.db.session import get_db
from app.documents import service, storage_service, workflow_state
from app.documents.models import DocumentApproval, DocumentVersion
from app.documents.router import router
from app.documents.schemas import ApprovalApproverUpdateRequest

env = submission_env


@pytest.mark.asyncio
@pytest.mark.parametrize("has_head", [True, False])
async def test_pending_version_detail_http_contract_without_redis_or_files(env, monkeypatch, has_head):
    document = existing_document(env) if has_head else None
    started = await analyzed(env, 3, 102, 10, document, name="요구사항 문서")
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    approval = env.session.get(DocumentApproval, response.approval_id)
    requested_at = datetime(2026, 12, 8, 3, 0, tzinfo=UTC)
    approval.created_at = requested_at
    env.session.get(DocumentVersion, response.version_id).created_at = requested_at - timedelta(days=1)
    env.session.commit()
    monkeypatch.setattr(workflow_state, "redis_client", SimpleNamespace(
        get=AsyncMock(side_effect=AssertionError("Redis accessed")),
    ))
    monkeypatch.setattr(storage_service, "storage_call", AsyncMock(side_effect=AssertionError("Storage accessed")))
    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: env.db
    app.dependency_overrides[get_current_user] = lambda: env.user(2)
    with TestClient(app) as client:
        result = client.get(f"/api/v1/documents/document-version/{response.version_id}")
        assert result.status_code == 200, result.text
        payload = result.json()
        expected = {
            "version_id": response.version_id,
            "project_id": 1,
            "document_id": response.document_id,
            "approval_id": approval.approval_id,
            "approval_status": "PENDING",
            "name": "요구사항 문서",
            "team": "team 10",
            "submitter": "user 3",
            "approver": "user 2",
            "head_version_number": 1 if has_head else None,
            "base_version_number": 1 if has_head else None,
            "version_number": None,
            "document_grade": "PROJECT_PRIVATE",
            "original_filename": "plan.txt",
            "file_ext": "TXT",
            "file_size": len(b"Updated document content\n"),
            "need_approval": "Y",
            "is_self_approval": "N",
            "approval_mode": "NORMAL",
            "reject_reason": None,
        }
        assert {key: payload[key] for key in expected} == expected
        assert datetime.fromisoformat(payload["requested_at"]).replace(tzinfo=UTC) == requested_at
        assert payload["status"] == "COMPLETED"
        if has_head:
            assert payload["changes"] and payload["view"]
        else:
            assert payload["changes"] == [] and payload["view"] is None
        del app.dependency_overrides[get_current_user]
        assert client.get(f"/api/v1/documents/document-version/{response.version_id}").status_code == 401
    storage_service.storage_call.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "reject", "cancel"])
async def test_detail_preserves_file_metadata_and_reports_approval_decision(env, decision):
    document = existing_document(env)
    started = await analyzed(env, 3, 102, 10, document)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    if decision == "approve":
        await service.approve_document(env.db, response.approval_id, env.user(2))
    elif decision == "reject":
        await service.reject_document(env.db, response.approval_id, "요구사항 보완 필요", env.user(2))
    else:
        await service.cancel_approval_request(env.db, response.approval_id, env.user(3))
    await env.redis.flushall()
    version = env.session.get(DocumentVersion, response.version_id)
    if version.s3_path:
        env.storage.delete(version.s3_path)
    result = await service.get_version_analysis(env.db, response.version_id, env.user(3))
    assert result.original_filename == "plan.txt" and result.file_ext == "TXT"
    assert result.file_size == len(b"Updated document content\n")
    assert result.submitter == "user 3" and result.approver == "user 2"
    assert result.base_version_number == 1
    assert result.version_number == (2 if decision == "approve" else None)
    assert result.head_version_number == (2 if decision == "approve" else 1)
    assert result.reject_reason == ("요구사항 보완 필요" if decision == "reject" else None)
    assert result.approval_status == {
        "approve": ApprovalStatus.APPROVED, "reject": ApprovalStatus.REJECTED, "cancel": ApprovalStatus.CANCELED,
    }[decision]


@pytest.mark.asyncio
async def test_historical_version_distinguishes_head_base_and_selected_number(env):
    document = existing_document(env)
    first = await analyzed(env, 2, 102, 10, document)
    first_response = await service.request_document_approval(env.db, first.version_id, BODY, env.user(2))
    second = await analyzed(env, 2, 102, 10, document)
    await service.request_document_approval(env.db, second.version_id, BODY, env.user(2))
    result = await service.get_version_analysis(env.db, first_response.version_id, env.user(2))
    assert (result.head_version_number, result.base_version_number, result.version_number) == (3, 1, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["SELF", "SKIP"])
async def test_teamless_self_approval_and_skipped_approval_detail(env, mode):
    document = existing_document(env, skip=True) if mode == "SKIP" else None
    user_id, team = (3, 10) if mode == "SKIP" else (1, None)
    started = await analyzed(env, user_id, 100 + user_id, team, document)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(user_id))
    result = await service.get_version_analysis(env.db, response.version_id, env.user(user_id))
    assert result.team == ("team 10" if mode == "SKIP" else "PM 문서")
    assert result.submitter == result.approver == f"user {user_id}"
    assert result.approval_mode == ApprovalMode(mode) and result.is_self_approval == YN.Y
    assert result.need_approval == (YN.N if mode == "SKIP" else YN.Y)
    assert result.head_version_number == result.version_number == (2 if mode == "SKIP" else 1)
    assert result.base_version_number == (1 if mode == "SKIP" else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("filename,extension", [("원본.DocX", "DOCX"), ("README", "")])
async def test_original_file_extension_is_independent_of_document_name(env, filename, extension):
    started = await analyzed(env, 1, 101, None, name="표시 이름")
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(1))
    version = env.session.get(DocumentVersion, response.version_id)
    version.analysis_metadata = {**version.analysis_metadata, "original_filename": filename}
    env.session.commit()
    result = await service.get_version_analysis(env.db, response.version_id, env.user(1))
    assert result.name == "표시 이름" and result.original_filename == filename
    assert result.file_ext == extension


@pytest.mark.asyncio
@pytest.mark.parametrize("has_path", [True, False])
async def test_missing_approval_and_optional_file_metadata(env, has_path):
    document = existing_document(env)
    version = env.session.get(DocumentVersion, document.head_version_id)
    approval = env.session.get(DocumentApproval, 1)
    env.session.delete(approval)
    version.analysis_metadata = {}
    version.s3_path = "company_1/head/stored.pdf" if has_path else None
    env.session.commit()
    result = await service.get_version_analysis(env.db, version.version_id, env.user(2))
    assert result.submitter == "user 2" and result.approver is None
    assert result.requested_at is None and result.reject_reason is None
    assert result.is_self_approval is None and result.approval_mode is None
    assert result.original_filename == ("stored.pdf" if has_path else None)
    assert result.file_ext == ("PDF" if has_path else None)
    assert result.file_size is None


@pytest.mark.asyncio
async def test_detail_uses_current_approver_and_preserves_visibility_checks(env, monkeypatch):
    started = await analyzed(env, 3, 102, 10, document_grade=DocumentGrade.TEAM_PRIVATE)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    await service.update_approval_request_approver(
        env.db, response.approval_id, ApprovalApproverUpdateRequest(user_id=1), env.user(3),
    )
    result = await service.get_version_analysis(env.db, response.version_id, env.user(1))
    assert result.approver == "user 1"
    lookup = AsyncMock(wraps=workflow_state.doc_repo.get_version_detail)
    monkeypatch.setattr(workflow_state.doc_repo, "get_version_detail", lookup)
    for user_id, error in ((4, ForbiddenError), (5, NotFoundError), (7, NotFoundError)):
        with pytest.raises(error):
            await service.get_version_analysis(env.db, response.version_id, env.user(user_id))
    lookup.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("content,expected", [({"hash": "h", "version": "v1", "paragraph_count": 243}, 243), (None, None)])
async def test_detail_parser_carries_paragraph_count_from_content_hash(env, content, expected):
    # 문단 수는 워커가 센 content.paragraph_count. 예전 기록(content 없음)은 null → 화면이 '문단 0개' 대신 숨긴다
    started = await analyzed(env, 1, 101, None)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(1))
    version = env.session.get(DocumentVersion, response.version_id)
    version.analysis_metadata = {**version.analysis_metadata, "content": content}
    env.session.commit()
    result = await service.get_version_analysis(env.db, response.version_id, env.user(1))
    assert result.parser is not None and result.parser.name == "test-parser"
    assert result.parser.paragraph_count == expected
