"""챗봇 도구 전용 읽기 쿼리. 다른 도메인 repository에 없는 조회만 둔다 (쓰기 없음).

권한 규칙은 documents.repository.list_head_documents와 같다:
같은 회사·프로젝트, 삭제되지 않은 문서, '팀 내부' 문서는 같은 팀만.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.enums import YN, ApprovalStatus, DocumentGrade, NotificationType
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.notifications.models import Notification
from app.organizations.models import User
from app.projects.models import Project, ProjectMember, ProjectTeam


def _readable(team_id: int | None):
    """'팀 내부' 문서는 같은 팀만. 팀이 없는 사용자(PM 등)는 팀 내부 문서를 보지 않는다."""
    if team_id is None:
        return DocumentVersion.document_grade != DocumentGrade.TEAM_PRIVATE
    return or_(
        DocumentVersion.document_grade != DocumentGrade.TEAM_PRIVATE,
        DocumentVersion.project_team_id == team_id,
    )


async def list_unanswered_change_notifications(
    db: AsyncSession, user: User, project_id: int, *, limit: int
):
    """내가 받고 아직 응답(작업 필요/작업 없음)하지 않은 변경 알림. 리마인드된 것이 위로 온다.

    (Notification, 문서 이름, 버전 번호) 목록과 전체 건수를 돌려준다.
    """
    me = (
        select(ProjectMember.project_member_id)
        .join(Project, Project.project_id == ProjectMember.project_id)
        .where(
            ProjectMember.user_id == user.user_id,
            ProjectMember.project_id == project_id,
            ProjectMember.is_deleted == YN.N,
            Project.company_id == user.company_id,
        )
    )
    base = (
        select(Notification, DocumentVersion.name, DocumentVersion.version_number)
        .join(DocumentApproval, DocumentApproval.approval_id == Notification.approval_id)
        .join(DocumentVersion, DocumentVersion.version_id == DocumentApproval.version_id)
        .join(Document, Document.document_id == DocumentVersion.document_id)
        .where(
            Notification.project_id == project_id,
            Notification.to_user_id.in_(me),
            Notification.type == NotificationType.DOCUMENT_CHANGE,
            Notification.response.is_(None),
            Document.is_deleted == YN.N,
        )
    )
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (
        await db.execute(
            base.order_by(
                func.coalesce(Notification.reminded_at, Notification.created_at).desc(),
                Notification.notification_id.desc(),
            ).limit(limit)
        )
    ).all()
    return rows, total or 0


async def list_approved_changes(
    db: AsyncSession,
    user: User,
    project_id: int,
    team_id: int | None,
    *,
    since: datetime | None,
    until: datetime | None,
    document_name: str | None,
    limit: int,
):
    """기간 안에 승인된 변경 (승인 시각 최신순).

    (DocumentApproval, DocumentVersion, 팀 이름, 기준 버전 번호, 지금 HEAD인지) 목록과 전체 건수.
    """
    base_version = aliased(DocumentVersion)
    base = (
        select(
            DocumentApproval,
            DocumentVersion,
            ProjectTeam.name.label("team_name"),
            base_version.version_number.label("base_version_number"),
            (Document.head_version_id == DocumentVersion.version_id).label("is_head"),
        )
        .join(DocumentVersion, DocumentVersion.version_id == DocumentApproval.version_id)
        .join(Document, Document.document_id == DocumentVersion.document_id)
        .join(Project, Project.project_id == Document.project_id)
        .outerjoin(ProjectTeam, ProjectTeam.project_team_id == DocumentVersion.project_team_id)
        .outerjoin(base_version, base_version.version_id == DocumentVersion.base_version_id)
        .where(
            Document.project_id == project_id,
            Project.company_id == user.company_id,
            Document.is_deleted == YN.N,
            DocumentApproval.status == ApprovalStatus.APPROVED,
            _readable(team_id),
        )
    )
    if since is not None:
        base = base.where(DocumentApproval.decided_at >= since)
    if until is not None:
        base = base.where(DocumentApproval.decided_at < until)
    if document_name:
        # %·_도 글자 그대로 찾는다
        base = base.where(
            func.lower(DocumentVersion.name).contains(document_name.lower(), autoescape=True)
        )
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (
        await db.execute(
            base.order_by(
                DocumentApproval.decided_at.desc(), DocumentApproval.approval_id.desc()
            ).limit(limit)
        )
    ).all()
    return rows, total or 0
