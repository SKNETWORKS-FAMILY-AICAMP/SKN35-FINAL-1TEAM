"""내 할 일: 미응답 변경 알림, (PM·PL) 내가 승인할 요청, 내가 제출한 승인 요청의 상태."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tools import queries
from app.assistant.tools.base import (
    MAX_ITEMS,
    ToolArgs,
    ToolResult,
    build_result,
    format_kst,
    now_kst,
)
from app.core.enums import ApprovalStatus, ProjectMemberRole
from app.documents import repository as doc_repo
from app.organizations.models import User

STATUS_LABEL = {ApprovalStatus.PENDING: "승인 대기", ApprovalStatus.APPROVED: "승인", ApprovalStatus.REJECTED: "반려"}
RECENT_REJECTED_DAYS = 7  # 종류 없이 물을 때 함께 보여 주는 반려된 내 제출본 기간 (다시 올려야 할 일)
APPROVERS = (ProjectMemberRole.PM, ProjectMemberRole.PL)


def _summary(version) -> list[str]:
    return [line for line in (version.summary or []) if line]


def _approval_lines(approvals) -> list[tuple]:
    """내가 승인할 요청. 승인권자는 내용을 보고 판단해야 하므로 제출자가 쓴 3줄 요약을 붙인다."""
    lines = []
    for approval, version, submitter, team_name in approvals:
        summary = _summary(version)
        lines.append((
            f"승인 요청: {version.name} v{version.version_number} (제출 {submitter}, {team_name or 'PM 문서'}, "
            f"{format_kst(approval.created_at)})" + (" · 변경 요약: " + " / ".join(summary) if summary else ""),
            {"doc": version.name, "version": "승인 대기", "section": "승인 요청"},
            {"kind": "approval_request", "approval_id": approval.approval_id,
             "version_id": version.version_id, "document": version.name,
             "version_number": version.version_number, "submitter": submitter, "summary": summary},
        ))
    return lines


def _notification_lines(notifications) -> list[tuple]:
    lines = []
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
    return lines


def _submission_lines(submissions) -> list[tuple]:
    """내가 제출한 승인 요청. 내 제출본이므로 승인 대기여도 요약을 보여 준다."""
    lines = []
    for approval, version, approver in submissions:
        status = STATUS_LABEL.get(approval.status, str(approval.status))
        if approval.status == ApprovalStatus.PENDING:
            detail = f"승인 대기 (승인권자 {approver}, {format_kst(approval.created_at)} 제출)"
        elif approval.status == ApprovalStatus.REJECTED:
            detail = f"반려 ({format_kst(approval.decided_at)}, {approver}) — 반려 사유: {approval.reject_reason}"
        else:
            detail = f"승인 ({format_kst(approval.decided_at)}, {approver})"
        summary = _summary(version)
        lines.append((
            f"내 제출본: {version.name} v{version.version_number}: {detail}"
            + (" · 변경 요약: " + " / ".join(summary) if summary else ""),
            {"doc": version.name, "version": f"v{version.version_number}", "section": f"내 제출 · {status}"},
            {"kind": "my_submission", "approval_id": approval.approval_id, "version_id": version.version_id,
             "document": version.name, "version_number": version.version_number, "status": status,
             "approver": approver, "reject_reason": approval.reject_reason, "summary": summary},
        ))
    return lines


async def my_todo(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    kind = args.todo_kind

    if kind == "submissions":
        rows = await queries.list_my_submissions(db, user, project_id, document_name=args.document_name)
        target = f"'{args.document_name}' " if args.document_name else ""
        return build_result(
            intro=f"내가 제출한 {target}승인 요청 {len(rows)}건입니다 (최근순).",
            lines=_submission_lines(rows), total=len(rows),
            empty_text=f"이 프로젝트에서 내가 제출한 {target}승인 요청이 없습니다.",
        )

    if kind == "approvals":
        if await queries.my_role(db, user, project_id) not in APPROVERS:
            return ToolResult(text="승인권자(PM·PL)가 아니라 내가 승인할 요청이 없습니다.", empty=True)
        approvals = await doc_repo.list_pending_approval_requests(db, project_id, user)
        return build_result(
            intro=f"내가 승인할 요청은 {len(approvals)}건입니다.",
            lines=_approval_lines(approvals), total=len(approvals),
            empty_text="내가 승인할 요청이 없습니다.",
        )

    notifications, notification_total = await queries.list_unanswered_change_notifications(
        db, user, project_id, limit=MAX_ITEMS
    )
    if kind == "notifications":
        return build_result(
            intro=f"응답하지 않은 변경 알림은 {notification_total}건입니다.",
            lines=_notification_lines(notifications), total=notification_total,
            empty_text="응답하지 않은 변경 알림이 없습니다.",
        )

    # 종류 없이 물으면: 승인할 요청 + 미응답 알림 + 최근 반려된 내 제출본 (다시 올려야 할 일)
    approvals = await doc_repo.list_pending_approval_requests(db, project_id, user)  # PM·PL이 아니면 빈 목록
    rejected = await queries.list_my_submissions(
        db, user, project_id, since=now_kst() - timedelta(days=RECENT_REJECTED_DAYS),
        status=ApprovalStatus.REJECTED,
    )
    lines = _approval_lines(approvals) + _notification_lines(notifications) + _submission_lines(rejected)
    total = len(approvals) + notification_total + len(rejected)
    return build_result(
        intro=f"확인이 필요한 일이 {total}건 있습니다.",
        lines=lines, total=total,
        empty_text="응답하지 않은 변경 알림, 처리할 승인 요청, 최근 반려된 내 제출본이 없습니다.",
    )
