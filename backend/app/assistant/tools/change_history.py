"""변경 이력: 기간 안에 승인된 변경과 검증된 3줄 요약.

주제어(topic_terms)가 있으면 기간 제한 없이 훑어 요약·변경 상세·문서 이름에 주제어가 든 변경만 남기고,
같은 주제의 반려·승인 대기 건을 참고로 붙인다 (승인 대기 건은 승인 전이라 내용을 적지 않는다).
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tools import queries
from app.assistant.tools.base import (
    MAX_ITEMS,
    TOPIC_SCAN,
    ToolArgs,
    ToolResult,
    build_result,
    filter_by_topic,
    follow_up_rows,
    format_kst,
    matches_topic,
    partial_topic,
    period_note,
    resolve_scoped_period,
    topic_label,
)
from app.core.enums import ApprovalMode, ApprovalStatus
from app.documents.models import DocumentApproval
from app.organizations.models import User

DEFAULT_DAYS = 7
DETAIL_CHANGES = 5  # 5단계 LLM 답변 재료로 넘기는 변경 행 수 (문서당)


def _version_label(base_number: int | None, number: int | None) -> str:
    return f"v{base_number}→v{number}" if base_number else f"v{number} (새 문서)"


def _decision(approval: DocumentApproval, names: dict[int, str]) -> tuple[str, str | None]:
    """(처리 방식 문구, 승인자). 승인 없이 반영된 건은 to_user_id가 제출자라서 승인자로 답하지 않는다."""
    if approval.approval_mode == ApprovalMode.MINOR:
        return "자동 반영(경미)", None
    if approval.approval_mode == ApprovalMode.SKIP:
        return "승인 생략 문서라 바로 반영", None
    approver = names.get(approval.to_user_id)
    label = "자기 승인" if approval.approval_mode == ApprovalMode.SELF else "승인"
    return f"{label}, 승인자 {approver}" if approver else label, approver


async def change_history(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    # 문서·주제를 지정하면 기간을 따로 말하지 않은 한 기간 제한 없이 본다
    terms = args.topic_terms
    since, until, period = resolve_scoped_period(
        args, default_days=None if args.document_name else DEFAULT_DAYS
    )
    rows, total = await queries.list_approved_changes(
        db, user, project_id, team_id,
        since=since, until=until, document_name=args.document_name,
        limit=TOPIC_SCAN if terms else MAX_ITEMS,
    )
    follow = {}
    partial = False
    if terms:
        scanned = rows
        rows = filter_by_topic(terms, scanned)
        partial = partial_topic(terms, rows)
        # 같은 값을 다른 말로 반영한 승인 변경도 잇는다 (무료배송 70,000원 → DLV_FEE 설명 70,000원).
        # 주제가 맞는지 모르는 변경에는 잇지 않는다
        follow = {} if partial else {row[1].version_id: value for row, value in follow_up_rows(rows, scanned)}
        rows = rows + [row for row in scanned if row[1].version_id in follow]
        total = len(rows)

    names = await queries.member_names(db, project_id, {row[0].to_user_id for row in rows})
    lines = []
    for approval, version, team_name, base_number, is_head in rows:
        decision, approver = _decision(approval, names)
        minor = approval.approval_mode == ApprovalMode.MINOR
        summary = " / ".join(version.summary) if version.summary else "요약 없음"
        prefix = f"(같은 값 {follow[version.version_id]}을 반영한 후속 변경) " if version.version_id in follow else ""
        sentence = prefix + (
            f"{version.name} {_version_label(base_number, version.version_number)}"
            f" ({format_kst(approval.decided_at)} {decision}): {summary}"
        )
        lines.append((
            sentence,
            {"doc": version.name,
             "version": f"{'HEAD ' if is_head else ''}v{version.version_number}",
             "section": "3줄 요약" if version.summary else "변경 기록"},
            {"approval_id": approval.approval_id, "version_id": version.version_id,
             "document": version.name, "version_number": version.version_number,
             "base_version_number": base_number, "team": team_name, "minor": minor,
             "decision": decision, "approver": approver,
             # 시각은 화면·문장과 같은 한국 시간 표기로 (UTC 원문을 넘기면 답에 그대로 나온다)
             "decided_at": format_kst(approval.decided_at),
             "version_label": _version_label(base_number, version.version_number),
             "summary": list(version.summary or []),
             "changes": list(version.analysis_changes or [])[:DETAIL_CHANGES],
             "follow_up": version.version_id in follow, **period_note(args, period), **({"topic_match": "partial"} if partial else {})},
        ))

    target = f"'{args.document_name}' " if args.document_name else ""
    if terms:
        target += f"'{topic_label(terms)}' 관련 "
    intro = f"{period} 동안 {target}승인된 변경은 {total}건입니다."
    if partial:
        intro = (f"{period} 동안 {target}승인된 변경은 정확히 일치하는 것을 찾지 못했습니다. "
                 f"낱말 일부만 일치하는 변경은 {total}건이며, 질문하신 내용과 다를 수 있습니다.")
    if terms:
        notes = await open_lines(db, user, project_id, team_id, args)
        if notes and not lines:
            intro = f"{period} 동안 {target}승인된 변경은 없습니다. 참고로 승인되지 않은 변경이 있습니다."
        if notes:  # 승인 변경이 많아도 참고 줄이 잘리지 않게 앞쪽만 남긴다
            lines = lines[:MAX_ITEMS - len(notes)] + notes
            total += len(notes)
    return build_result(
        intro=intro, lines=lines, total=total,
        empty_text=f"{period} 동안 {target}승인된 변경이 없습니다.",
    )


OPEN_LINES = 3  # 주제 질문에 참고로 붙이는 반려·승인 대기 건 수


async def open_lines(db, user, project_id, team_id, args: ToolArgs) -> list:
    """같은 주제(문서 이름 포함)의 반려·승인 대기 변경. 승인 대기는 내용(요약)을 적지 않는다."""
    rows = await queries.list_open_changes(db, user, project_id, team_id, limit=TOPIC_SCAN)
    names = await queries.member_names(db, project_id, {approval.to_user_id for approval, _ in rows})
    lines = []
    for approval, version in rows:
        if args.document_name and args.document_name.lower() not in version.name.lower():
            continue
        if not matches_topic(args.topic_terms, version):
            continue
        approver = names.get(approval.to_user_id)
        if approval.status == ApprovalStatus.REJECTED:
            summary = " / ".join(version.summary) if version.summary else "요약 없음"
            sentence = (f"(참고·반려) {version.name} v{version.version_number} 제출본은 "
                        f"{format_kst(approval.decided_at)}에 {f'{approver} 님이 ' if approver else ''}"
                        f"반려하여 반영되지 않았습니다: {summary}"
                        + (f" — 반려 사유: {approval.reject_reason}" if approval.reject_reason else ""))
            label = "반려"
        else:
            sentence = (f"(참고·승인 대기) {version.name} 변경 요청이 {format_kst(approval.created_at)}에 제출되어 "
                        "승인을 기다리고 있습니다 (승인 전이라 내용은 답하지 않습니다)")
            label = "승인 대기"
        lines.append((
            sentence,
            {"doc": version.name, "version": label, "section": "변경 요청"},
            {"approval_id": approval.approval_id, "version_id": version.version_id, "document": version.name,
             "status": approval.status.value, "approver": approver,
             "summary": list(version.summary or []) if approval.status == ApprovalStatus.REJECTED else []},
        ))
        if len(lines) == OPEN_LINES:
            break
    return lines
