import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.documents.models import DocumentApproval
from app.notifications import repository
from app.notifications.manager import manager
from app.notifications.schemas import (
    NotificationCreate,
    NotificationEvent,
    NotificationResponse,
)
from app.organizations.models import User

logger = logging.getLogger(__name__)


async def create_approval_notification(
    db: AsyncSession, approval: DocumentApproval, document_name: str
) -> tuple[int, NotificationResponse]:
    """문서·승인 요청과 같은 트랜잭션에 저장한다. commit은 업로드 서비스가 맡는다."""
    recipient_user_id = await repository.get_recipient_user_id(db, approval.to_user_id)
    if recipient_user_id is None:
        raise NotFoundError("알림을 받을 승인자를 찾을 수 없습니다.")

    notification = await repository.create_notification(
        db,
        NotificationCreate(
            approval_id=approval.approval_id,
            to_user_id=approval.to_user_id,
            from_user_id=approval.from_user_id,
            title="문서 승인 요청",
            content=f"'{document_name}' 문서의 승인을 요청했습니다.",
        ),
    )
    return recipient_user_id, NotificationResponse.model_validate(notification)


async def send_notification(
    recipient_user_id: int,
    notification: NotificationResponse,
) -> int:
    """commit 성공 후 호출. 전송 실패가 이미 저장된 문서·알림을 취소하지 않는다."""
    try:
        event = NotificationEvent(data=notification).model_dump(mode="json")
        return await manager.send_to_user(recipient_user_id, event)
    except Exception:
        logger.exception(
            "저장된 알림의 실시간 전송 실패: notification_id=%s, user_id=%s",
            notification.notification_id,
            recipient_user_id,
        )
        return 0


async def list_notifications(
    db: AsyncSession,
    current_user: User,
    *,
    unread_only: bool,
    limit: int,
    offset: int,
) -> list[NotificationResponse]:
    notifications = await repository.list_notifications(
        db,
        user_id=current_user.user_id,
        company_id=current_user.company_id,
        unread_only=unread_only,
        limit=limit,
        offset=offset,
    )
    return [NotificationResponse.model_validate(item) for item in notifications]


async def mark_as_read(
    db: AsyncSession, notification_id: int, current_user: User
) -> NotificationResponse:
    notification = await repository.mark_as_read(
        db,
        notification_id=notification_id,
        user_id=current_user.user_id,
        company_id=current_user.company_id,
    )
    if notification is None:
        raise NotFoundError("알림을 찾을 수 없습니다.")
    return NotificationResponse.model_validate(notification)
