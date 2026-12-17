from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.enums import (
    YN,
    ApprovalMode,
    ApprovalStatus,
    DocumentGrade,
    NotificationType,
)
from app.core.exceptions import ForbiddenError, NotFoundError
from app.db import models  # noqa: F401
from app.db.base import Base
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.notifications.models import Notification
from app.organizations.models import Company, User
from app.projects import overview
from app.projects.models import Project, ProjectMember, ProjectMemberRole, ProjectTeam

# 실행 날짜와 겹치지 않게 지난 날짜로 고정 ("오늘 처리" 계산이 흔들리지 않도록)
NOW = datetime(2025, 1, 6, 9, 0, tzinfo=UTC)


class ReadSession:
    def __init__(self, session):
        self.session = session

    async def get(self, model, ident, **kwargs):
        return self.session.get(model, ident, **kwargs)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def execute(self, statement):
        return self.session.execute(statement)


@pytest.fixture
def database(sqlite_schema):
    """팀 A(PL 1명·멤버 2명), 팀 B(멤버 1명), PMO(멤버 1명), 팀 없는 PM.

    문서
    1 팀 A, HEAD v2, 마지막 변경 알림(승인 2)은 팀 A 2명 중 1명·팀 B 1명 중 0명 응답
    2 팀 B, HEAD v1, v2 승인 대기 (승인권자 PM)
    3 팀 A, HEAD 없이 첫 제출 승인 대기 (승인권자 PL)
    4 팀 B 내부 문서 (PM·PMO에게는 보이지 않는다)
    5 삭제된 문서
    """
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Company(company_id=1, email_domain="example.com"))
        session.flush()
        users = {1: "PM", 2: "PL A", 3: "멤버 A", 4: "멤버 B", 5: "PMO 사람", 6: "남"}
        session.add_all(
            User(user_id=i, company_id=1, name=n, email=f"{i}@example.com", password_hash="x")
            for i, n in users.items()
        )
        session.flush()
        session.add_all(
            [Project(project_id=1, company_id=1, name="p"), Project(project_id=2, company_id=1, name="q")]
        )
        session.flush()
        session.add_all(
            [
                ProjectTeam(project_team_id=1, project_id=1, name="팀 A"),
                ProjectTeam(project_team_id=2, project_id=1, name="팀 B"),
                ProjectTeam(project_team_id=3, project_id=1, name="PMO"),
            ]
        )
        session.flush()
        session.add_all(
            [
                ProjectMember(project_member_id=1, project_id=1, user_id=1, role=ProjectMemberRole.PM),
                ProjectMember(project_member_id=2, project_id=1, project_team_id=1, user_id=2, role=ProjectMemberRole.PL),
                ProjectMember(project_member_id=3, project_id=1, project_team_id=1, user_id=3),
                ProjectMember(project_member_id=4, project_id=1, project_team_id=2, user_id=4),
                ProjectMember(project_member_id=5, project_id=1, project_team_id=3, user_id=5),
            ]
        )
        session.flush()
        session.add_all(Document(document_id=i, project_id=1, is_deleted=YN.Y if i == 5 else YN.N) for i in range(1, 6))
        session.flush()

        def version(version_id, document_id, team, number, grade=DocumentGrade.PROJECT_PRIVATE):
            session.add(
                DocumentVersion(
                    version_id=version_id, document_id=document_id, project_team_id=team,
                    name=f"문서 {document_id}", upload_user=2, version_number=number,
                    document_grade=grade, created_at=NOW - timedelta(days=version_id),
                )
            )

        version(1, 1, 1, 1)
        version(2, 1, 1, 2)
        version(3, 2, 2, 1)
        version(4, 2, 2, None)
        version(5, 3, 1, None)
        version(6, 4, 2, 1, DocumentGrade.TEAM_PRIVATE)
        version(7, 5, 1, 1)
        session.flush()
        for document_id, head in ((1, 2), (2, 3), (4, 6), (5, 7)):
            session.get(Document, document_id).head_version_id = head
        session.flush()

        def approval(approval_id, version_id, to, status, mode=ApprovalMode.NORMAL, days=None):
            session.add(
                DocumentApproval(
                    approval_id=approval_id, version_id=version_id, to_user_id=to,
                    from_user_id=3, status=status, approval_mode=mode, created_at=NOW,
                    decided_at=NOW + timedelta(days=days) if days is not None else None,
                )
            )

        approval(1, 1, 2, ApprovalStatus.APPROVED, days=1)
        approval(2, 2, 2, ApprovalStatus.APPROVED, days=2)
        approval(3, 3, 1, ApprovalStatus.APPROVED, ApprovalMode.SELF, days=0)  # 평균에서 뺀다
        approval(4, 4, 1, ApprovalStatus.PENDING)
        approval(5, 5, 2, ApprovalStatus.PENDING)
        session.flush()

        def notify(approval_id, to, response=None, reminded=False):
            session.add(
                Notification(
                    approval_id=approval_id, project_id=1, to_user_id=to, from_user_id=3,
                    title="변경", type=NotificationType.DOCUMENT_CHANGE, response=response,
                    is_read=YN.Y if response else YN.N,
                    reminded_at=NOW if reminded else None,
                )
            )

        notify(1, 4, "NEED_WORK")  # 이전 승인 건 — 마지막 알림이 아니라서 읽음 집계에서 빠진다
        notify(2, 2, "NOT_NEED")
        notify(2, 3, reminded=True)
        notify(2, 4)
        session.add(
            Notification(
                approval_id=4, project_id=1, to_user_id=1, from_user_id=3,
                title="승인 요청", type=NotificationType.APPROVAL_REQUEST,
            )
        )
        session.flush()
        yield ReadSession(session)
    engine.dispose()


def _user(user_id):
    return SimpleNamespace(user_id=user_id, company_id=1)


@pytest.mark.asyncio
async def test_pm_sees_documents_pending_and_latest_change_responses(database):
    result = await overview.get_project_overview(database, _user(1), 1)

    # 팀 B 내부 문서(4)와 삭제된 문서(5)는 빠지고, HEAD 없는 첫 제출(3)은 승인 대기로 들어온다
    assert [d.document_id for d in result.documents] == [2, 3, 1]
    by_id = {d.document_id: d for d in result.documents}
    assert (by_id[2].state, by_id[2].head_version, by_id[2].approver) == ("PENDING_APPROVAL", 1, "PM")
    assert by_id[2].pending_version_id == 4
    assert (by_id[3].head_version, by_id[3].head_version_id, by_id[3].approver) == (None, None, "PL A")
    assert (by_id[1].state, by_id[1].head_version, by_id[1].head_version_id) == ("HEAD", 2, 2)
    assert (by_id[1].submitter, by_id[1].approved_at.date()) == ("PL A", (NOW + timedelta(days=2)).date())
    assert (by_id[3].submitter, by_id[3].approved_at) == ("PL A", None)
    assert [(c.team, c.responded, c.total) for c in by_id[1].read_counts] == [("팀 A", 1, 2), ("팀 B", 0, 1)]
    assert by_id[2].read_counts == []

    assert result.stats.model_dump() == {
        "head_documents": 2,
        "pending_approvals": 2,
        "avg_approval_days": 1.5,
        "decided_today": 0,
        "member_count": 5,
        "unread_alerts": 2,
        "overdue_alerts": 1,
    }
    teams = {t.name: t for t in result.teams}
    assert (teams["팀 A"].leader_names, teams["팀 A"].member_count) == (["PL A"], 2)
    assert (teams["팀 A"].document_count, teams["팀 A"].unread_alerts) == (2, 1)
    assert (teams["팀 A"].overdue_alerts, teams["팀 B"].overdue_alerts) == (1, 0)
    assert (teams["팀 B"].document_count, teams["팀 B"].unread_alerts) == (1, 1)
    assert (teams["PMO"].document_count, teams["PMO"].unread_alerts) == (0, 0)


@pytest.mark.asyncio
async def test_pmo_team_can_view_but_pl_and_member_cannot(database):
    assert (await overview.get_project_overview(database, _user(5), 1)).stats.head_documents == 2
    for user_id in (2, 3):
        with pytest.raises(ForbiddenError):
            await overview.get_project_overview(database, _user(user_id), 1)
    # 프로젝트 멤버가 아니면 존재도 알려 주지 않는다
    with pytest.raises(NotFoundError):
        await overview.get_project_overview(database, _user(6), 1)
    with pytest.raises(NotFoundError):
        await overview.get_project_overview(database, _user(1), 2)


def test_decided_today_uses_korean_date():
    now = datetime.now(overview.KST)
    yesterday = now - timedelta(days=1)
    assert overview._decided_today([(yesterday, now), (yesterday, yesterday)]) == 1
