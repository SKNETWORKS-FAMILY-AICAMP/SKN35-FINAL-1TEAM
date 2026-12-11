from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import YN, ApprovalStatus, NotificationType
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.notifications.models import Notification
from app.notifications.schemas import NotificationCreate, NotificationResponseValue
from app.organizations.models import User
from app.projects.models import Project, ProjectMember, ProjectTeam


async def create_notification(
    db: AsyncSession, body: NotificationCreate
) -> Notification:
    notification = Notification(**body.model_dump())
    db.add(notification)
    await db.flush()
    await db.refresh(notification)
    return notification


async def create_notifications(
    db: AsyncSession, bodies: list[NotificationCreate]
) -> list[Notification]:
    notifications = [Notification(**body.model_dump()) for body in bodies]
    for notification in notifications:
        db.add(notification)
    if notifications:
        await db.flush()
        # column_property인 version_id와 서버 기본값을 일괄 조회한다.
        loaded = await db.scalars(
            select(Notification)
            .where(
                Notification.notification_id.in_(
                    [n.notification_id for n in notifications]
                )
            )
            .execution_options(populate_existing=True)
        )
        list(loaded)
    return notifications


async def get_team_recipients(
    db: AsyncSession,
    project_id: int,
    team_ids: list[int],
    exclude_member_id: int | None = None,
):
    # 프로젝트 경계를 DB에서 다시 확인하고 탈퇴(삭제) 사용자는 제외한다.
    statement = (
        select(ProjectMember.project_member_id, ProjectMember.user_id)
        .join(User, User.user_id == ProjectMember.user_id)
        .where(
            ProjectMember.project_id == project_id,
            ProjectMember.project_team_id.in_(set(team_ids)),
            ProjectMember.is_deleted == YN.N,
            User.is_deleted == YN.N,
        )
        .order_by(ProjectMember.project_member_id)
    )
    if exclude_member_id is not None:
        # 제출자가 영향 팀에 속해 있어도 자기 문서의 변경 알림은 받지 않는다.
        statement = statement.where(ProjectMember.project_member_id != exclude_member_id)
    return (await db.execute(statement)).all()


async def get_member_user_ids(db: AsyncSession, member_ids: list[int]) -> list[int]:
    """project_member_id 목록을 웹소켓 전송용 활성 user_id 목록으로 바꾼다."""
    if not member_ids:
        return []
    result = await db.scalars(
        select(ProjectMember.user_id)
        .join(User, User.user_id == ProjectMember.user_id)
        .where(
            ProjectMember.project_member_id.in_(set(member_ids)),
            ProjectMember.is_deleted == YN.N,
            User.is_deleted == YN.N,
        )
        .distinct()
    )
    return list(result)


async def close_approval_request_notifications(
    db: AsyncSession, approval_id: int
) -> list[int]:
    """승인·반려·취소·승인권자 변경으로 처리된 승인 요청 알림을 읽음으로 닫는다.

    승인 요청 알림의 미확인 = 처리할 일이 남았다는 뜻이라, 요청이 끝나면 함께 닫는다.
    닫힌 알림 수신자의 project_member_id 목록을 돌려준다.
    """
    result = await db.scalars(
        update(Notification)
        .where(
            Notification.approval_id == approval_id,
            Notification.type == NotificationType.APPROVAL_REQUEST,
            Notification.is_read == YN.N,
        )
        .values(is_read=YN.Y)
        .returning(Notification.to_user_id)
    )
    return list(result)


async def get_recipient_user_id(db: AsyncSession, project_member_id: int) -> int | None:
    """알림 테이블의 멤버 ID를 웹소켓 연결 관리용 사용자 ID로 변환한다."""
    return await db.scalar(
        select(ProjectMember.user_id)
        .join(User, User.user_id == ProjectMember.user_id)
        .where(
            ProjectMember.project_member_id == project_member_id,
            ProjectMember.is_deleted == YN.N,
            User.is_deleted == YN.N,
        )
    )


async def get_version_project_id(db: AsyncSession, version_id: int) -> int | None:
    return await db.scalar(
        select(Document.project_id)
        .join(DocumentVersion, DocumentVersion.document_id == Document.document_id)
        .where(DocumentVersion.version_id == version_id)
    )


def _recipient_member_ids(user_id: int, company_id: int):
    return (
        select(ProjectMember.project_member_id)
        .join(Project, Project.project_id == ProjectMember.project_id)
        .where(
            ProjectMember.user_id == user_id,
            ProjectMember.is_deleted == YN.N,
            Project.company_id == company_id,
        )
    )


async def list_notifications(
    db: AsyncSession,
    *,
    user_id: int,
    company_id: int,
    unread_only: bool,
    limit: int,
    offset: int,
) -> list[Notification]:
    statement = select(Notification).where(
        Notification.to_user_id.in_(_recipient_member_ids(user_id, company_id))
    )
    if unread_only:
        statement = statement.where(Notification.is_read == YN.N)
    result = await db.scalars(
        statement.order_by(
            Notification.created_at.desc(), Notification.notification_id.desc()
        )
        .limit(limit)
        .offset(offset)
    )
    return list(result)


async def _update_own_notification(
    db: AsyncSession,
    *,
    notification_id: int,
    user_id: int,
    company_id: int,
    kind: NotificationType,
    values: dict,
) -> Notification | None:
    """내 알림이면서 지정한 종류일 때만 갱신한다. 소유권·유형 확인과 갱신을 한 쿼리로 처리한다."""
    updated_id = await db.scalar(
        update(Notification)
        .where(
            Notification.notification_id == notification_id,
            Notification.to_user_id.in_(_recipient_member_ids(user_id, company_id)),
            Notification.type == kind,
        )
        .values(**values)
        .returning(Notification.notification_id)
    )
    if updated_id is None:
        return None
    # column_property(version_id)까지 다시 읽는다.
    return await db.scalar(
        select(Notification)
        .where(Notification.notification_id == updated_id)
        .execution_options(populate_existing=True)
    )


async def respond_to_notification(
    db: AsyncSession,
    *,
    notification_id: int,
    user_id: int,
    company_id: int,
    response: NotificationResponseValue,
) -> Notification | None:
    """영향 팀 알림만 응답할 수 있고, 응답하면 읽음이 된다."""
    return await _update_own_notification(
        db,
        notification_id=notification_id,
        user_id=user_id,
        company_id=company_id,
        kind=NotificationType.DOCUMENT_CHANGE,
        values={"response": response, "is_read": YN.Y},
    )


async def mark_notification_read(
    db: AsyncSession, *, notification_id: int, user_id: int, company_id: int
) -> Notification | None:
    """승인 결과 알림만 열람으로 읽음 처리한다. 변경 알림은 응답 버튼으로만 읽음이 된다."""
    return await _update_own_notification(
        db,
        notification_id=notification_id,
        user_id=user_id,
        company_id=company_id,
        kind=NotificationType.APPROVAL_RESULT,
        values={"is_read": YN.Y},
    )


async def get_submitter_user_id(db: AsyncSession, approval_id: int) -> int | None:
    """승인 건 제출자의 활성 user_id (웹소켓 전송용)."""
    return await db.scalar(
        select(ProjectMember.user_id)
        .join(
            DocumentApproval,
            DocumentApproval.from_user_id == ProjectMember.project_member_id,
        )
        .join(User, User.user_id == ProjectMember.user_id)
        .where(
            DocumentApproval.approval_id == approval_id,
            ProjectMember.is_deleted == YN.N,
            User.is_deleted == YN.N,
        )
    )


async def list_sent_approvals(
    db: AsyncSession, *, user_id: int, company_id: int, limit: int, offset: int
):
    """내가 제출해 승인된 버전. 영향 팀 대상은 버전의 notification_targets에 있다."""
    return (
        await db.execute(
            select(DocumentApproval, DocumentVersion, Document.project_id)
            .join(
                DocumentVersion,
                DocumentVersion.version_id == DocumentApproval.version_id,
            )
            .join(Document, Document.document_id == DocumentVersion.document_id)
            .where(
                DocumentApproval.from_user_id.in_(
                    _recipient_member_ids(user_id, company_id)
                ),
                DocumentApproval.status == ApprovalStatus.APPROVED,
                Document.is_deleted == YN.N,
                # 영향 팀이 1개 이상인 건만. 페이지 크기가 맞도록 limit 전에 DB에서 거른다.
                DocumentVersion.analysis_metadata[
                    ("notification_targets", "team_ids", 0)
                ]
                .as_integer()
                .is_not(None),
            )
            .order_by(
                DocumentApproval.decided_at.desc(), DocumentApproval.approval_id.desc()
            )
            .limit(limit)
            .offset(offset)
        )
    ).all()


async def list_change_responses(db: AsyncSession, approval_ids: list[int]):
    """영향 팀 알림 수신자별 (approval_id, team_id, 이름, 응답)."""
    if not approval_ids:
        return []
    return (
        await db.execute(
            select(
                Notification.approval_id,
                ProjectMember.project_team_id,
                User.name,
                Notification.response,
            )
            .join(
                ProjectMember,
                ProjectMember.project_member_id == Notification.to_user_id,
            )
            .join(User, User.user_id == ProjectMember.user_id)
            .where(
                Notification.approval_id.in_(approval_ids),
                Notification.type == NotificationType.DOCUMENT_CHANGE,
            )
            .order_by(Notification.notification_id)
        )
    ).all()


async def get_team_names(db: AsyncSession, team_ids: set[int]) -> dict[int, str]:
    if not team_ids:
        return {}
    rows = await db.execute(
        select(ProjectTeam.project_team_id, ProjectTeam.name).where(
            ProjectTeam.project_team_id.in_(team_ids)
        )
    )
    return {team_id: name for team_id, name in rows.all()}
