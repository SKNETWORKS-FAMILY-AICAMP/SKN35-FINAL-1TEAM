import asyncio
import logging
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import ApprovalStatus, DocumentGrade, NotificationType
from app.core.exceptions import ConflictError, NotFoundError
from app.documents.models import DocumentApproval, DocumentVersion
from app.notifications import repository
from app.notifications.manager import manager
from app.notifications.schemas import (
    ImpactNotificationTargets,
    MyChangeNotification,
    NotificationCreate,
    NotificationEvent,
    NotificationReminderEvent,
    NotificationResponse,
    NotificationResponseRequest,
    NotificationUpdateEvent,
    SentChangeResponse,
    SentTeamStatus,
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
) -> Delivery | None:
    """승인/반려 결과는 제출자에게, 발신자는 승인자로 기록한다.
    제출자가 프로젝트에서 빠졌으면(멤버·팀 삭제, 퇴사) 알림만 건너뛴다 (None). 결정은 그대로 커밋된다 (N1)."""
    if approval.status not in (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED):
        raise ConflictError("승인 또는 반려된 요청만 결과 알림을 생성할 수 있습니다.")

    recipient = await repository.get_recipient_user_id(db, approval.from_user_id)
    if recipient is None:
        logger.info(
            "제출자가 프로젝트에 없어 결과 알림을 건너뜁니다: approval_id=%s",
            approval.approval_id,
        )
        return None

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
    version: DocumentVersion,
    targets: ImpactNotificationTargets,
) -> list[Delivery]:
    """영향 팀에는 변경 알림, 소유 팀에는 승인 완료 알림을 저장한다."""
    if approval.status != ApprovalStatus.APPROVED:
        raise ConflictError("승인된 문서만 영향 팀에 알릴 수 있습니다.")

    owner_team_id = version.project_team_id
    # 이전에 제출된 승인 요청에 소유 팀이 들어 있어도 영향 팀으로 집계하지 않는다.
    impact_team_ids = [
        team_id for team_id in targets.team_ids
        if version.document_grade != DocumentGrade.TEAM_PRIVATE and team_id != owner_team_id
    ]
    if impact_team_ids != targets.team_ids:
        targets = targets.model_copy(
            update={"team_ids": impact_team_ids}
        )
        version.analysis_metadata = {
            **(version.analysis_metadata or {}),
            "notification_targets": targets.model_dump(mode="json"),
        }

    recipient_team_ids = list(targets.team_ids)
    if owner_team_id is not None:
        recipient_team_ids.append(owner_team_id)
    recipients = await repository.get_team_recipients(
        db, targets.project_id, recipient_team_ids, exclude_member_id=approval.from_user_id
    )

    content = f"'{version.name}' 문서가 승인되었습니다.\n{targets.summary}".strip()
    notifications = await repository.create_notifications(
        db,
        [
            NotificationCreate(
                approval_id=approval.approval_id,
                type=(
                    NotificationType.APPROVAL_RESULT
                    if team_id == owner_team_id
                    else NotificationType.DOCUMENT_CHANGE
                ),
                project_id=targets.project_id,
                to_user_id=member_id,
                from_user_id=approval.to_user_id,
                title="소유 문서 승인 완료" if team_id == owner_team_id else "영향 문서 변경 알림",
                content=content,
            )
            for member_id, _, team_id in recipients
        ],
    )
    return [
        (user_id, NotificationResponse.model_validate(notification))
        for (_, user_id, _), notification in zip(recipients, notifications, strict=True)
    ]


async def close_approval_request(db: AsyncSession, approval_id: int) -> list[int]:
    """처리된 승인 요청 알림을 닫고, 목록을 새로 고쳐야 할 user_id를 돌려준다. commit은 호출자가 맡는다."""
    member_ids = await repository.close_approval_request_notifications(db, approval_id)
    return await repository.get_member_user_ids(db, member_ids)


async def send_updates(user_ids: list[int]) -> None:
    """DB commit 이후 호출. 읽음·응답 현황이 바뀐 사용자에게 다시 조회 신호를 보낸다."""
    event = NotificationUpdateEvent().model_dump(mode="json")
    for user_id in set(user_ids):
        try:
            await manager.send_to_user(user_id, event)
        except Exception:
            logger.exception("알림 갱신 신호 전송 실패: user_id=%s", user_id)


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


async def get_submitter_user_ids(db: AsyncSession, approval_id: int) -> list[int]:
    """영향 팀 응답 현황이 바뀌었을 때 갱신 신호를 받을 제출자."""
    user_id = await repository.get_submitter_user_id(db, approval_id)
    return [] if user_id is None else [user_id]


async def mark_notification_read(
    db: AsyncSession, notification_id: int, current_user: User
) -> NotificationResponse:
    notification = await repository.mark_notification_read(
        db,
        notification_id=notification_id,
        user_id=current_user.user_id,
        company_id=current_user.company_id,
    )
    if notification is None:
        raise NotFoundError("읽음 처리할 승인 결과 알림을 찾을 수 없습니다.")
    return NotificationResponse.model_validate(notification)


async def list_sent_changes(
    db: AsyncSession, current_user: User, *, limit: int, offset: int
) -> list[SentChangeResponse]:
    """내가 제출해 승인된 변경과 영향 팀별 응답 현황.

    분모는 알림 시점에 확정된 대상 팀(notification_targets)이고, 수신자 0명인 팀도 보여 준다.
    팀은 팀원 1명 이상이 응답하면 확인 완료로 본다(프론트 판단).
    """
    rows = await repository.list_sent_approvals(
        db,
        user_id=current_user.user_id,
        company_id=current_user.company_id,
        limit=limit,
        offset=offset,
    )
    changes = []
    for approval, version, project_id in rows:
        try:
            targets = load_impact_targets(version, project_id)
        except ConflictError:
            logger.warning("영향 팀 대상이 잘못된 승인: approval_id=%s", approval.approval_id)
            continue
        if targets.team_ids:
            changes.append((approval, version, targets))

    team_statuses = await _team_statuses(db, changes)
    result = []
    for approval, version, targets in changes:
        teams = team_statuses[approval.approval_id]
        result.append(
            SentChangeResponse(
                project_id=targets.project_id,
                approval_id=approval.approval_id,
                document_id=version.document_id,
                version_id=version.version_id,
                version_number=version.version_number,
                document_name=version.name,
                decided_at=approval.decided_at,
                summary=targets.summary,
                teams=teams,
            )
        )
    return result



async def _team_statuses(
    db: AsyncSession,
    changes: list[tuple[DocumentApproval, DocumentVersion, ImpactNotificationTargets]],
) -> dict[int, list[SentTeamStatus]]:
    """승인 건별 영향 팀 응답 현황. 분모는 notification_targets의 팀이고 수신자 0명인 팀도 넣는다."""
    responses = await repository.list_change_responses(
        db, [approval.approval_id for approval, _, _ in changes]
    )
    team_names = await repository.get_team_names(
        db, {team_id for _, _, targets in changes for team_id in targets.team_ids}
    )

    # 응답 목록을 (승인, 팀) 기준으로 한 번만 묶는다.
    by_team: dict[tuple[int, int | None], list[tuple[str, str | None]]] = defaultdict(list)
    for approval_id, team_id, name, response in responses:
        by_team[(approval_id, team_id)].append((name, response))

    result: dict[int, list[SentTeamStatus]] = {}
    for approval, _, targets in changes:
        teams = []
        for team_id in dict.fromkeys(targets.team_ids):
            members = by_team.get((approval.approval_id, team_id), [])
            teams.append(
                SentTeamStatus(
                    team_id=team_id,
                    team_name=team_names.get(team_id, f"팀 {team_id}"),
                    recipient_count=len(members),
                    responded_count=sum(1 for _, r in members if r is not None),
                    need_work_count=sum(1 for _, r in members if r == "NEED_WORK"),
                    responders=[name for name, r in members if r is not None],
                )
            )
        result[approval.approval_id] = teams
    return result


async def get_impact_target_names(
    db: AsyncSession, version: DocumentVersion, project_id: int
) -> list[str]:
    """알림 대상 영향 팀 이름 (확정 순서). 승인 전에도 읽는다 — 승인권자가 제출자가 고른 팀을 보고 바꾼다."""
    if version.document_grade == DocumentGrade.TEAM_PRIVATE:
        return []
    try:
        targets = load_impact_targets(version, project_id)
    except ConflictError:
        return []
    ids = list(dict.fromkeys(
        team_id for team_id in targets.team_ids if team_id != version.project_team_id
    ))
    names = await repository.get_team_names(db, set(ids))
    return [names[team_id] for team_id in ids if team_id in names]


async def get_version_impact(
    db: AsyncSession,
    approval: DocumentApproval | None,
    version: DocumentVersion,
    project_id: int,
    current_user: User,
) -> tuple[list[SentTeamStatus], MyChangeNotification | None]:
    """버전 상세의 영향 팀별 응답 현황(보낸 변경과 같은 집계)과 조회자가 받은 변경 알림.

    변경 알림은 승인 시점에 나가므로 승인 전·반려·취소 버전은 빈 값이다.
    """
    if approval is None or approval.status != ApprovalStatus.APPROVED:
        return [], None
    try:
        targets = load_impact_targets(version, project_id)
    except ConflictError:
        logger.warning("영향 팀 대상이 잘못된 승인: approval_id=%s", approval.approval_id)
        return [], None
    if not targets.team_ids:
        return [], None
    teams = (await _team_statuses(db, [(approval, version, targets)]))[approval.approval_id]
    mine = await repository.get_my_change_notification(
        db,
        approval_id=approval.approval_id,
        user_id=current_user.user_id,
        company_id=current_user.company_id,
    )
    return teams, (
        MyChangeNotification(notification_id=mine[0], response=mine[1]) if mine else None
    )


# 변경 알림을 받거나 마지막 리마인드가 온 뒤 이 시간이 지나도 응답이 없으면 다시 알린다.
REMINDER_AFTER = timedelta(hours=48)
REMINDER_BATCH = 200

Publish = Callable[[int, dict], Awaitable[None]]


async def send_due_reminders(
    db: AsyncSession, publish: Publish, now: datetime | None = None
) -> dict[str, int]:
    """Celery Beat(매시 정각)가 부른다. reminded_at 표시를 커밋한 뒤 사용자별 건수를 publish로 보낸다.

    워커에는 웹소켓 연결이 없어 publish는 Redis 채널로 보내고, API 프로세스가 받아 웹소켓으로 전달한다
    (notifications/relay.py). 실시간 전송을 놓쳐도 목록에서 리마인드 시각 순으로 맨 위에 보이므로 되돌리지 않는다.
    """
    now = now or datetime.now(UTC)
    user_ids = await repository.claim_due_reminders(db, now - REMINDER_AFTER, now, REMINDER_BATCH)
    await db.commit()

    counts = Counter(user_ids)
    for user_id, count in counts.items():
        event = NotificationReminderEvent(count=count).model_dump(mode="json")
        try:
            await publish(user_id, event)
        except Exception:
            logger.exception("리마인드 실시간 전송 실패: user_id=%s", user_id)
    return {"reminded": len(user_ids), "users": len(counts)}
