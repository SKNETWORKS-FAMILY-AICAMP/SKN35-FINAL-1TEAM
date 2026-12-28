"""MCP 도구 계약과 재시도·실패 시 원본/업무 상태의 무결성을 검증한다."""

import hashlib
import io
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select, update

from app.audit.models import AuditLog
from app.core.enums import ApprovalStatus
from app.core.redis_keys import analysis_key
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.mcp.tests.test_analysis import make_self_approver, progress, upload
from app.mcp.tests.test_analysis import workflow as workflow  # noqa: PLC0414
from app.mcp.tests.test_approval_review import login
from app.mcp.tests.test_approval_review import review as review  # noqa: PLC0414
from app.mcp.tests.test_documents import call, source_ref
from app.mcp.tests.test_documents import files as files  # noqa: PLC0414
from app.mcp.tests.test_documents import source as source  # noqa: PLC0414
from app.mcp.tests.test_server import rpc
from app.mcp.tests.test_submission import analyzed, submit
from app.mcp.tests.test_submission import submission as submission  # noqa: PLC0414
from app.mcp_auth.models import MCPAuth
from app.notifications.models import Notification
from app.storage.local import LocalStorage
from app.worker import parsed_cache
from app.worker.tasks import documents as document_tasks

# 도구마다 유효한 최소 입력을 제공해 입력 오류가 권한 검사를 가리지 않게 한다.
SCOPED_CALLS = [
    ("list_upload_projects", {}),
    ("get_document_upload_options", {"project_id": 10}),
    ("list_documents", {"project_id": 10}),
    ("list_pending_approval_requests", {}),
    ("list_my_approval_requests", {}),
    ("get_document_version_detail", {"version_id": 1}),
    ("upload_document", {"project_id": 10, "file": source_ref()}),
    (
        "upload_document_from_claude",
        {
            "project_id": 10,
            "file": {"content_base64": "aGVsbG8=", "file_name": "test.txt"},
        },
    ),
    ("analyze_uploaded_document", {"project_id": 10, "upload_id": "a" * 32}),
    ("get_document_analysis", {"analysis_id": 1, "wait_seconds": 0}),
    ("request_document_approval", {"analysis_id": 1, "teams": []}),
    ("approve_document", {"approval_id": 1}),
    ("reject_document", {"approval_id": 1, "reject_reason": "수정 필요"}),
    ("download_document", {"version_id": 1}),
    ("ask_head_documents", {"project_id": 10, "question": "문서 내용은?"}),
]


@pytest.mark.parametrize(
    "name,arguments", SCOPED_CALLS, ids=[item[0] for item in SCOPED_CALLS]
)
def test_every_business_tool_requires_its_scope_before_side_effects(
    files, source, name, arguments
):
    connection = files.connection
    connection.token, connection.token_id = connection.database.issue_token(
        scopes=["mcp:connect"]
    )
    before = set(files.storage.list_keys("company_3"))
    result = call(connection, name, **arguments)
    assert result.get("isError"), result
    assert result["structuredContent"]["status_code"] == 403, result
    assert source.requests == []
    assert set(files.storage.list_keys("company_3")) == before
    assert files.portal.call(files.redis.keys, "documents:*") == []
    assert (
        connection.database.session.scalar(
            select(func.count()).select_from(DocumentVersion)
        )
        == 1
    )


ID_CALLS = [
    (name, arguments, field)
    for name, arguments in SCOPED_CALLS
    for field in ("project_id", "version_id", "analysis_id", "approval_id")
    if field in arguments
]


@pytest.mark.parametrize(
    "name,arguments,field", ID_CALLS, ids=[f"{a[0]}-{a[2]}" for a in ID_CALLS]
)
@pytest.mark.parametrize("invalid", [0, -1, "not-an-id"])
def test_invalid_identifiers_fail_before_network_or_database_changes(
    files, source, name, arguments, field, invalid
):
    result = call(files.connection, name, **{**arguments, field: invalid})
    assert result.get("isError"), result
    assert source.requests == []
    assert files.portal.call(files.redis.keys, "documents:*") == []
    assert (
        files.connection.database.session.scalar(
            select(func.count()).select_from(DocumentVersion)
        )
        == 1
    )


def test_unknown_tool_is_protocol_error_and_does_not_mutate_identity(connection):
    response = rpc(
        connection, "tools/call", {"name": "not_a_registered_tool", "arguments": {}}
    )
    assert response.status_code == 200
    payload = response.json()
    assert "error" in payload or payload.get("result", {}).get("isError") is True
    identity = rpc(connection, "tools/call", {"name": "whoami", "arguments": {}})
    assert identity.status_code == 200 and not identity.json()["result"].get("isError")


@pytest.mark.parametrize("completed", [False, True])
def test_repeated_poll_never_requeues_or_changes_original(workflow, source, completed):
    make_self_approver(workflow)
    body = upload(workflow, {"document_mode": "new"})["structuredContent"]
    if completed:
        workflow.drain()
    key = analysis_key(body["analysis_id"])
    record = json.loads(workflow.redis.get(key))
    queued = list(workflow.queue)
    stored = set(workflow.storage.list_keys("company_3"))
    for _ in range(3):
        result = progress(workflow, body["analysis_id"])
        assert not result.get("isError"), result
        assert result["structuredContent"]["status"] == (
            "completed" if completed else "processing"
        )
    assert json.loads(workflow.redis.get(key)) == record
    assert workflow.queue == queued
    assert set(workflow.storage.list_keys("company_3")) == stored
    with workflow.storage.open(record["file_path"]) as original:
        assert original.read_bytes() == source.body
    workflow.approval.assert_not_awaited()


def test_expired_analysis_reports_missing_without_restarting_or_deleting_file(
    workflow, source
):
    make_self_approver(workflow)
    body = upload(workflow, {"document_mode": "new"})["structuredContent"]
    key = analysis_key(body["analysis_id"])
    record = json.loads(workflow.redis.get(key))
    workflow.redis.delete(key)
    before = list(workflow.queue)
    result = progress(workflow, body["analysis_id"])
    assert result["isError"] and result["structuredContent"]["status_code"] == 404
    assert workflow.queue == before
    assert workflow.storage.exists(record["file_path"])
    assert not workflow.redis.exists(key)


def test_duplicate_analysis_delivery_does_not_repeat_followups(workflow, source):
    make_self_approver(workflow)
    body = upload(workflow, {"document_mode": "new"})["structuredContent"]
    prepare_name, prepare_args = workflow.queue.pop(0)
    assert prepare_name == "documents.prepare_upload"
    document_tasks.prepare_upload.apply(args=prepare_args).get()
    _, args = workflow.queue.pop(0)
    assert document_tasks.analyze_version.apply(args=args).get() == "COMPLETED"
    followups = list(workflow.queue)
    assert {name for name, _ in followups} == {"impact.summarize", "impact.judge"}
    assert document_tasks.analyze_version.apply(args=args).get() == "SKIPPED"
    assert workflow.queue == followups
    workflow.drain()
    assert (
        progress(workflow, body["analysis_id"])["structuredContent"]["status"]
        == "completed"
    )


def test_revocation_during_long_poll_is_checked_before_next_result(
    workflow, source, monkeypatch
):
    from datetime import UTC, datetime

    from app.mcp.tools import documents

    make_self_approver(workflow)
    body = upload(workflow, {"document_mode": "new"})["structuredContent"]
    connection = workflow.files.connection
    queued = list(workflow.queue)

    async def revoke(_seconds):
        db = connection.database.session
        db.execute(
            update(MCPAuth)
            .where(MCPAuth.token_id == connection.token_id)
            .values(revoked_at=datetime.now(UTC))
        )
        db.commit()

    sleep = AsyncMock(side_effect=revoke)
    monkeypatch.setattr(documents.anyio, "sleep", sleep)
    result = call(
        connection,
        "get_document_analysis",
        analysis_id=body["analysis_id"],
        wait_seconds=1,
    )
    assert result.get("isError") and result["structuredContent"]["status_code"] == 401
    assert "analysis" not in result["structuredContent"]
    sleep.assert_awaited_once()
    assert workflow.queue == queued


def test_concurrent_cache_misses_parse_same_original_only_once(tmp_path, monkeypatch):
    """사전 파싱과 본 분석이 같은 캐시를 요청하는 실행 순서를 재현한다."""
    storage = LocalStorage(tmp_path)
    key = "company_3/temp/shared.txt"
    content = b"Concurrent parsing example\n"
    storage.save(key, io.BytesIO(content))
    monkeypatch.setattr(parsed_cache.settings, "PII_MASK_KEY", "concurrent-test-key")
    with storage.open(key) as path:
        prepared = parsed_cache.prepare(path, mask_key="concurrent-test-key")
    source = parsed_cache.SourceFile(key, hashlib.sha256(content).hexdigest())
    parsing = Event()
    release = Event()
    second_miss = Event()
    count_lock = Lock()
    calls = []
    usable = parsed_cache._usable

    def observe_miss(*args, **kwargs):
        result = usable(*args, **kwargs)
        if result is None and parsing.is_set():
            second_miss.set()
        return result

    def parse(*args, **kwargs):
        with count_lock:
            calls.append(1)
        parsing.set()
        assert release.wait(5), "test did not release parser"
        return prepared

    monkeypatch.setattr(parsed_cache, "_usable", observe_miss)
    monkeypatch.setattr(parsed_cache, "prepare", parse)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(parsed_cache.get_prepared, storage, source, submitted=True)
        assert parsing.wait(5)
        second = pool.submit(parsed_cache.get_prepared, storage, source, submitted=True)
        # 잠금이 캐시 전체를 보호하면 두 번째 조회는 여기서 대기한다.
        second_miss.wait(0.5)
        release.set()
        assert first.result(timeout=5).dumps() == second.result(timeout=5).dumps()
    assert len(calls) == 1, "same original parsed twice during concurrent cache misses"


def test_changed_original_fails_hash_check_without_summary_or_approval(
    workflow, source
):
    make_self_approver(workflow)
    body = upload(workflow, {"document_mode": "new"})["structuredContent"]
    record = json.loads(workflow.redis.get(analysis_key(body["analysis_id"])))
    key = record["file_path"]
    workflow.storage.delete(key)
    workflow.storage.save(key, io.BytesIO(b"modified after upload\n"))
    workflow.drain()
    result = progress(workflow, body["analysis_id"])
    assert result["isError"]
    assert result["structuredContent"]["analysis"]["status"] == "FAILED"
    assert "해시" in result["structuredContent"]["message"]
    failed = json.loads(workflow.redis.get(analysis_key(body["analysis_id"])))
    assert failed["impact"]["summaryReady"] is False
    assert workflow.queue == []
    workflow.approval.assert_not_awaited()


@pytest.mark.parametrize("first", ["approve_document", "reject_document"])
def test_settled_approval_cannot_be_repeated_or_reversed(review, first):
    login(review, scopes=["mcp:connect", "documents:approve"])
    connection = review.files.connection
    db = connection.database.session
    approval_id = review.pending["approval_id"]

    def decide(name):
        arguments = {"approval_id": approval_id}
        if name == "reject_document":
            arguments["reject_reason"] = "수정 필요"
        return call(connection, name, **arguments)

    result = decide(first)
    assert not result.get("isError"), result
    db.expire_all()
    approval = db.get(DocumentApproval, approval_id)
    expected = (
        ApprovalStatus.APPROVED
        if first == "approve_document"
        else ApprovalStatus.REJECTED
    )
    assert approval.status == expected
    document = db.get(Document, review.pending["document_id"])
    head_id = document.head_version_id
    if first == "approve_document":
        assert head_id == review.pending["version_id"]
    else:
        assert head_id == review.files.version_id
    notifications = db.scalar(select(func.count()).select_from(Notification))
    audits = db.scalar(select(func.count()).select_from(AuditLog))
    deliveries = review.delivery.await_count
    for name in (
        first,
        "reject_document" if first == "approve_document" else "approve_document",
    ):
        denied = decide(name)
        assert denied.get("isError"), denied
        assert denied["structuredContent"]["status_code"] == 409
    db.expire_all()
    assert db.get(DocumentApproval, approval_id).status == expected
    assert db.get(Document, document.document_id).head_version_id == head_id
    assert db.scalar(select(func.count()).select_from(Notification)) == notifications
    assert db.scalar(select(func.count()).select_from(AuditLog)) == audits
    assert review.delivery.await_count == deliveries


@pytest.mark.parametrize(
    "tool,recorder",
    [("approve_document", "record_approve"), ("reject_document", "record_reject")],
)
def test_failed_audit_rolls_back_decision_instead_of_reporting_success(
    review, monkeypatch, tool, recorder
):
    from app.mcp.tools import documents

    login(review, scopes=["mcp:connect", "documents:approve"])
    db = review.files.connection.database.session
    before_notifications = db.scalar(select(func.count()).select_from(Notification))
    before_audits = db.scalar(select(func.count()).select_from(AuditLog))
    monkeypatch.setattr(
        documents,
        recorder,
        AsyncMock(side_effect=RuntimeError("private-audit-failure")),
    )
    arguments = {"approval_id": review.pending["approval_id"]}
    if tool == "reject_document":
        arguments["reject_reason"] = "수정 필요"
    result = call(review.files.connection, tool, **arguments)
    assert result.get("isError") and result["structuredContent"]["status_code"] == 503
    assert "private-audit-failure" not in json.dumps(result)
    db.expire_all()
    assert (
        db.get(DocumentApproval, review.pending["approval_id"]).status
        == ApprovalStatus.PENDING
    )
    assert (
        db.get(Document, review.pending["document_id"]).head_version_id
        == review.files.version_id
    )
    assert (
        db.scalar(select(func.count()).select_from(Notification))
        == before_notifications
    )
    assert db.scalar(select(func.count()).select_from(AuditLog)) == before_audits


def test_failed_submission_audit_does_not_leave_new_version_or_notification(
    submission, source, monkeypatch
):
    from app.mcp.tools import documents

    analysis_id = analyzed(submission)
    db = submission.files.connection.database.session
    before_versions = db.scalar(select(func.count()).select_from(DocumentVersion))
    before_notifications = db.scalar(select(func.count()).select_from(Notification))
    monkeypatch.setattr(
        documents,
        "record_upload",
        AsyncMock(side_effect=RuntimeError("private-audit-failure")),
    )
    result = submit(submission, analysis_id)
    assert result.get("isError") and result["structuredContent"]["status_code"] == 503
    assert "private-audit-failure" not in json.dumps(result)
    db.expire_all()
    assert (
        db.scalar(select(func.count()).select_from(DocumentVersion)) == before_versions
    )
    assert (
        db.scalar(select(func.count()).select_from(Notification))
        == before_notifications
    )
