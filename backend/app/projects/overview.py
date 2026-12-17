"""PM·PMO 전체 현황 (GET /projects/{project_id}/overview).

PM·PMO는 업데이트 알림을 받지 않는 대신 이 화면에서 프로젝트 문서 현황을 한 번에 본다.
- 문서: 보이는 문서(팀 내부 문서는 조회자 팀 것만)의 HEAD·승인 대기·마지막 변경 알림 응답
- 알림: 변경 알림(DOCUMENT_CHANGE) 중 아직 응답하지 않은 것. 리마인드가 나간 건 따로 센다
"""

from collections import defaultdict
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.enums import (
    YN,
    ApprovalMode,
    ApprovalStatus,
    DocumentGrade,
    NotificationType,
)
from app.core.exceptions import ForbiddenError
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.notifications.models import Notification
from app.organizations.models import User
from app.projects import repository as project_repo
from app.projects.models import ProjectMember, ProjectMemberRole, ProjectTeam
from app.projects.schemas import (
    OverviewDocument,
    OverviewStats,
    OverviewTeam,
    OverviewTeamResponse,
    ProjectOverviewResponse,
)
from app.projects.service import get_my_project

# PM 외에 전체 현황을 볼 수 있는 팀 (감사 로그의 AUDIT_VIEWER_TEAM과 같은 기준)
OVERVIEW_VIEWER_TEAM = "PMO"
NO_TEAM = "PM 문서"
NO_RECIPIENT_TEAM = "소속 팀 없음"
# "오늘 처리"의 하루 기준
KST = ZoneInfo("Asia/Seoul")


async def _ensure_can_view(db: AsyncSession, current_user: User, project_id: int) -> ProjectMember:
    """PM·PMO 팀만 본다. 프로젝트 멤버가 아니면 404."""
    _, member = await get_my_project(db, current_user, project_id)
    if member.role == ProjectMemberRole.PM:
        return member
    if member.project_team_id is not None:
        team = await project_repo.get_project_team(db, project_id, member.project_team_id)
        if team is not None and team.name == OVERVIEW_VIEWER_TEAM:
            return member
    raise ForbiddenError("전체 현황은 PM·PMO만 볼 수 있습니다.")


def _visible(version, viewer: ProjectMember):
    # 문서 목록(GET /documents)과 같은 규칙: 팀 내부 문서는 그 팀 사람만 본다
    return or_(
        version.document_grade != DocumentGrade.TEAM_PRIVATE,
        version.project_team_id == viewer.project_team_id,
    )


# ---------- 조회 ----------


async def _head_documents(db: AsyncSession, project_id: int, viewer: ProjectMember):
    """HEAD 버전, 팀 이름, 제출자 이름, 승인 시각(승인 행이 없던 옛 데이터는 None)."""
    uploader = aliased(ProjectMember)
    return (
        await db.execute(
            select(
                Document,
                DocumentVersion,
                ProjectTeam.name,
                User.name,
                DocumentApproval.decided_at,
            )
            .join(DocumentVersion, Document.head_version_id == DocumentVersion.version_id)
            .outerjoin(ProjectTeam, DocumentVersion.project_team_id == ProjectTeam.project_team_id)
            .join(uploader, DocumentVersion.upload_user == uploader.project_member_id)
            .join(User, uploader.user_id == User.user_id)
            .outerjoin(DocumentApproval, DocumentApproval.version_id == DocumentVersion.version_id)
            .where(
                Document.project_id == project_id,
                Document.is_deleted == YN.N,
                _visible(DocumentVersion, viewer),
            )
        )
    ).all()


async def _pending_approvals(db: AsyncSession, project_id: int, viewer: ProjectMember):
    """승인 대기 건과 승인권자·제출자 이름. HEAD 없이 처음 제출된 문서도 여기서 잡힌다."""
    approver = aliased(ProjectMember)
    approver_user = aliased(User)
    uploader = aliased(ProjectMember)
    uploader_user = aliased(User)
    return (
        await db.execute(
            select(
                Document,
                DocumentVersion,
                DocumentApproval,
                ProjectTeam.name,
                approver_user.name,
                uploader_user.name,
            )
            .select_from(DocumentApproval)
            .join(DocumentVersion, DocumentApproval.version_id == DocumentVersion.version_id)
            .join(Document, DocumentVersion.document_id == Document.document_id)
            .outerjoin(ProjectTeam, DocumentVersion.project_team_id == ProjectTeam.project_team_id)
            .join(approver, DocumentApproval.to_user_id == approver.project_member_id)
            .join(approver_user, approver.user_id == approver_user.user_id)
            .join(uploader, DocumentVersion.upload_user == uploader.project_member_id)
            .join(uploader_user, uploader.user_id == uploader_user.user_id)
            .where(
                Document.project_id == project_id,
                Document.is_deleted == YN.N,
                DocumentApproval.status == ApprovalStatus.PENDING,
                _visible(DocumentVersion, viewer),
            )
            .order_by(DocumentApproval.approval_id)
        )
    ).all()


async def _decided_normal_approvals(db: AsyncSession, project_id: int):
    """평균 승인 일수 재료. 자기 승인·승인 생략·경미 자동 반영은 바로 끝나서 뺀다."""
    return (
        await db.execute(
            select(DocumentApproval.created_at, DocumentApproval.decided_at)
            .join(DocumentVersion, DocumentApproval.version_id == DocumentVersion.version_id)
            .join(Document, DocumentVersion.document_id == Document.document_id)
            .where(
                Document.project_id == project_id,
                Document.is_deleted == YN.N,
                DocumentApproval.approval_mode == ApprovalMode.NORMAL,
                DocumentApproval.status.in_([ApprovalStatus.APPROVED, ApprovalStatus.REJECTED]),
                DocumentApproval.decided_at.is_not(None),
            )
        )
    ).all()


async def _latest_change_responses(db: AsyncSession, project_id: int):
    """문서별 마지막 변경 알림의 수신 팀별 (문서, 팀 이름, 수신자 수, 응답 수)."""
    latest = (
        select(
            DocumentVersion.document_id,
            func.max(Notification.approval_id).label("approval_id"),
        )
        .join(DocumentApproval, DocumentApproval.approval_id == Notification.approval_id)
        .join(DocumentVersion, DocumentApproval.version_id == DocumentVersion.version_id)
        .where(
            Notification.project_id == project_id,
            Notification.type == NotificationType.DOCUMENT_CHANGE,
        )
        .group_by(DocumentVersion.document_id)
        .subquery()
    )
    return (
        await db.execute(
            select(
                latest.c.document_id,
                ProjectTeam.name,
                func.count(Notification.notification_id),
                func.count(Notification.response),
            )
            .select_from(Notification)
            .join(latest, latest.c.approval_id == Notification.approval_id)
            .join(ProjectMember, ProjectMember.project_member_id == Notification.to_user_id)
            .outerjoin(ProjectTeam, ProjectTeam.project_team_id == ProjectMember.project_team_id)
            .where(Notification.type == NotificationType.DOCUMENT_CHANGE)
            .group_by(latest.c.document_id, ProjectTeam.project_team_id, ProjectTeam.name)
            .order_by(latest.c.document_id, ProjectTeam.name)
        )
    ).all()


async def _unread_by_team(db: AsyncSession, project_id: int):
    """응답하지 않은 변경 알림을 수신자 팀별로 (팀 id, 미응답 수, 리마인드 나간 수).

    지금 멤버인 사람과 삭제되지 않은 문서만 센다 (리마인드 대상과 같은 범위).
    """
    return (
        await db.execute(
            select(
                ProjectMember.project_team_id,
                func.count(Notification.notification_id),
                func.count(Notification.reminded_at),
            )
            .select_from(Notification)
            .join(ProjectMember, ProjectMember.project_member_id == Notification.to_user_id)
            .join(DocumentApproval, DocumentApproval.approval_id == Notification.approval_id)
            .join(DocumentVersion, DocumentApproval.version_id == DocumentVersion.version_id)
            .join(Document, DocumentVersion.document_id == Document.document_id)
            .where(
                Notification.project_id == project_id,
                Notification.type == NotificationType.DOCUMENT_CHANGE,
                Notification.is_read == YN.N,
                ProjectMember.is_deleted == YN.N,
                Document.is_deleted == YN.N,
            )
            .group_by(ProjectMember.project_team_id)
        )
    ).all()


# ---------- 조립 ----------


async def _member_count(db: AsyncSession, project_id: int) -> int:
    """참여 인원 (PM 포함, 빠진 멤버 제외)."""
    return (
        await db.scalar(
            select(func.count(ProjectMember.project_member_id)).where(
                ProjectMember.project_id == project_id,
                ProjectMember.is_deleted == YN.N,
            )
        )
    ) or 0


def _decided_today(rows: list[tuple[datetime, datetime]]) -> int:
    today = datetime.now(KST).date()
    return sum(1 for _, decided in rows if _as_aware(decided).astimezone(KST).date() == today)


def _as_aware(value: datetime) -> datetime:
    # SQLite 테스트는 시간대 없이 돌려준다 (운영 PostgreSQL은 timestamptz)
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _avg_days(rows: list[tuple[datetime, datetime]]) -> float | None:
    if not rows:
        return None
    seconds = sum((decided - created).total_seconds() for created, decided in rows)
    return round(seconds / len(rows) / 86400, 1)


async def get_project_overview(
    db: AsyncSession, current_user: User, project_id: int
) -> ProjectOverviewResponse:
    viewer = await _ensure_can_view(db, current_user, project_id)

    heads = await _head_documents(db, project_id, viewer)
    pendings = await _pending_approvals(db, project_id, viewer)
    read_rows = await _latest_change_responses(db, project_id)
    unread_rows = await _unread_by_team(db, project_id)

    read_counts: dict[int, list[OverviewTeamResponse]] = defaultdict(list)
    for document_id, team_name, total, responded in read_rows:
        read_counts[document_id].append(
            OverviewTeamResponse(
                team=team_name or NO_RECIPIENT_TEAM, responded=responded, total=total
            )
        )

    # 한 문서에 승인 대기는 하나뿐이지만, 혹시 여럿이면 가장 최근 요청(마지막 행)을 보여 준다
    pending_by_doc = {row[0].document_id: row for row in pendings}

    documents: dict[int, OverviewDocument] = {}
    team_of_document: dict[int, int | None] = {}
    for document, version, team_name, submitter_name, approved_at in heads:
        documents[document.document_id] = OverviewDocument(
            document_id=document.document_id,
            name=version.name,
            team=team_name or NO_TEAM,
            head_version=version.version_number,
            head_version_id=version.version_id,
            submitter=submitter_name,
            approved_at=approved_at,
            approval_policy="REQUIRED" if document.need_approval == YN.Y else "SKIP",
            state="HEAD",
            updated_at=version.created_at,
            read_counts=read_counts.get(document.document_id, []),
        )
        team_of_document[document.document_id] = version.project_team_id

    for document, version, approval, team_name, approver_name, submitter_name in (
        pending_by_doc.values()
    ):
        row = documents.get(document.document_id)
        if row is None:
            # 아직 HEAD가 없는 첫 제출
            row = OverviewDocument(
                document_id=document.document_id,
                name=version.name,
                team=team_name or NO_TEAM,
                approval_policy="REQUIRED" if document.need_approval == YN.Y else "SKIP",
                state="HEAD",
                updated_at=approval.created_at,
                read_counts=read_counts.get(document.document_id, []),
            )
            documents[document.document_id] = row
            team_of_document[document.document_id] = version.project_team_id
        row.state = "PENDING_APPROVAL"
        row.pending_version_id = version.version_id
        row.approver = approver_name
        row.submitter = submitter_name  # 대기 중인 제출을 올린 사람
        row.requested_at = approval.created_at

    document_count: dict[int | None, int] = defaultdict(int)
    for team_id in team_of_document.values():
        document_count[team_id] += 1

    unread = {team_id: (count, reminded) for team_id, count, reminded in unread_rows}

    pls: dict[int, list[str]] = defaultdict(list)
    for member, user in await project_repo.get_project_pls_with_users(db, project_id):
        pls[member.project_team_id].append(user.name)

    teams = [
        OverviewTeam(
            project_team_id=team.project_team_id,
            name=team.name,
            leader_names=pls.get(team.project_team_id, []),
            member_count=member_count,
            document_count=document_count.get(team.project_team_id, 0),
            unread_alerts=unread.get(team.project_team_id, (0, 0))[0],
            overdue_alerts=unread.get(team.project_team_id, (0, 0))[1],
        )
        for team, member_count in await project_repo.get_project_teams_with_counts(db, project_id)
    ]

    decided = await _decided_normal_approvals(db, project_id)
    return ProjectOverviewResponse(
        stats=OverviewStats(
            head_documents=len(heads),
            pending_approvals=len(pending_by_doc),
            avg_approval_days=_avg_days(decided),
            decided_today=_decided_today(decided),
            member_count=await _member_count(db, project_id),
            unread_alerts=sum(count for count, _ in unread.values()),
            overdue_alerts=sum(reminded for _, reminded in unread.values()),
        ),
        teams=teams,
        documents=sorted(
            documents.values(),
            key=lambda d: (d.state != "PENDING_APPROVAL", -(d.requested_at or d.updated_at).timestamp()),
        ),
    )
