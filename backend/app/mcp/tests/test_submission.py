"""MCP → 실제 분석 워커 → 기존 제출 서비스 → 승인권자 알림까지 검증한다."""

import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select, update

from app.audit.models import AuditLog
from app.core.enums import (
    YN,
    ApprovalStatus,
    AuditAction,
    AuditChannel,
    NotificationType,
)
from app.core.redis_keys import analysis_key
from app.db.base import Base
from app.documents import service
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.documents.service import request_document_approval as submit_approval
from app.mcp.tests.test_analysis import progress, upload
from app.mcp.tests.test_analysis import workflow as workflow  # noqa: PLC0414
from app.mcp.tests.test_documents import call
from app.mcp.tests.test_documents import files as files  # noqa: PLC0414
from app.mcp.tests.test_documents import source as source  # noqa: PLC0414
from app.notifications import service as notifications
from app.notifications.models import Notification
from app.projects.models import ProjectMember, ProjectMemberRole


@pytest.fixture
def submission(workflow, monkeypatch):
    db = workflow.files.connection.database
    Base.metadata.create_all(
        db.engine, tables=[Notification.__table__, AuditLog.__table__]
    )
    # MEMBER 제출을 승인할 같은 팀 PL.
    db.session.execute(
        update(ProjectMember)
        .where(ProjectMember.project_member_id == 81)
        .values(project_team_id=11)
    )
    db.session.commit()
    monkeypatch.setattr(service, "request_document_approval", submit_approval)
    delivery = AsyncMock(return_value=1)
    monkeypatch.setattr(notifications.manager, "send_to_user", delivery)
    workflow.delivery = delivery
    authorize(workflow)
    return workflow


def authorize(workflow, scopes=None, **kwargs):
    connection = workflow.files.connection
    connection.token, connection.token_id = connection.database.issue_token(
        scopes=scopes
        or ["mcp:connect", "documents:upload", "documents:read", "documents:submit"],
        **kwargs,
    )


def analyzed(workflow, *, drain=True):
    result = upload(workflow, {"document_mode": "new", "to_user_id": 81})
    assert not result.get("isError"), result
    analysis_id = result["structuredContent"]["analysis_id"]
    if drain:
        workflow.drain()
    return analysis_id


def submit(workflow, analysis_id, **kwargs):
    return call(
        workflow.files.connection,
        "request_document_approval",
        analysis_id=analysis_id,
        teams=kwargs.pop("teams", ["team 2"]),
        **kwargs,
    )


def test_submission_notifies_designated_approver_and_retry_is_idempotent(
    submission, source
):
    analysis_id = analyzed(submission)
    before = progress(submission, analysis_id)["structuredContent"]
    assert before["approval_submission"]["arguments"] == {
        "analysis_id": analysis_id,
        "teams": ["team 2"],
    }
    result = submit(submission, analysis_id)
    assert not result.get("isError"), result
    data = result["structuredContent"]
    assert data["status"] == "PENDING"
    assert data["approval_mode"] == "NORMAL"
    assert data["approval_requested"] is True
    db = submission.files.connection.database.session
    approval = db.get(DocumentApproval, data["approval_id"])
    assert approval.to_user_id == 81
    assert approval.from_user_id == 71
    version = db.get(DocumentVersion, data["version_id"])
    record = json.loads(submission.redis.get(analysis_key(analysis_id)))
    assert version.s3_path == record["file_path"]
    assert "/temp/" in version.s3_path
    assert submission.storage.exists(version.s3_path)
    assert db.get(Document, data["document_id"]).head_version_id is None
    notification = db.scalar(select(Notification))
    assert notification.type == NotificationType.APPROVAL_REQUEST
    assert notification.to_user_id == 81
    assert notification.approval_id == approval.approval_id
    submission.delivery.assert_awaited_once()
    assert submission.delivery.await_args.args[0] == 8
    audit = db.scalar(select(AuditLog))
    assert audit.channel == AuditChannel.MCP
    assert audit.action == AuditAction.UPLOAD
    assert submit(submission, analysis_id)["structuredContent"] == data
    assert db.scalar(select(func.count()).select_from(DocumentVersion)) == 2
    assert db.scalar(select(func.count()).select_from(DocumentApproval)) == 2
    assert db.scalar(select(func.count()).select_from(Notification)) == 1
    assert db.scalar(select(func.count()).select_from(AuditLog)) == 1
    assert submission.delivery.await_count == 1
    after = progress(submission, analysis_id)["structuredContent"]
    assert after["approval_requested"] is True
    assert "approval_submission" not in after
    assert "file_path" not in json.dumps(data)
    assert (
        submit(submission, analysis_id, teams=[])["structuredContent"]["status_code"]
        == 409
    )


@pytest.mark.parametrize(
    "failure,code",
    [
        ("scope", 403),
        ("owner", 403),
        ("company", 404),
        ("processing", 409),
        ("removed_approver", 404),
        ("team", 400),
    ],
)
def test_submission_rejects_invalid_requests_without_creating_notifications(
    submission,
    source,
    failure,
    code,
):
    analysis_id = analyzed(submission, drain=failure != "processing")
    if failure == "scope":
        authorize(submission, ["mcp:connect", "documents:upload", "documents:read"])
    elif failure == "owner":
        authorize(submission, user_id=8)
    elif failure == "company":
        authorize(submission, user_id=9, company_id=4)
    elif failure == "removed_approver":
        db = submission.files.connection.database.session
        db.execute(
            update(ProjectMember)
            .where(ProjectMember.project_member_id == 81)
            .values(is_deleted=YN.Y)
        )
        db.commit()
    result = submit(
        submission, analysis_id, teams=["unknown"] if failure == "team" else []
    )
    assert result.get("isError"), result
    assert result["structuredContent"]["status_code"] == code, result
    db = submission.files.connection.database.session
    assert db.scalar(select(func.count()).select_from(DocumentVersion)) == 1
    assert db.scalar(select(func.count()).select_from(Notification)) == 0
    submission.delivery.assert_not_awaited()


def test_submit_scope_works_without_upload_scope(submission, source):
    analysis_id = analyzed(submission)
    authorize(submission, ["mcp:connect", "documents:submit"])
    result = submit(submission, analysis_id, summary_override="직접 작성한 요약")
    assert not result.get("isError"), result
    db = submission.files.connection.database.session
    version = db.get(DocumentVersion, result["structuredContent"]["version_id"])
    assert version.summary == ["직접 작성한 요약"]


@pytest.mark.parametrize("readable", [False, True])
def test_existing_document_requires_read_scope_at_submission(
    submission, source, readable
):
    db = submission.files.connection.database.session
    db.execute(update(DocumentVersion).values(project_team_id=11))
    db.commit()
    version = db.get(DocumentVersion, submission.files.version_id)
    started = upload(
        submission,
        {
            "document_mode": "existing",
            "document_id": version.document_id,
            "to_user_id": 81,
        },
    )
    assert not started.get("isError"), started
    analysis_id = started["structuredContent"]["analysis_id"]
    submission.drain()
    authorize(
        submission,
        ["mcp:connect", "documents:submit"] + (["documents:read"] if readable else []),
    )
    result = submit(submission, analysis_id)
    if readable:
        assert not result.get("isError"), result
        assert result["structuredContent"]["document_id"] == version.document_id
        saved = db.get(DocumentVersion, result["structuredContent"]["version_id"])
        assert saved.base_version_id == version.version_id
    else:
        assert result.get("isError"), result
        assert result["structuredContent"]["status_code"] == 403
        submission.delivery.assert_not_awaited()


def test_summary_failure_requires_override_before_submission(submission, source):
    analysis_id = analyzed(submission)
    record = json.loads(submission.redis.get(analysis_key(analysis_id)))
    record["impact"].update(summary=[], summaryReady=False, placeholder=True)
    record["impact_log"] = {"summary_error": "generation_failed"}
    submission.redis.set(analysis_key(analysis_id), json.dumps(record))
    result = submit(submission, analysis_id)
    assert result.get("isError"), result
    assert result["structuredContent"]["status_code"] == 409
    submission.delivery.assert_not_awaited()
    result = submit(submission, analysis_id, summary_override="직접 작성한 변경 요약")
    assert not result.get("isError"), result
    assert result["structuredContent"]["status"] == "PENDING"
    submission.delivery.assert_awaited_once()


def test_self_approval_preserves_existing_policy(submission, source):
    db = submission.files.connection.database.session
    db.execute(
        update(ProjectMember)
        .where(ProjectMember.project_member_id == 71)
        .values(role=ProjectMemberRole.PL)
    )
    db.commit()
    result = upload(submission, {"document_mode": "new"})
    analysis_id = result["structuredContent"]["analysis_id"]
    submission.drain()
    result = submit(submission, analysis_id)
    assert not result.get("isError"), result
    data = result["structuredContent"]
    assert data["status"] == ApprovalStatus.APPROVED.value
    assert data["approval_mode"] == "SELF"
    assert db.get(Document, data["document_id"]).head_version_id == data["version_id"]
    version = db.get(DocumentVersion, data["version_id"])
    assert "/head/" in version.s3_path
    assert submission.storage.exists(version.s3_path)
    assert (
        db.scalar(
            select(func.count())
            .select_from(Notification)
            .where(Notification.type == NotificationType.APPROVAL_REQUEST)
        )
        == 0
    )
    assert {row.channel for row in db.scalars(select(AuditLog))} == {AuditChannel.MCP}
