"""웹·MCP 제출/결정에서 감사 기록과 업무 변경의 원자성을 검증한다."""

import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.audit.models import AuditLog
from app.core import security
from app.core.enums import ApprovalStatus, AuditChannel
from app.core.redis_keys import analysis_key
from app.documents import router
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.mcp.tests.test_analysis import make_self_approver, upload
from app.mcp.tests.test_analysis import workflow as workflow  # noqa: PLC0414
from app.mcp.tests.test_approval_review import login
from app.mcp.tests.test_approval_review import review as review  # noqa: PLC0414
from app.mcp.tests.test_documents import call
from app.mcp.tests.test_documents import files as files  # noqa: PLC0414
from app.mcp.tests.test_documents import source as source  # noqa: PLC0414
from app.mcp.tests.test_submission import analyzed, submit
from app.mcp.tests.test_submission import submission as submission  # noqa: PLC0414
from app.mcp.tools import documents
from app.notifications.models import Notification


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def inject_failure(patch, transport, recorder, failure, database):
    if failure == "audit":
        module = documents if transport == "mcp" else router
        record = getattr(module, recorder)

        async def write_then_fail(*args, **kwargs):
            # 실제 감사 행을 flush한 뒤 실패시켜 일부 기록까지 롤백되는지 본다.
            await record(*args, **kwargs)
            raise RuntimeError("private-transaction-failure")

        patch.setattr(module, recorder, AsyncMock(side_effect=write_then_fail))
    else:
        adapter_type = type(database.db)
        commit = adapter_type.commit
        calls = 0

        async def fail_business_commit(adapter):
            nonlocal calls
            calls += 1
            # MCP는 인증 사용 시각을 먼저 별도 트랜잭션에 커밋한다.
            if calls == (2 if transport == "mcp" else 1):
                raise RuntimeError("private-transaction-failure")
            await commit(adapter)

        patch.setattr(adapter_type, "commit", fail_business_commit)


def web_call(workflow, path, user_id, body):
    return workflow.files.connection.client.post(
        "/api/v1/documents/" + path,
        headers={"Authorization": "Bearer " + security.create_access_token(user_id)},
        json=body,
    )


def assert_failed(invoke, transport):
    if transport == "web":
        # TestClient는 서버의 처리되지 않은 500 예외를 기본적으로 다시 던진다.
        with pytest.raises(RuntimeError, match="private-transaction-failure"):
            invoke()
    else:
        result = invoke()
        assert result.get("isError")
        assert result["structuredContent"]["status_code"] == 503
        assert "private-transaction-failure" not in json.dumps(result)


def success(invoke, transport):
    result = invoke()
    if transport == "web":
        assert result.status_code == 200, result.text
        return result.json()
    assert not result.get("isError"), result
    return result["structuredContent"]


@pytest.mark.parametrize("transport", ["mcp", "web"])
@pytest.mark.parametrize("failure", ["audit", "commit"])
@pytest.mark.parametrize("self_approval", [False, True])
def test_submission_failure_preserves_file_and_retry_is_atomic(
    submission, source, monkeypatch, transport, failure, self_approval
):
    if self_approval:
        make_self_approver(submission)
        response = upload(submission, {"document_mode": "new"})
        assert not response.get("isError"), response
        analysis_id = response["structuredContent"]["analysis_id"]
        submission.drain()
    else:
        analysis_id = analyzed(submission)
    db = submission.files.connection.database.session
    record = json.loads(submission.redis.get(analysis_key(analysis_id)))
    original_key = record["file_path"]
    before = {
        model: count(db, model)
        for model in (
            Document,
            DocumentVersion,
            DocumentApproval,
            Notification,
            AuditLog,
        )
    }
    queued = list(submission.queue)

    def invoke():
        if transport == "mcp":
            return submit(submission, analysis_id)
        return web_call(
            submission,
            f"approval-request/{analysis_id}",
            7,
            {"teams": ["team 2"], "excludeReason": "", "summaryOverride": ""},
        )

    with monkeypatch.context() as patch:
        inject_failure(
            patch,
            transport,
            "record_upload",
            failure,
            submission.files.connection.database,
        )
        assert_failed(invoke, transport)
    db.expire_all()
    assert {model: count(db, model) for model in before} == before
    with submission.storage.open(original_key) as original:
        assert original.read_bytes() == source.body
    submission.delivery.assert_not_awaited()
    assert (
        submission.queue == queued
    )  # 즉시 승인도 실패한 경우 임베딩을 등록하지 않는다.
    if failure == "audit":
        assert json.loads(submission.redis.get(analysis_key(analysis_id))) == record

    result = success(invoke, transport)
    assert result["status"] == ("APPROVED" if self_approval else "PENDING")
    db.expire_all()
    assert count(db, DocumentVersion) == before[DocumentVersion] + 1
    assert count(db, DocumentApproval) == before[DocumentApproval] + 1
    assert count(db, AuditLog) == before[AuditLog] + (2 if self_approval else 1)
    expected_channel = AuditChannel.MCP if transport == "mcp" else AuditChannel.WEB
    assert {row.channel for row in db.scalars(select(AuditLog))} == {expected_channel}
    # 성공 응답 유실에 대한 같은 입력 재요청도 새 버전·알림·감사 기록을 만들지 않는다.
    counts = {model: count(db, model) for model in before}
    deliveries = submission.delivery.await_count
    queued = list(submission.queue)
    assert success(invoke, transport) == result
    assert {model: count(db, model) for model in counts} == counts
    assert submission.delivery.await_count == deliveries
    assert submission.queue == queued


@pytest.mark.parametrize("transport", ["mcp", "web"])
@pytest.mark.parametrize("failure", ["audit", "commit"])
@pytest.mark.parametrize("tool", ["approve_document", "reject_document"])
def test_decision_failure_rolls_back_audit_head_and_notifications(
    review, monkeypatch, transport, failure, tool
):
    login(review, scopes=["mcp:connect", "documents:approve"])
    db = review.files.connection.database.session
    approval_id = review.pending["approval_id"]
    document_id = review.pending["document_id"]
    version_id = review.pending["version_id"]
    original_key = db.get(DocumentVersion, version_id).s3_path
    with review.storage.open(original_key) as original:
        original_bytes = original.read_bytes()
    old_head = db.get(Document, document_id).head_version_id
    before = {model: count(db, model) for model in (Notification, AuditLog)}
    queued = list(review.queue)
    arguments = {"approval_id": approval_id}
    if tool == "reject_document":
        arguments["reject_reason"] = "수정 필요"

    def invoke():
        if transport == "mcp":
            return call(review.files.connection, tool, **arguments)
        return web_call(review, tool.replace("_", "-"), 8, arguments)

    with monkeypatch.context() as patch:
        recorder = "record_approve" if tool == "approve_document" else "record_reject"
        inject_failure(
            patch, transport, recorder, failure, review.files.connection.database
        )
        assert_failed(invoke, transport)
    db.expire_all()
    assert db.get(DocumentApproval, approval_id).status == ApprovalStatus.PENDING
    assert db.get(Document, document_id).head_version_id == old_head
    assert db.get(DocumentVersion, version_id).s3_path == original_key
    assert {model: count(db, model) for model in before} == before
    with review.storage.open(original_key) as original:
        assert original.read_bytes() == original_bytes
    review.delivery.assert_not_awaited()
    assert review.queue == queued

    result = success(invoke, transport)
    assert result["status"] == (
        "APPROVED" if tool == "approve_document" else "REJECTED"
    )
    db.expire_all()
    assert count(db, AuditLog) == before[AuditLog] + 1
    log = db.scalar(select(AuditLog).order_by(AuditLog.audit_log_id.desc()))
    assert log.channel == (AuditChannel.MCP if transport == "mcp" else AuditChannel.WEB)
    assert db.get(Document, document_id).head_version_id == (
        version_id if tool == "approve_document" else old_head
    )
