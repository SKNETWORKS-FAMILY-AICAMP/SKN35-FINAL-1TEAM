from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import YN, NotificationType
from app.documents.models import Document, DocumentVersion
from app.notifications.models import Notification
from app.notifications.schemas import NotificationCreate, NotificationResponseValue
from app.organizations.models import User
from app.projects.models import Project, ProjectMember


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


async def get_team_recipients(db: AsyncSession, project_id: int, team_ids: list[int]):
    # 프로젝트 경계를 DB에서 다시 확인하고 탈퇴(삭제) 사용자는 제외한다.
    return (
        await db.execute(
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
    ).all()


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


async def respond_to_notification(
    db: AsyncSession,
    *,
    notification_id: int,
    user_id: int,
    company_id: int,
    response: NotificationResponseValue,
) -> Notification | None:
    # 소유권·유형 확인과 응답/읽음 갱신을 한 쿼리로 처리한다.
    updated_id = await db.scalar(
        update(Notification)
        .where(
            Notification.notification_id == notification_id,
            Notification.to_user_id.in_(_recipient_member_ids(user_id, company_id)),
            Notification.type == NotificationType.DOCUMENT_CHANGE,
        )
        .values(response=response, is_read=YN.Y)
        .returning(Notification.notification_id)
    )
    if updated_id is None:
        return None
    return await db.scalar(
        select(Notification)
        .where(Notification.notification_id == updated_id)
        .execution_options(populate_existing=True)
    )
