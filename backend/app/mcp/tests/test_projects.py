"""기본 연결 권한으로 본인 소속 프로젝트만 조회하는 실제 MCP 도구를 검증한다."""

import pytest
from sqlalchemy import JSON, text, update

from app.core.enums import YN
from app.db.base import Base
from app.mcp.tests.test_documents import call
from app.mcp.tests.test_server import rpc
from app.organizations.models import User
from app.projects.models import (
    Project,
    ProjectMember,
    ProjectMemberRole,
    ProjectStatus,
    ProjectTeam,
)


@pytest.fixture
def projects(connection, monkeypatch):
    db = connection.database
    monkeypatch.setattr(ProjectTeam.__table__.c.keywords, "type", JSON())
    for index in ProjectMember.__table__.indexes:
        if index.name == "uq_project_member_pm":
            monkeypatch.setitem(
                index.dialect_options["sqlite"], "where", text("role = 'PM'")
            )
    Base.metadata.create_all(
        db.engine,
        tables=[Project.__table__, ProjectTeam.__table__, ProjectMember.__table__],
    )
    db.session.add_all(
        [
            Project(project_id=10, company_id=3, name="진행 프로젝트"),
            Project(project_id=11, company_id=3, name="다른 사람 프로젝트"),
            Project(
                project_id=12,
                company_id=3,
                name="종료 프로젝트",
                status=ProjectStatus.END,
            ),
            Project(project_id=20, company_id=4, name="다른 회사 프로젝트"),
        ]
    )
    db.session.flush()
    db.session.add_all(
        [
            ProjectTeam(project_team_id=13, project_id=12, name="내 팀"),
            ProjectTeam(project_team_id=21, project_id=20, name="다른 회사 팀"),
        ]
    )
    db.session.flush()
    db.session.add_all(
        [
            ProjectMember(project_id=10, user_id=7, role=ProjectMemberRole.PM),
            ProjectMember(project_id=11, user_id=8, role=ProjectMemberRole.PM),
            ProjectMember(
                project_id=12,
                user_id=7,
                project_team_id=13,
                role=ProjectMemberRole.MEMBER,
            ),
            # 잘못된 회사간 멤버십이 있어도 사용자 회사 조건을 반드시 적용한다.
            ProjectMember(
                project_id=20,
                user_id=7,
                project_team_id=21,
                role=ProjectMemberRole.MEMBER,
            ),
        ]
    )
    db.session.commit()
    return connection


def test_lists_only_own_company_memberships_with_connect_scope(projects):
    result = call(projects, "list_my_projects")
    assert not result.get("isError"), result
    items = {
        item["project_id"]: item for item in result["structuredContent"]["projects"]
    }
    assert set(items) == {10, 12}
    assert items[10]["name"] == "진행 프로젝트"
    assert items[10]["my_role"] == "PM"
    assert items[10]["status"] == "START"
    assert items[10]["created_at"]
    assert items[12]["status"] == "END"
    assert items[12]["my_role"] == "MEMBER"


def test_removed_memberships_are_excluded(projects):
    db = projects.database
    db.session.execute(
        update(ProjectMember)
        .where(ProjectMember.project_id == 12)
        .values(is_deleted=YN.Y)
    )
    db.session.commit()
    result = call(projects, "list_my_projects")
    assert [item["project_id"] for item in result["structuredContent"]["projects"]] == [
        10
    ]


def test_no_memberships_returns_empty_list(projects):
    projects.token, _ = projects.database.issue_token(user_id=9, company_id=4)
    assert call(projects, "list_my_projects")["structuredContent"]["projects"] == []


def test_company_change_invalidates_old_connection(projects):
    db = projects.database
    db.session.execute(update(User).where(User.user_id == 7).values(company_id=4))
    db.session.commit()
    response = rpc(projects, "tools/call", {"name": "list_my_projects", "arguments": {}})
    assert response.status_code == 401


def test_anonymous_request_is_rejected(projects):
    response = rpc(
        projects,
        "tools/call",
        {"name": "list_my_projects", "arguments": {}},
        token=False,
    )
    assert response.status_code == 401


def test_project_tool_has_no_user_id_input_and_is_read_only(projects):
    tools = rpc(projects).json()["result"]["tools"]
    tool = next(item for item in tools if item["name"] == "list_my_projects")
    assert tool["inputSchema"].get("properties", {}) == {}
    assert tool["annotations"]["readOnlyHint"] is True
    assert tool["annotations"]["destructiveHint"] is False
