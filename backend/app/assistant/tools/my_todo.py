"""내 할 일: 미응답 변경 알림, (PM·PL) 내가 승인할 요청, 내가 제출한 승인 요청의 상태."""

from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tools import queries
from app.assistant.tools.base import (
    MAX_ITEMS,
    ToolArgs,
    ToolResult,
    build_result,
    format_kst,
    mentioned_team,
    now_kst,
    resolve_period,
    team_label,
    versioned_name,
)
from app.core.enums import YN, ApprovalStatus, NotificationType, ProjectMemberRole
from app.documents import repository as doc_repo
from app.organizations.models import User

STATUS_LABEL = {ApprovalStatus.PENDING: "승인 대기", ApprovalStatus.APPROVED: "승인", ApprovalStatus.REJECTED: "반려"}
RECENT_REJECTED_DAYS = 7  # 종류 없이 물을 때 함께 보여 주는 반려된 내 제출본 기간 (다시 올려야 할 일)
APPROVERS = (ProjectMemberRole.PM, ProjectMemberRole.PL)


def _summary(version) -> list[str]:
    return [line for line in (version.summary or []) if line]


def _number(version) -> dict:
    """버전 번호는 승인될 때 정해진다. 없으면 항목에서 뺀다."""
    return {"version_number": version.version_number} if version.version_number else {}


async def next_numbers(db: AsyncSession, approvals) -> dict[int, int]:
    """승인 대기 제출본이 승인되면 받을 버전 번호 (문서별). 번호는 승인할 때 정해져 제출본에는 아직 없다."""
    documents = {version.document_id for _, version, *_ in approvals}
    return {document_id: await doc_repo.next_version_number(db, document_id) for document_id in documents}


def _approval_lines(approvals, numbers: dict[int, int] | None = None) -> list[tuple]:
    """내가 승인할 요청. 승인권자는 내용을 보고 판단해야 하므로 제출자가 쓴 3줄 요약을 붙인다."""
    lines = []
    numbers = numbers or {}
    for approval, version, submitter, team_name in approvals:
        summary = _summary(version)
        number = numbers.get(version.document_id)
        name = f"{version.name} v{number}(승인하면 반영될 버전)" if number and not version.version_number else versioned_name(version)
        lines.append((
            f"승인 요청: {name} (제출 {submitter}, {team_name or 'PM 문서'}, "
            f"{format_kst(approval.created_at)})" + (" · 변경 요약: " + " / ".join(summary) if summary else ""),
            {"doc": version.name, "version": "승인 대기", "section": "승인 요청"},
            {"kind": "approval_request", "approval_id": approval.approval_id,
             "version_id": version.version_id, "document": version.name,
             **_number(version), **({"승인하면 반영될 버전": f"v{number}"} if number else {}),
             "submitter": submitter, "summary": summary},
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
             "version_number": version_number, "reminded": reminded,
             "상태": f"{'안 읽음, ' if notification.is_read == YN.N else ''}응답 필요 (확인하지 않은 알림)"
                     + (", 받은 지 2일이 지나 리마인드됨" if reminded else "")},
        ))
    return lines


def _unread_lines(notifications) -> list[tuple]:
    """읽지 않은 승인 요청·승인 결과 알림. 응답할 것은 없고 화면에서 확인만 하면 된다."""
    lines = []
    for notification, approval, version in notifications:
        label = ("승인 요청" if notification.type == NotificationType.APPROVAL_REQUEST
                 else f"문서 {STATUS_LABEL.get(approval.status, '처리')} 결과")
        lines.append((
            f"{label} 알림 안 읽음: {versioned_name(version)} (받은 시각 {format_kst(notification.created_at)})",
            {"doc": version.name, "version": f"v{version.version_number}" if version.version_number
             else STATUS_LABEL.get(approval.status, ""), "section": f"{label} 알림"},
            {"kind": "unread_notification", "알림 종류": label, "상태": "안 읽음 (확인하지 않은 알림)",
             "version_id": version.version_id, "document": version.name, **_number(version)},
        ))
    return lines


# 응답할 변경 알림만 묻는 말. 이때는 승인 요청·결과 알림을 섞지 않는다
_CHANGE_ONLY = re.compile(r"변경|응답|리마인드|작업|영향")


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
            f"내 제출본: {versioned_name(version)}: {detail}"
            + (" · 변경 요약: " + " / ".join(summary) if summary else ""),
            {"doc": version.name, "version": f"v{version.version_number}" if version.version_number else status,
             "section": f"내 제출 · {status}"},
            {"kind": "my_submission", "approval_id": approval.approval_id, "version_id": version.version_id,
             "document": version.name, **_number(version), "status": status,
             "approver": approver, "reject_reason": approval.reject_reason, "summary": summary},
        ))
    return lines


RESPONSE_LABEL = {"NEED_WORK": "작업 필요", "NOT_NEED": "작업 불필요"}  # 알림 화면의 버튼 이름
_NOT_NEED = re.compile(r"작업\s*(?:이\s*)?(?:불\s*필요|없|필요\s*(?:는\s*)?(?:없|안))|필요\s*없")
_NEED_WORK = re.compile(r"작업\s*(?:이\s*)?필요")


def asked_response(question: str | None) -> str | None:
    """질문이 묻는 응답 (작업 필요·작업 불필요). 둘 다 말했거나 말하지 않았으면 None(모든 응답)."""
    rest, not_need = _NOT_NEED.subn(" ", question or "")
    need = bool(_NEED_WORK.search(rest))
    if need == bool(not_need):
        return None
    return "NEED_WORK" if need else "NOT_NEED"


async def _responded(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    """이미 응답한 변경 알림. 팀을 물으면 팀원 응답 수를, 아니면 내 응답을 보여 준다."""
    question = args.question or ""
    teams = await queries.all_team_names(db, project_id)
    other_team = mentioned_team(question, teams)
    # args.team은 쓰지 않는다: 분류기가 "내가 응답한 알림"에도 mine(우리 팀)을 준다
    by_team = other_team is not None or re.search(r"(?:우리|저희)\s*팀", question) is not None
    target_team = (other_team or team_id) if by_team else None
    if by_team and target_team is None:
        return ToolResult(text="소속 팀이 없어 우리 팀의 응답을 찾을 수 없습니다. 팀 이름을 함께 적어 주세요.", empty=True)
    who = "내가"
    if by_team:
        name = teams.get(target_team, "")
        who = f"우리 팀({name})이" if target_team == team_id else f"{team_label(name)}이"

    since, until, period = resolve_period(args, default_days=None)
    rows = await queries.list_change_responses(
        db, user, project_id, team_id, responder_team_id=target_team,
        since=since, until=until, document_name=args.document_name,
    )
    wanted = asked_response(question)
    grouped: dict[int, list] = {}
    for notification, version in rows:
        grouped.setdefault(notification.approval_id, []).append((notification, version))

    lines = []
    for received in grouped.values():
        counts = Counter(notification.response for notification, _ in received)
        if not (counts[wanted] if wanted else counts["NEED_WORK"] + counts["NOT_NEED"]):
            continue
        notification, version = received[0]
        if by_team:
            answer = (f"작업 필요 {counts['NEED_WORK']}명, 작업 불필요 {counts['NOT_NEED']}명, "
                      f"미응답 {counts[None]}명 (알림 받은 팀원 {len(received)}명)")
        else:
            answer = f"내 응답 {RESPONSE_LABEL[notification.response]}"
        summary = _summary(version)
        lines.append((
            f"{version.name} v{version.version_number} (알림 받은 시각 {format_kst(notification.created_at)}): {answer}"
            + (" · 변경 요약: " + " / ".join(summary) if summary else ""),
            {"doc": version.name, "version": f"v{version.version_number}", "section": "변경 알림 · 응답"},
            {"kind": "responded_notification", "responder": teams.get(target_team) if by_team else "질문한 사용자",
             "approval_id": notification.approval_id,
             "version_id": version.version_id, "document": version.name, "version_number": version.version_number,
             # 응답한 시각은 저장하지 않는다. 받은 시각을 응답한 시각으로 답하지 않게 이름에 적는다
             "알림 받은 시각 (응답한 시각은 기록에 없음)": format_kst(notification.created_at), "answer": answer, "summary": summary},
        ))
    label = f"'{RESPONSE_LABEL[wanted]}'로 " if wanted else ""
    scope = (f"{period} 받은 알림 중 " if args.period else "") + (f"'{args.document_name}' 문서에서 " if args.document_name else "")
    unit = "한 명이라도 " if by_team else ""
    return build_result(
        intro=f"{scope}{who} {unit}{label}응답한 변경은 {len(lines)}건입니다.",
        lines=lines, total=len(lines),
        empty_text=f"{scope}{who} {label}응답한 변경이 없습니다.",
    )


async def my_todo(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    kind = args.todo_kind

    if kind == "responded":
        return await _responded(db, user, project_id, team_id, args)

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
        result = build_result(
            intro=f"이 프로젝트에서 내가 승인할 요청은 {len(approvals)}건입니다.",
            lines=_approval_lines(approvals, await next_numbers(db, approvals)), total=len(approvals),
            empty_text="이 프로젝트에서 내가 승인할 요청이 없습니다.",
        )
        # 목록이 곧 답이다. LLM이 고쳐 쓰면 버전·제출자가 빠진다
        result.final = not result.empty
        return result

    notifications, notification_total = await queries.list_unanswered_change_notifications(
        db, user, project_id, team_id, limit=MAX_ITEMS
    )
    if kind == "notifications":
        # 분류기가 "확인 안 한 거"를 "확인 안 한 변경 알림"으로 풀어 쓰기도 해서 입력한 말로 판단한다
        if not _CHANGE_ONLY.search(args.typed_question or args.question or ""):
            unread, unread_total = await queries.list_unread_approval_notifications(
                db, user, project_id, exclude_approval_ids=[], limit=MAX_ITEMS,
                types=(NotificationType.APPROVAL_REQUEST, NotificationType.APPROVAL_RESULT),
            )
            if unread_total:  # 화면의 미확인 알림 수와 맞춘다
                result = build_result(
                    intro=f"이 프로젝트에서 확인하지 않은 알림은 {notification_total + unread_total}건입니다 "
                          f"(응답할 변경 알림 {notification_total}건, 읽지 않은 승인 알림 {unread_total}건).",
                    lines=_notification_lines(notifications) + _unread_lines(unread),
                    total=notification_total + unread_total,
                    empty_text="이 프로젝트에서 확인하지 않은 알림이 없습니다.",
                )
                # 알림 화면은 모든 프로젝트를 세므로 범위와 건수를 LLM이 줄이지 않게 그대로 답한다
                result.final = True
                return result
        result = build_result(
            intro=f"이 프로젝트에서 응답하지 않은 변경 알림은 {notification_total}건입니다.",
            lines=_notification_lines(notifications), total=notification_total,
            empty_text="이 프로젝트에서 응답하지 않은 변경 알림이 없습니다.",
        )
        result.final = not result.empty
        return result

    # 종류 없이 물으면: 승인할 요청 + 미응답 알림 + 최근 반려된 내 제출본 (다시 올려야 할 일) + 안 읽은 승인 결과
    approvals = await doc_repo.list_pending_approval_requests(db, project_id, user)  # PM·PL이 아니면 빈 목록
    rejected = await queries.list_my_submissions(
        db, user, project_id, since=now_kst() - timedelta(days=RECENT_REJECTED_DAYS),
        status=ApprovalStatus.REJECTED,
    )
    unread, unread_total = await queries.list_unread_approval_notifications(
        db, user, project_id, types=(NotificationType.APPROVAL_RESULT,), limit=MAX_ITEMS,
        exclude_approval_ids=[approval.approval_id for approval, *_ in rejected],  # 반려된 내 제출본과 겹치지 않게
    )
    lines = (_approval_lines(approvals, await next_numbers(db, approvals)) + _notification_lines(notifications) + _submission_lines(rejected)
             + _unread_lines(unread))
    total = len(approvals) + notification_total + len(rejected) + unread_total
    result = build_result(
        intro=f"이 프로젝트에서 확인이 필요한 일이 {total}건 있습니다.",
        lines=lines, total=total,
        empty_text="이 프로젝트에는 응답하지 않은 변경 알림, 처리할 승인 요청, 최근 반려된 내 제출본, 읽지 않은 승인 결과가 없습니다.",
    )
    result.final = not result.empty  # 종류가 섞인 목록을 LLM이 줄여 쓰면 한 종류가 통째로 빠진다
    return result
