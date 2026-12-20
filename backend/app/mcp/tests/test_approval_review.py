"""실제 MCP·분석·제출 서비스를 거쳐 승인권자의 조회 흐름과 권한을 검증한다."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import func, select, update

from app.audit import service as audit_service
from app.audit.models import AuditLog
from app.core.enums import YN, ApprovalStatus, AuditAction, AuditChannel
from app.documents import service, storage_service, workflow_state
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.mcp.tests.test_analysis import upload
from app.mcp.tests.test_analysis import workflow as workflow  # noqa: PLC0414
from app.mcp.tests.test_documents import call, source_ref
from app.mcp.tests.test_documents import files as files  # noqa: PLC0414
from app.mcp.tests.test_documents import source as source  # noqa: PLC0414
from app.mcp.tests.test_submission import submission as submission  # noqa: PLC0414
from app.mcp.tests.test_submission import submit
from app.notifications.models import Notification
from app.organizations.models import User, UserLevel, UserStatus
from app.projects.models import Project, ProjectMember, ProjectMemberRole, ProjectTeam


def login(workflow, user_id=8, *, scopes=None, company_id=3):
    connection = workflow.files.connection
    connection.token, connection.token_id = connection.database.issue_token(
        user_id=user_id,
        company_id=company_id,
        scopes=scopes if scopes is not None else ["mcp:connect", "documents:read"],
    )


@pytest.fixture
def review(submission, source, monkeypatch):
    db = submission.files.connection.database.session
    db.execute(update(DocumentVersion).values(project_team_id=11))
    db.add(
        User(
            user_id=10,
            company_id=3,
            name="other viewer",
            email="viewer@example.test",
            password_hash="test",
            status=UserStatus.ACTIVE,
            user_type=UserLevel.LIMITED,
            is_deleted=YN.N,
        )
    )
    db.flush()
    db.add(
        ProjectMember(
            project_member_id=101,
            project_id=10,
            user_id=10,
            project_team_id=12,
            role=ProjectMemberRole.MEMBER,
        )
    )
    db.commit()
    base = db.get(DocumentVersion, submission.files.version_id)
    started = upload(
        submission,
        {
            "document_mode": "existing",
            "document_id": base.document_id,
            "to_user_id": 81,
        },
    )
    assert not started.get("isError"), started
    submission.drain()
    response = submit(submission, started["structuredContent"]["analysis_id"])
    assert not response.get("isError"), response
    submission.pending = response["structuredContent"]
    assert submission.pending["status"] == "PENDING"
    submission.delivery.reset_mock()
    monkeypatch.setattr(audit_service, "redis_client", submission.files.redis)
    login(submission)
    return submission


def pending(workflow, **kwargs):
    return call(workflow.files.connection, "list_pending_approval_requests", **kwargs)


def detail(workflow, version_id=None):
    return call(
        workflow.files.connection,
        "get_document_version_detail",
        version_id=version_id or workflow.pending["version_id"],
    )


@pytest.mark.parametrize("project_id", [None, 10])
def test_approver_lists_own_requests_and_reads_saved_changes(review, project_id):
    result = pending(review, **({"project_id": project_id} if project_id else {}))
    assert not result.get("isError"), result
    data = result["structuredContent"]
    assert data["total"] == 1
    item = data["requests"][0]
    assert item["approval_id"] == review.pending["approval_id"]
    assert item["version_id"] == review.pending["version_id"]
    assert item["project_id"] == 10 and item["project_name"] == "my project"
    assert item["submitter"] == "user-7"
    assert item["version_number"] is None
    assert item["requested_at"]
    assert data["detail_tool"] == "get_document_version_detail"
    result = detail(review, item["version_id"])
    assert not result.get("isError"), result
    saved = result["structuredContent"]
    assert saved["approval_status"] == "PENDING"
    assert saved["status"] == "COMPLETED"
    assert saved["submitter"] == "user-7" and saved["approver"] == "user-8"
    assert saved["head_version_number"] == saved["base_version_number"] == 1
    assert saved["version_number"] is None
    assert saved["changes"] and saved["view"]["hunks"]
    assert len(saved["summary"]) == 3
    assert "overwrite" in saved and "warnings" in saved
    text = json.dumps(saved)
    assert all(
        private not in text
        for private in (
            "s3_path",
            "file_path",
            "storage_key",
            "private-signature",
            "impact_log",
        )
    )
    db = review.files.connection.database.session
    notification = db.scalar(select(Notification))
    assert notification.is_read == YN.N
    assert (
        db.get(DocumentApproval, item["approval_id"]).status == ApprovalStatus.PENDING
    )
    assert (
        db.scalar(select(func.count()).select_from(AuditLog)) == 1
    )  # 제출 로그만 존재
    review.delivery.assert_not_awaited()


def test_review_survives_expired_analysis_and_missing_original(review, monkeypatch):
    review.redis.flushall()
    db = review.files.connection.database.session
    version = db.get(DocumentVersion, review.pending["version_id"])
    review.storage.delete(version.s3_path)
    forbidden = AsyncMock(side_effect=AssertionError("조회가 분석/원본을 다시 요청함"))
    monkeypatch.setattr(workflow_state, "redis_client", SimpleNamespace(get=forbidden))
    monkeypatch.setattr(storage_service, "storage_call", forbidden)
    monkeypatch.setattr(workflow_state, "send_task", forbidden)
    monkeypatch.setattr(
        storage_service, "get_storage", Mock(side_effect=AssertionError("storage accessed"))
    )
    assert pending(review)["structuredContent"]["total"] == 1
    result = detail(review)
    assert not result.get("isError"), result
    assert result["structuredContent"]["changes"]
    forbidden.assert_not_awaited()


def test_all_projects_combines_and_orders_only_assigned_pending_requests(review):
    db = review.files.connection.database.session
    db.add(Project(project_id=30, company_id=3, name="second project"))
    db.flush()
    db.add(ProjectTeam(project_team_id=31, project_id=30, name="second team"))
    db.flush()
    db.add_all(
        [
            ProjectMember(
                project_member_id=73,
                project_id=30,
                user_id=7,
                project_team_id=31,
                role=ProjectMemberRole.MEMBER,
            ),
            ProjectMember(
                project_member_id=83,
                project_id=30,
                user_id=8,
                project_team_id=31,
                role=ProjectMemberRole.PL,
            ),
        ]
    )
    db.commit()
    login(
        review,
        user_id=7,
        scopes=[
            "mcp:connect",
            "documents:read",
            "documents:upload",
            "documents:submit",
        ],
    )
    started = call(
        review.files.connection,
        "upload_document",
        project_id=30,
        file=source_ref(),
        analysis={"document_mode": "new", "to_user_id": 83},
    )
    assert not started.get("isError"), started
    review.drain()
    sent = submit(review, started["structuredContent"]["analysis_id"], teams=[])
    assert not sent.get("isError"), sent
    for approval_id, hour in (
        (review.pending["approval_id"], 0),
        (sent["structuredContent"]["approval_id"], 1),
    ):
        db.execute(
            update(DocumentApproval)
            .where(DocumentApproval.approval_id == approval_id)
            .values(created_at=datetime(2026, 12, 17, hour, tzinfo=UTC))
        )
    db.commit()
    login(review)
    result = pending(review)["structuredContent"]
    assert result["total"] == 2
    assert [item["project_id"] for item in result["requests"]] == [30, 10]
    assert pending(review, project_id=10)["structuredContent"]["total"] == 1


@pytest.mark.parametrize("user_id", [7, 10])
def test_unassigned_members_do_not_see_others_pending_requests(review, user_id):
    login(review, user_id)
    for arguments in ({}, {"project_id": 10}):
        result = pending(review, **arguments)
        assert not result.get("isError"), result
        assert result["structuredContent"]["requests"] == []
        assert result["structuredContent"]["total"] == 0


@pytest.mark.parametrize("tool", ["pending", "detail"])
@pytest.mark.parametrize(
    "scopes", [["mcp:connect"], ["mcp:connect", "documents:upload", "documents:submit"]]
)
def test_review_requires_document_read_scope(review, tool, scopes):
    login(review, scopes=scopes)
    result = pending(review) if tool == "pending" else detail(review)
    assert result.get("isError"), result
    assert result["structuredContent"]["status_code"] == 403


@pytest.mark.parametrize(
    "identity,detail_code", [("other_team", 403), ("foreign", 404), ("removed", 404)]
)
def test_review_uses_current_membership_company_and_visibility(
    review, identity, detail_code
):
    if identity == "other_team":
        login(review, user_id=10)
    elif identity == "foreign":
        login(review, user_id=9, company_id=4)
    else:
        db = review.files.connection.database.session
        db.execute(
            update(ProjectMember)
            .where(ProjectMember.project_member_id == 81)
            .values(is_deleted=YN.Y)
        )
        db.commit()
    result = detail(review)
    assert result.get("isError"), result
    assert result["structuredContent"]["status_code"] == detail_code
    result = pending(review)
    assert not result.get("isError"), result
    assert result["structuredContent"]["total"] == 0
    if identity != "other_team":
        assert pending(review, project_id=10)["structuredContent"]["status_code"] == 404


@pytest.mark.parametrize("change", ["role", "assignee", "deleted_document"])
def test_pending_list_rechecks_current_role_assignee_and_document(review, change):
    assert pending(review)["structuredContent"]["total"] == 1
    db = review.files.connection.database.session
    if change == "role":
        db.execute(
            update(ProjectMember)
            .where(ProjectMember.project_member_id == 81)
            .values(role=ProjectMemberRole.MEMBER)
        )
    elif change == "assignee":
        db.execute(
            update(ProjectMember)
            .where(ProjectMember.project_member_id == 101)
            .values(role=ProjectMemberRole.PL, project_team_id=11)
        )
        db.execute(
            update(DocumentApproval)
            .where(DocumentApproval.approval_id == review.pending["approval_id"])
            .values(to_user_id=101)
        )
    else:
        db.execute(
            update(Document)
            .where(Document.document_id == review.pending["document_id"])
            .values(is_deleted=YN.Y)
        )
    db.commit()
    assert pending(review)["structuredContent"]["total"] == 0


@pytest.mark.parametrize("missing", ["version", "snapshot"])
def test_detail_reports_missing_version_or_analysis_snapshot(review, missing):
    version_id = 999999 if missing == "version" else review.files.version_id
    result = detail(review, version_id)
    assert result.get("isError"), result
    assert result["structuredContent"]["status_code"] == 404


def test_decision_updates_pending_list_and_head_view_audit_channel(review):
    db = review.files.connection.database
    review.files.portal.call(
        service.approve_document, db.db, review.pending["approval_id"], db.other
    )
    assert pending(review)["structuredContent"]["total"] == 0
    review.delivery.reset_mock()
    for _ in range(2):
        result = detail(review)
        assert not result.get("isError"), result
        assert result["structuredContent"]["approval_status"] == "APPROVED"
        assert result["structuredContent"]["version_number"] == 2
    views = list(
        db.session.scalars(select(AuditLog).where(AuditLog.action == AuditAction.VIEW))
    )
    assert len(views) == 1
    assert views[0].channel == AuditChannel.MCP
    assert views[0].actor_user_id == 8
    review.delivery.assert_not_awaited()


@pytest.mark.parametrize("tool,status,action", [
    ("approve_document", ApprovalStatus.APPROVED, AuditAction.APPROVE),
    ("reject_document", ApprovalStatus.REJECTED, AuditAction.REJECT),
])
def test_mcp_decision_reuses_service_and_records_audit(review, tool, status, action):
    login(review, scopes=["mcp:connect", "documents:read", "documents:approve"])
    db = review.files.connection.database.session
    old_head = db.get(Document, review.pending["document_id"]).head_version_id
    kwargs = {"reject_reason": "  수정이 필요합니다  "} if tool == "reject_document" else {}
    result = call(review.files.connection, tool, approval_id=review.pending["approval_id"], **kwargs)
    assert not result.get("isError"), result
    assert result["structuredContent"]["status"] == status.value
    db.expire_all()
    approval = db.get(DocumentApproval, review.pending["approval_id"])
    version = db.get(DocumentVersion, review.pending["version_id"])
    document = db.get(Document, review.pending["document_id"])
    assert approval.status == status and approval.decided_at is not None
    if tool == "approve_document":
        assert document.head_version_id == version.version_id
        assert version.version_number == 2
    else:
        assert document.head_version_id == old_head
        assert version.s3_path is None and version.version_number is None
        assert approval.reject_reason == "수정이 필요합니다"
    assert pending(review)["structuredContent"]["total"] == 0
    logs = list(db.scalars(select(AuditLog).where(AuditLog.action == action)))
    assert len(logs) == 1
    assert logs[0].channel == AuditChannel.MCP and logs[0].actor_user_id == 8
    review.delivery.assert_awaited()
    count = db.scalar(select(func.count()).select_from(Notification))
    review.delivery.reset_mock()
    repeated = call(review.files.connection, tool, approval_id=approval.approval_id, **kwargs)
    assert repeated.get("isError") and repeated["structuredContent"]["status_code"] == 409
    assert db.scalar(select(func.count()).select_from(Notification)) == count
    assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == action)) == 1
    review.delivery.assert_not_awaited()


@pytest.mark.parametrize("tool", ["approve_document", "reject_document"])
@pytest.mark.parametrize("failure,code", [
    ("scope", 403), ("other_user", 403), ("role", 403),
    ("membership", 403), ("company", 404), ("missing", 404),
])
def test_mcp_decision_rejects_unauthorized_or_missing_request(review, tool, failure, code):
    login(review, scopes=["mcp:connect", "documents:approve"])
    db = review.files.connection.database.session
    approval_id = review.pending["approval_id"]
    if failure == "scope":
        login(review, scopes=["mcp:connect", "documents:read", "documents:submit"])
    elif failure == "other_user":
        login(review, user_id=10, scopes=["mcp:connect", "documents:approve"])
    elif failure in ("role", "membership"):
        values = {"role": ProjectMemberRole.MEMBER} if failure == "role" else {"is_deleted": YN.Y}
        db.execute(update(ProjectMember).where(ProjectMember.project_member_id == 81).values(**values))
        db.commit()
    elif failure == "company":
        db.execute(update(Project).where(Project.project_id == 10).values(company_id=4))
        db.commit()
    else:
        approval_id = 999999
    kwargs = {"reject_reason": "수정 필요"} if tool == "reject_document" else {}
    result = call(review.files.connection, tool, approval_id=approval_id, **kwargs)
    assert result.get("isError"), result
    assert result["structuredContent"]["status_code"] == code
    db.expire_all()
    assert db.get(DocumentApproval, review.pending["approval_id"]).status == ApprovalStatus.PENDING
    assert db.scalar(select(func.count()).select_from(AuditLog)) == 1
    review.delivery.assert_not_awaited()


def test_mcp_reject_requires_nonblank_reason(review):
    login(review, scopes=["mcp:connect", "documents:approve"])
    result = call(review.files.connection, "reject_document", approval_id=review.pending["approval_id"], reject_reason="   ")
    assert result.get("isError"), result
    assert result["structuredContent"]["status_code"] == 400
    db = review.files.connection.database.session
    assert db.get(DocumentApproval, review.pending["approval_id"]).status == ApprovalStatus.PENDING
    review.delivery.assert_not_awaited()
