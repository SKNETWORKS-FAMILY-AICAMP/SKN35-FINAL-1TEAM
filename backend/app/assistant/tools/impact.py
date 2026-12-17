"""영향: 승인된 변경이 우리 팀을 알림 대상으로 삼았는지와 확인 응답 현황.

챗봇은 사용자가 보고 있는 화면을 모르므로 "이 변경"은 기본으로 최근 DEFAULT_DAYS일의 승인 변경으로 본다.
문서를 지정하면 그 문서의 마지막 승인 버전 하나만 본다.
판정 근거(팀별 이유·확신도)는 DB에 저장되지 않아 답하지 않는다 (승인 때 남는 것은 확정 팀 ID와 요약뿐).
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tools import queries
from app.assistant.tools.base import (
    ToolArgs,
    ToolResult,
    build_result,
    format_kst,
    resolve_period,
)
from app.core.enums import ApprovalMode
from app.core.exceptions import ConflictError
from app.notifications import service as notification_service
from app.organizations.models import User

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 14
SCAN_LIMIT = 50  # 우리 팀 대상인 것을 고르기 전에 훑어보는 승인 건수
RESPONSE_LABEL = {"NEED_WORK": "작업 필요", "NOT_NEED": "작업 없음", None: "미응답"}


def _team_line(status) -> str:
    if not status.recipient_count:
        return f"{status.team_name} 수신자 없음"
    confirmed = "확인 완료" if status.responded_count else "미확인"
    return f"{status.team_name} {confirmed}({status.responded_count}/{status.recipient_count}명)"


async def impact(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    single = bool(args.document_name)
    since, until, period = resolve_period(args, default_days=None if single else DEFAULT_DAYS)
    rows, _ = await queries.list_approved_changes(
        db, user, project_id, team_id,
        since=since, until=until, document_name=args.document_name,
        limit=1 if single else SCAN_LIMIT,
    )
    # 팀이 없는 사용자(PM 등)나 '전체'를 물으면 모든 영향 팀 현황을 본다
    whole_project = team_id is None or args.team == "all"

    lines = []
    for approval, version, _, _, is_head in rows:
        label = f"{'HEAD ' if is_head else ''}v{version.version_number}"
        source = {"doc": version.name, "version": label, "section": "영향 팀 · 확인 현황"}
        item = {"approval_id": approval.approval_id, "version_id": version.version_id,
                "document": version.name, "version_number": version.version_number,
                "decided_at": approval.decided_at.isoformat() if approval.decided_at else None}
        if approval.approval_mode == ApprovalMode.MINOR:
            if single:
                lines.append((f"{version.name} {label}은 경미한 변경으로 자동 반영되어 영향 팀 알림이 없었습니다.",
                               source, {**item, "minor": True}))
            continue
        try:
            targets = notification_service.load_impact_targets(version, project_id)
        except ConflictError:
            logger.warning("영향 팀 대상이 잘못된 승인: approval_id=%s", approval.approval_id)
            continue
        if not targets.team_ids:
            continue
        included = whole_project or team_id in targets.team_ids
        if not included:
            if single:
                sentence = (
                    f"{version.name} {label} ({format_kst(approval.decided_at)} 승인)은 우리 팀이 알림 대상이 아니었습니다. "
                    "AI 판정에서 영향 없음으로 보았거나 제출자·승인권자가 제외한 경우입니다."
                )
                lines.append((sentence, source, {**item, "my_team_targeted": False}))
            continue

        statuses, mine = await notification_service.get_version_impact(
            db, approval, version, project_id, user
        )
        if whole_project:
            teams = ", ".join(_team_line(status) for status in statuses) or "대상 팀 없음"
            sentence = f"{version.name} {label} ({format_kst(approval.decided_at)} 승인) 영향 팀: {teams}"
        else:
            my_status = next((s for s in statuses if s.team_id == team_id), None)
            sentence = (
                f"{version.name} {label} ({format_kst(approval.decided_at)} 승인)은 우리 팀이 영향 대상입니다. "
                f"내 응답: {RESPONSE_LABEL.get(mine.response if mine else None, '미응답')}"
                + (f", 팀 {_team_line(my_status)}" if my_status else "")
            )
        if targets.summary:
            # 승인 때 저장된 요약은 줄바꿈으로 이어진 3줄이다
            sentence += " · 요약: " + " / ".join(line.strip() for line in targets.summary.splitlines() if line.strip())
        lines.append((
            sentence, source,
            {**item, "my_team_targeted": not whole_project or (team_id in targets.team_ids),
             "summary": targets.summary,
             "my_response": mine.response if mine else None,
             "teams": [status.model_dump() for status in statuses]},
        ))

    if single:
        intro = f"'{args.document_name}'의 마지막 승인 변경 기준입니다."
        empty = f"'{args.document_name}' 문서에서 승인된 변경을 찾지 못했습니다."
    elif whole_project:
        intro = f"{period} 동안 영향 팀 알림이 나간 변경은 {len(lines)}건입니다."
        empty = f"{period} 동안 영향 팀 알림이 나간 변경이 없습니다."
    else:
        intro = f"{period} 동안 우리 팀이 영향 대상인 변경은 {len(lines)}건입니다."
        empty = f"{period} 동안 우리 팀이 영향 대상인 변경이 없습니다."
    return build_result(intro=intro, lines=lines, total=len(lines), empty_text=empty)
