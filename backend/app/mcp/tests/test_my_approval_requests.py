"""내 제출본 승인 상태: 실제 MCP·OAuth·프로젝트 권한·기존 제출 조회 SQL 검증."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update

from app.assistant import nodes
from app.core.enums import YN, ApprovalStatus, DocumentGrade
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.mcp.tests.test_documents import call
from app.mcp.tests.test_documents import files as files  # noqa: PLC0414
from app.mcp.tools import search as mcp_search
from app.projects.models import Project, ProjectMember, ProjectMemberRole, ProjectTeam


@pytest.fixture
def own(files, monkeypatch):
    connection = files.connection
    db = connection.database.session
    versions = {}
    approvals = {}
    for index, status in enumerate(ApprovalStatus):
        document = Document(project_id=10)
        db.add(document)
        db.flush()
        version = DocumentVersion(
            document_id=document.document_id,
            project_team_id=11,
            upload_user=71,
            version_number=2 if status == ApprovalStatus.APPROVED else None,
            name=f"내 요청-{status.value}.pdf",
            document_grade=DocumentGrade.TEAM_PRIVATE,
        )
        db.add(version)
        db.flush()
        created = datetime(2026, 12, 18, 1, tzinfo=UTC) + timedelta(hours=index)
        approval = DocumentApproval(
            version_id=version.version_id,
            from_user_id=71,
            to_user_id=81,
            status=status,
            created_at=created,
            decided_at=None
            if status == ApprovalStatus.PENDING
            else created + timedelta(minutes=1),
            reject_reason="수정이 필요합니다"
            if status == ApprovalStatus.REJECTED
            else None,
        )
        db.add(approval)
        db.flush()
        if status == ApprovalStatus.APPROVED:
            document.head_version_id = version.version_id
        versions[status] = version
        approvals[status] = approval
    db.commit()
    connection.token, connection.token_id = connection.database.issue_token(
        scopes=["mcp:connect", "documents:read"],
    )
    graph = AsyncMock(side_effect=AssertionError("승인 상태 조회가 graph를 호출함"))
    llm = AsyncMock(side_effect=AssertionError("승인 상태 조회가 LLM을 호출함"))
    monkeypatch.setattr(mcp_search.graph, "ainvoke", graph)
    monkeypatch.setattr(nodes.llm, "answer", llm)
    yield SimpleNamespace(
        files=files, db=db, versions=versions, approvals=approvals, graph=graph, llm=llm
    )
    graph.assert_not_awaited()
    llm.assert_not_awaited()


def request(own, **kwargs):
    return call(own.files.connection, "list_my_approval_requests", **kwargs)


@pytest.mark.parametrize("project_id", [None, 10])
def test_lists_only_own_requests_with_current_db_status(own, project_id):
    result = request(own, **({"project_id": project_id} if project_id else {}))
    assert not result.get("isError"), result
    data = result["structuredContent"]
    assert data["count"] == 4 and data["has_more"] is False
    assert {item["approval_status"] for item in data["requests"]} == {
        s.value for s in ApprovalStatus
    }
    assert [item["approval_id"] for item in data["requests"]] == sorted(
        [approval.approval_id for approval in own.approvals.values()],
        reverse=True,
    )
    approved = next(item for item in data["requests"] if item["is_approved"])
    assert approved["approval_status"] == "APPROVED" and approved["version_number"] == 2
    assert approved["approval_status_label"] == "승인"
    assert approved["project_name"] == "my project"
    pending = next(
        item for item in data["requests"] if item["approval_status"] == "PENDING"
    )
    assert pending["version_number"] is None and pending["decided_at"] is None
    rejected = next(
        item for item in data["requests"] if item["approval_status"] == "REJECTED"
    )
    assert rejected["reject_reason"] == "수정이 필요합니다"
    assert all(item["requested_at"].endswith("+00:00") for item in data["requests"])
    assert all(item["approver"] == "user-8" for item in data["requests"])
    assert "s3_path" not in str(data) and "summary" not in str(data)


@pytest.mark.parametrize("status", list(ApprovalStatus))
def test_filters_status_and_document_name_without_llm(own, status):
    result = request(
        own, project_id=10, status=status.value, document_name="  내 요청  "
    )
    assert not result.get("isError"), result
    rows = result["structuredContent"]["requests"]
    assert (
        len(rows) == 1 and rows[0]["approval_id"] == own.approvals[status].approval_id
    )


def test_empty_result_is_not_reported_as_rejected(own):
    result = request(own, document_name="존재하지 않는 문서")
    assert not result.get("isError"), result
    assert result["structuredContent"]["requests"] == []
    assert result["structuredContent"]["count"] == 0


def test_observes_status_changes_and_does_not_change_approval_rows(own):
    approval = own.approvals[ApprovalStatus.PENDING]
    own.db.execute(
        update(DocumentApproval)
        .where(DocumentApproval.approval_id == approval.approval_id)
        .values(
            status=ApprovalStatus.REJECTED,
            reject_reason="다시 제출해주세요",
            decided_at=datetime.now(UTC),
        )
    )
    own.db.commit()
    before = list(
        own.db.execute(
            select(
                DocumentApproval.approval_id,
                DocumentApproval.status,
                DocumentApproval.reject_reason,
            )
        )
    )
    result = request(own, document_name="PENDING")
    row = result["structuredContent"]["requests"][0]
    assert (
        row["approval_status"] == "REJECTED"
        and row["reject_reason"] == "다시 제출해주세요"
    )
    own.db.expire_all()
    assert (
        list(
            own.db.execute(
                select(
                    DocumentApproval.approval_id,
                    DocumentApproval.status,
                    DocumentApproval.reject_reason,
                )
            )
        )
        == before
    )


def test_limit_and_has_more_do_not_claim_complete_result(own):
    data = request(own, limit=2)["structuredContent"]
    assert data["count"] == 2 and data["limit"] == 2 and data["has_more"] is True
    assert "total" not in data


def test_approver_sees_their_own_submissions_only(own):
    connection = own.files.connection
    connection.token, connection.token_id = connection.database.issue_token(
        user_id=8,
        scopes=["mcp:connect", "documents:read"],
    )
    result = request(own)
    rows = result["structuredContent"]["requests"]
    assert len(rows) == 1 and rows[0]["version_id"] == own.files.version_id
    assert rows[0]["approval_id"] not in {a.approval_id for a in own.approvals.values()}


@pytest.mark.parametrize("change", ["foreign", "nonmember", "deleted_member"])
def test_rejects_inaccessible_project(own, change):
    project_id = 20 if change == "foreign" else 10
    if change != "foreign":
        own.db.execute(
            update(ProjectMember)
            .where(ProjectMember.project_member_id == 71)
            .values(
                **(
                    {"is_deleted": YN.Y}
                    if change == "deleted_member"
                    else {"project_id": 20}
                ),
            )
        )
        own.db.commit()
    result = request(own, project_id=project_id)
    assert result.get("isError") and result["structuredContent"]["status_code"] == 404
    if change == "deleted_member":
        assert request(own)["structuredContent"]["requests"] == []


def test_read_scope_is_required_even_with_search_or_submit_scope(own):
    connection = own.files.connection
    connection.token, connection.token_id = connection.database.issue_token(
        scopes=["mcp:connect", "search:read", "documents:submit"],
    )
    result = request(own)
    assert result.get("isError") and result["structuredContent"]["status_code"] == 403


def test_all_projects_merge_newest_requests_and_respect_project_filter(own):
    db = own.db
    db.add(Project(project_id=30, company_id=3, name="second project"))
    db.flush()
    db.add(ProjectTeam(project_team_id=31, project_id=30, name="second team"))
    db.flush()
    db.add(
        ProjectMember(
            project_member_id=301,
            project_id=30,
            user_id=7,
            project_team_id=31,
            role=ProjectMemberRole.MEMBER,
        )
    )
    db.add(
        ProjectMember(
            project_member_id=302,
            project_id=30,
            user_id=8,
            project_team_id=31,
            role=ProjectMemberRole.PL,
        )
    )
    db.flush()
    doc = Document(project_id=30)
    db.add(doc)
    db.flush()
    version = DocumentVersion(
        document_id=doc.document_id,
        project_team_id=31,
        upload_user=301,
        name="second.pdf",
        document_grade=DocumentGrade.TEAM_PRIVATE,
    )
    db.add(version)
    db.flush()
    approval = DocumentApproval(
        version_id=version.version_id,
        from_user_id=301,
        to_user_id=302,
        status=ApprovalStatus.PENDING,
        created_at=datetime(2026, 12, 19, tzinfo=UTC),
    )
    db.add(approval)
    db.commit()
    data = request(own, limit=1)["structuredContent"]
    assert data["requests"][0]["project_id"] == 30 and data["has_more"] is True
    assert request(own, project_id=10)["structuredContent"]["count"] == 4


@pytest.mark.parametrize(
    "kwargs",
    [{"document_name": "   "}, {"limit": 0}, {"limit": 101}, {"status": "UNKNOWN"}],
)
def test_invalid_filters_are_rejected(own, kwargs):
    result = request(own, **kwargs)
    assert result.get("isError"), result
