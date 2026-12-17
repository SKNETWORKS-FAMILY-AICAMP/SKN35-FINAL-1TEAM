"""내 할 일: 응답하지 않은 변경 알림 + (PM·PL) 내가 승인할 요청."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tools import queries
from app.assistant.tools.base import (
    MAX_ITEMS,
    ToolArgs,
    ToolResult,
    build_result,
    format_kst,
)
from app.documents import repository as doc_repo
from app.organizations.models import User


async def my_todo(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    notifications, notification_total = await queries.list_unanswered_change_notifications(
        db, user, project_id, limit=MAX_ITEMS
    )
    # PM·PL이 아니면 빈 목록이다 (승인권자 조건이 쿼리에 있다)
    approvals = await doc_repo.list_pending_approval_requests(db, project_id, user)

    lines = []
    for approval, version, submitter, team_name in approvals:
        lines.append((
            f"승인 요청: {version.name} (제출 {submitter}, {team_name or 'PM 문서'}, {format_kst(approval.created_at)})",
            {"doc": version.name, "version": "승인 대기", "section": "승인 요청"},
            {"kind": "approval_request", "approval_id": approval.approval_id,
             "version_id": version.version_id, "document": version.name, "submitter": submitter},
        ))
    for notification, name, version_number in notifications:
        reminded = notification.reminded_at is not None
        lines.append((
            f"변경 알림 미응답: {name} v{version_number}"
            + (" (2일 지나 리마인드됨)" if reminded else f" (받은 시각 {format_kst(notification.created_at)})"),
            {"doc": name, "version": f"v{version_number}",
             "section": "변경 알림 · 리마인드" if reminded else "변경 알림 · 미응답"},
            {"kind": "change_notification", "notification_id": notification.notification_id,
             "version_id": notification.version_id, "document": name,
             "version_number": version_number, "reminded": reminded},
        ))

    total = len(approvals) + notification_total
    intro = f"확인이 필요한 일이 {total}건 있습니다."
    return build_result(
        intro=intro, lines=lines, total=total,
        empty_text="응답하지 않은 변경 알림과 처리할 승인 요청이 없습니다.",
    )
