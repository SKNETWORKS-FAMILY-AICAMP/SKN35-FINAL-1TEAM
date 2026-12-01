from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import YN
from app.notifications.models import Notification
from app.notifications.schemas import NotificationCreate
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


async def get_recipient_user_id(db: AsyncSession, project_member_id: int) -> int | None:
    """알림 테이블의 멤버 ID를 웹소켓 연결 관리용 사용자 ID로 변환한다."""
    return await db.scalar(
        select(ProjectMember.user_id)
        .join(User, User.user_id == ProjectMember.user_id)
        .where(
            ProjectMember.project_member_id == project_member_id,
            User.is_deleted == YN.N,
        )
    )


def _recipient_member_ids(user_id: int, company_id: int):
    return (
        select(ProjectMember.project_member_id)
        .join(Project, Project.project_id == ProjectMember.project_id)
        .where(ProjectMember.user_id == user_id, Project.company_id == company_id)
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


async def mark_as_read(
    db: AsyncSession, *, notification_id: int, user_id: int, company_id: int
) -> Notification | None:
    # 소유권 확인과 갱신을 한 쿼리로 처리한다. 이미 읽은 알림도 같은 결과를 반환한다.
    return await db.scalar(
        update(Notification)
        .where(
            Notification.notification_id == notification_id,
            Notification.to_user_id.in_(_recipient_member_ids(user_id, company_id)),
        )
        .values(is_read=YN.Y)
        .returning(Notification)
    )
