"""변경 이력: 기간 안에 승인된 변경과 검증된 3줄 요약."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tools import queries
from app.assistant.tools.base import (
    MAX_ITEMS,
    ToolArgs,
    ToolResult,
    build_result,
    format_kst,
    resolve_period,
)
from app.core.enums import ApprovalMode
from app.organizations.models import User

DEFAULT_DAYS = 7
DETAIL_CHANGES = 5  # 5단계 LLM 답변 재료로 넘기는 변경 행 수 (문서당)


def _version_label(base_number: int | None, number: int | None) -> str:
    return f"v{base_number}→v{number}" if base_number else f"v{number} (새 문서)"


async def change_history(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    # 문서를 지정하면 기간 제한 없이 그 문서의 승인 이력을 본다
    since, until, period = resolve_period(
        args, default_days=None if args.document_name else DEFAULT_DAYS
    )
    rows, total = await queries.list_approved_changes(
        db, user, project_id, team_id,
        since=since, until=until, document_name=args.document_name, limit=MAX_ITEMS,
    )

    lines = []
    for approval, version, team_name, base_number, is_head in rows:
        minor = approval.approval_mode == ApprovalMode.MINOR
        summary = " / ".join(version.summary) if version.summary else "요약 없음"
        sentence = (
            f"{version.name} {_version_label(base_number, version.version_number)}"
            f" ({format_kst(approval.decided_at)} {'자동 반영(경미)' if minor else '승인'}): {summary}"
        )
        lines.append((
            sentence,
            {"doc": version.name,
             "version": f"{'HEAD ' if is_head else ''}v{version.version_number}",
             "section": "3줄 요약" if version.summary else "변경 기록"},
            {"approval_id": approval.approval_id, "version_id": version.version_id,
             "document": version.name, "version_number": version.version_number,
             "base_version_number": base_number, "team": team_name, "minor": minor,
             "decided_at": approval.decided_at.isoformat() if approval.decided_at else None,
             "summary": list(version.summary or []),
             "changes_count": len(version.analysis_changes or []),
             "changes": list(version.analysis_changes or [])[:DETAIL_CHANGES]},
        ))

    target = f"'{args.document_name}' " if args.document_name else ""
    return build_result(
        intro=f"{period} 동안 {target}승인된 변경은 {total}건입니다.",
        lines=lines, total=total,
        empty_text=f"{period} 동안 {target}승인된 변경이 없습니다.",
    )
