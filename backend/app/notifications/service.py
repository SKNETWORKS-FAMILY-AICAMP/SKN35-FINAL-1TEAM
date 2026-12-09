import asyncio
import logging

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import ApprovalStatus, NotificationType
from app.core.exceptions import ConflictError, NotFoundError
from app.documents.models import DocumentApproval, DocumentVersion
from app.notifications import repository
from app.notifications.manager import manager
from app.notifications.schemas import (
    ImpactNotificationTargets,
    NotificationCreate,
    NotificationEvent,
    NotificationResponse,
    NotificationResponseRequest,
)
from app.organizations.models import User

logger = logging.getLogger(__name__)

Delivery = tuple[int, NotificationResponse]


def load_impact_targets(
    version: DocumentVersion, project_id: int
) -> ImpactNotificationTargets:
    raw = (version.analysis_metadata or {}).get("notification_targets")
    if raw is None:
        # 기능 도입 전 버전에는 대상 스냅샷이 없다. 임의의 팀에 전송하지 않는다.
        return ImpactNotificationTargets(project_id=project_id, team_ids=[], summary="")
    try:
        targets = ImpactNotificationTargets.model_validate(raw)
    except ValidationError as exc:
        raise ConflictError("영향 팀 알림 대상 정보가 올바르지 않습니다.") from exc
    if targets.project_id != project_id:
        raise ConflictError("영향 팀 알림 대상의 프로젝트가 일치하지 않습니다.")
    return targets


# 문서 승인 요청 알림 전송
async def create_approval_notification(
    db: AsyncSession, approval: DocumentApproval, document_name: str
) -> tuple[int, NotificationResponse]:
    """문서·승인 요청과 같은 트랜잭션에 저장한다. commit은 업로드 서비스가 맡는다."""
    recipient_user_id = await repository.get_recipient_user_id(db, approval.to_user_id)
    if recipient_user_id is None:
        raise NotFoundError("알림을 받을 승인자를 찾을 수 없습니다.")

    project_id = await repository.get_version_project_id(db, approval.version_id)
    if project_id is None:
        raise NotFoundError("알림의 프로젝트를 찾을 수 없습니다.")

    notification = await repository.create_notification(
        db,
        NotificationCreate(
            approval_id=approval.approval_id,
            type=NotificationType.APPROVAL_REQUEST,
            project_id=project_id,
            to_user_id=approval.to_user_id,
            from_user_id=approval.from_user_id,
            title="문서 승인 요청",
            content=f"'{document_name}' 문서의 승인을 요청했습니다.",
        ),
    )

    return recipient_user_id, NotificationResponse.model_validate(notification)


# 승인자의 문서 승인/반려 결과 알림 전송
async def create_decision_notification(
    db: AsyncSession, approval: DocumentApproval, project_id: int, document_name: str
) -> Delivery:
    """승인/반려 결과는 제출자에게, 발신자는 승인자로 기록한다."""
    if approval.status not in (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED):
        raise ConflictError("승인 또는 반려된 요청만 결과 알림을 생성할 수 있습니다.")

    recipient = await repository.get_recipient_user_id(db, approval.from_user_id)
    if recipient is None:
        raise NotFoundError("알림을 받을 제출자를 찾을 수 없습니다.")

    approved = approval.status == ApprovalStatus.APPROVED
    content = f"'{document_name}' 문서가 {'승인' if approved else '반려'}되었습니다."

    if not approved:
        content += f" 반려 사유: {approval.reject_reason}"

    notification = await repository.create_notification(
        db,
        NotificationCreate(
            approval_id=approval.approval_id,
            type=NotificationType.APPROVAL_RESULT,
            project_id=project_id,
            to_user_id=approval.from_user_id,
            from_user_id=approval.to_user_id,
            title="문서 승인 완료" if approved else "문서 반려",
            content=content,
        ),
    )

    return recipient, NotificationResponse.model_validate(notification)


async def create_impact_notifications(
    db: AsyncSession,
    approval: DocumentApproval,
    document_name: str,
    targets: ImpactNotificationTargets,
) -> list[Delivery]:
    """확정된 영향 팀의 활성 팀원 각각에게 저장한다. commit은 호출자가 맡는다."""
    if approval.status != ApprovalStatus.APPROVED:
        raise ConflictError("승인된 문서만 영향 팀에 알릴 수 있습니다.")

    recipients = await repository.get_team_recipients(
        db, targets.project_id, targets.team_ids
    )

    notifications = await repository.create_notifications(
        db,
        [
            NotificationCreate(
                approval_id=approval.approval_id,
                type=NotificationType.DOCUMENT_CHANGE,
                project_id=targets.project_id,
                to_user_id=member_id,
                from_user_id=approval.to_user_id,
                title="영향 문서 변경 알림",
                content=f"'{document_name}' 문서가 승인되었습니다.\n{targets.summary}".strip(),
            )
            for member_id, _ in recipients
        ],
    )
    return [
        (user_id, NotificationResponse.model_validate(notification))
        for (_, user_id), notification in zip(recipients, notifications, strict=True)
    ]


async def send_notifications(deliveries: list[Delivery]) -> None:
    """DB commit 이후 호출한다. 연결이 없는 사용자도 저장된 목록을 조회할 수 있다."""
    # 동시 전송 개수를 제한해 일괄 알림 시 연결/태스크 부하를 제한한다.
    semaphore = asyncio.Semaphore(20)

    async def send(delivery: Delivery) -> None:
        async with semaphore:
            await send_notification(*delivery)

    await asyncio.gather(*(send(delivery) for delivery in deliveries))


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


async def respond_to_notification(
    db: AsyncSession,
    notification_id: int,
    body: NotificationResponseRequest,
    current_user: User,
) -> NotificationResponse:
    notification = await repository.respond_to_notification(
        db,
        notification_id=notification_id,
        user_id=current_user.user_id,
        company_id=current_user.company_id,
        response=body.response,
    )
    if notification is None:
        raise NotFoundError("응답할 영향 팀 알림을 찾을 수 없습니다.")
    return NotificationResponse.model_validate(notification)


# TODO(승인자 집계 API): approval.to_user_id 권한을 검사하고 영향 팀 수신 대상
# 스냅샷을 분모로 확인/미확인 인원과 비율을 계산한다. is_read로 대체하지 않는다.
