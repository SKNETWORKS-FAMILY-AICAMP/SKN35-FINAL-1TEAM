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
    MAX_ITEMS,
    TOPIC_SCAN,
    ToolArgs,
    ToolResult,
    build_result,
    filter_by_topic,
    follow_up_rows,
    format_kst,
    mentioned_team,
    period_note,
    resolve_scoped_period,
    topic_label,
)
from app.assistant.tools.change_history import open_lines
from app.core.enums import ApprovalMode
from app.core.exceptions import ConflictError
from app.notifications import service as notification_service
from app.organizations.models import User

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 14
SCAN_LIMIT = 50  # 우리 팀 대상인 것을 고르기 전에 훑어보는 승인 건수
RESPONSE_LABEL = {"NEED_WORK": "작업 필요", "NOT_NEED": "작업 불필요", None: "미응답"}


def _team_line(status) -> str:
    if not status.recipient_count:
        return f"{status.team_name} 수신자 없음"
    confirmed = "확인 완료" if status.responded_count else "미확인"
    return f"{status.team_name} {confirmed}({status.responded_count}/{status.recipient_count}명)"


def _team_item(status) -> dict:
    """팀 응답 현황. LLM이 항목 이름을 답에 그대로 옮기기도 해서 한글로 적는다."""
    return {"팀": status.team_name, "알림 받은 팀원 수": status.recipient_count, "응답한 팀원 수": status.responded_count,
            "작업 필요로 응답한 팀원 수": status.need_work_count, "응답한 팀원": status.responders}


async def impact(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    # 주제어가 있으면 기간 제한 없이 그 주제의 승인 변경을 모두 보고, 우리 팀이 대상이 아닌 변경도 알린다
    terms = args.topic_terms
    single = bool(args.document_name) and not terms
    since, until, period = resolve_scoped_period(args, default_days=None if single else DEFAULT_DAYS)
    rows, _ = await queries.list_approved_changes(
        db, user, project_id, team_id,
        since=since, until=until, document_name=args.document_name,
        limit=1 if single else TOPIC_SCAN if terms else SCAN_LIMIT,
    )
    follow: dict[int, str] = {}
    if terms:
        scanned = rows
        rows = filter_by_topic(terms, scanned)
        # 같은 값을 다른 말로 반영한 승인 변경도 잇는다 (무료배송 70,000원 → DLV_FEE 설명 70,000원)
        follow = {row[1].version_id: value for row, value in follow_up_rows(rows, scanned)}
        rows = rows + [row for row in scanned if row[1].version_id in follow]
    explain = single or bool(terms) or args.with_changes  # 대상이 아닌 변경·경미한 변경도 한 줄로 알린다
    # 질문에 다른 팀이 나오면("회원·상품팀 영향 있어?") 그 팀을 기준으로 본다. 없으면 질문자 팀
    teams = await queries.all_team_names(db, project_id)
    asked_team = mentioned_team(args.question, teams)
    judge_team = asked_team or team_id
    # 답변 LLM이 "어느 팀 소속인지 모른다"고 하지 않게 팀 이름을 문장에 넣는다
    my_team = teams.get(judge_team) if judge_team else None
    if judge_team and judge_team != team_id:
        us = f"{my_team} 팀"
    else:
        us = f"우리 팀({my_team})" if my_team else "우리 팀"
    # 팀이 없는 사용자(PM 등)가 팀을 말하지 않았거나 '전체'를 물으면 모든 영향 팀 현황을 본다
    whole_project = judge_team is None or args.team == "all"
    judged: list[str] = []  # 판정 대상 승인 변경 (경미한 변경·대상 팀 없는 변경 제외)
    targeted: list[str] = []  # 그중 judge_team이 대상인 변경

    lines = []
    for approval, version, _, _, is_head in rows:
        label = f"{'HEAD ' if is_head else ''}v{version.version_number}"
        source = {"doc": version.name, "version": label, "section": "영향 팀 · 확인 현황"}
        prefix = f"(같은 값 {follow[version.version_id]}을 반영한 후속 변경) " if version.version_id in follow else ""
        item = {"approval_id": approval.approval_id, "version_id": version.version_id,
                "document": version.name, "version_number": version.version_number,
                "decided_at": format_kst(approval.decided_at), **period_note(args, period)}
        # 대상이 아닌 변경도 무엇이 바뀌었는지는 답할 수 있게 내용을 붙인다
        contents = [line.strip() for line in version.summary or [] if line and line.strip()]
        changed = " · 변경 내용: " + " / ".join(contents) if contents else ""
        if approval.approval_mode == ApprovalMode.MINOR:
            if explain:
                lines.append((f"{version.name} {label}은 경미한 변경으로 자동 반영되어 영향 팀 알림이 없었습니다." + changed,
                               source, {**item, "minor": True, "summary": contents}))
            continue
        try:
            targets = notification_service.load_impact_targets(version, project_id)
        except ConflictError:
            logger.warning("영향 팀 대상이 잘못된 승인: approval_id=%s", approval.approval_id)
            continue
        if not targets.team_ids:
            if args.with_changes:
                lines.append((f"{version.name} {label} ({format_kst(approval.decided_at)} 승인)은 알림 대상 팀이 없었습니다."
                              + changed, source, {**item, "my_team_targeted": False, "summary": contents}))
            continue
        judged.append(f"{version.name} {label}")
        if judge_team in targets.team_ids:
            targeted.append(f"{version.name} {label}")
        included = whole_project or judge_team in targets.team_ids
        if not included:
            if explain:
                # 다른 팀을 물을 수도 있어("회원·상품팀 영향 있어?") 알림 대상 팀 이름도 적는다
                names = await queries.team_names(db, project_id, targets.team_ids)
                target_teams = ", ".join(names.get(i, f"팀 {i}") for i in targets.team_ids)
                sentence = prefix + (
                    f"{version.name} {label} ({format_kst(approval.decided_at)} 승인)은 {us}이 알림 대상이 아니었습니다. "
                    f"알림 대상 팀: {target_teams}. AI 판정에서 영향 없음으로 보았거나 제출자·승인권자가 제외한 경우입니다."
                ) + changed
                lines.append((sentence, source, {**item, "my_team": my_team, "my_team_targeted": False,
                                                 "target_teams": target_teams, "summary": contents}))
            continue

        statuses, mine = await notification_service.get_version_impact(
            db, approval, version, project_id, user
        )
        if whole_project:
            team_lines = ", ".join(_team_line(status) for status in statuses) or "대상 팀 없음"
            sentence = prefix + f"{version.name} {label} ({format_kst(approval.decided_at)} 승인) 영향 팀: {team_lines}"
        else:
            my_status = next((s for s in statuses if s.team_id == judge_team), None)
            mine_text = (f"내 응답: {RESPONSE_LABEL.get(mine.response if mine else None, '미응답')}, "
                         if judge_team == team_id else "")
            sentence = prefix + (
                f"{version.name} {label} ({format_kst(approval.decided_at)} 승인)은 {us}이 영향 대상입니다. "
                + mine_text + (f"팀 {_team_line(my_status)}" if my_status else "")
            ).rstrip(", ")
            if explain:  # 주제·문서를 물으면 다른 대상 팀 현황도 붙인다
                sentence += " · 전체 영향 팀: " + ", ".join(_team_line(status) for status in statuses)
        if targets.summary:
            # 승인 때 저장된 요약은 줄바꿈으로 이어진 3줄이다
            sentence += " · 요약: " + " / ".join(line.strip() for line in targets.summary.splitlines() if line.strip())
        lines.append((
            sentence, source,
            {**item, "my_team": my_team,
             "my_team_targeted": not whole_project or (judge_team in targets.team_ids),
             "follow_up": version.version_id in follow,
             "summary": targets.summary,
             "my_response": RESPONSE_LABEL.get(mine.response) if mine else None,
             "teams": [_team_item(status) for status in statuses]},
        ))

    lead = None
    if (terms or single or args.with_changes) and not whole_project:
        lead = _verdict(us, judged, targeted, terms, args, period)
        if args.with_changes and not rows:
            about = topic_label(terms) if terms else args.document_name
            lead = f"{period} 동안 " + (f"'{about}' 관련 " if about else "") + f"승인된 변경이 없어 {us}에 영향이 있는 변경도 없습니다."
    approved = total = len(lines)
    if terms and args.with_changes:  # 변경 이력 답처럼 같은 주제의 반려·승인 대기 건도 참고로 알린다
        notes = await open_lines(db, user, project_id, team_id, args)
        lines = lines[:MAX_ITEMS - len(notes)] + notes  # 승인 변경이 많아도 참고 줄이 잘리지 않게
        total += len(notes)
    if terms:
        target = f"'{topic_label(terms)}' 관련 " + (f"'{args.document_name}' " if args.document_name else "")
        intro = f"{period} 동안 {target}승인된 변경 {approved}건의 영향 팀 기준입니다."
        empty = f"{period} 동안 {target}승인된 변경을 찾지 못했습니다."
    elif single:
        intro = f"'{args.document_name}'의 마지막 승인 변경 기준입니다."
        empty = f"'{args.document_name}' 문서에서 승인된 변경을 찾지 못했습니다."
    elif args.with_changes:
        intro = f"{period} 동안 승인된 변경 {len(lines)}건의 내용과 영향 팀 기준입니다."
        empty = f"{period} 동안 승인된 변경이 없습니다."
    elif whole_project:
        intro = f"{period} 동안 영향 팀 알림이 나간 변경은 {len(lines)}건입니다."
        empty = f"{period} 동안 영향 팀 알림이 나간 변경이 없습니다."
    else:
        intro = f"{period} 동안 {us}이 영향 대상인 변경은 {len(lines)}건입니다."
        empty = f"{period} 동안 {us}이 영향 대상인 변경이 없습니다."
    return build_result(intro=intro, lines=lines, total=total, empty_text=empty, lead=lead)


def _verdict(us: str, judged: list[str], targeted: list[str], terms, args: ToolArgs, period: str) -> str:
    """질문한 팀이 영향 대상인지 한 문장 (답 첫 문장으로 고정한다). 알림 기록으로만 판정한다.
    한 건이면 그 변경 이름을 적는다 ("1건 모두"는 다른 문서의 알림까지 없다는 말로 읽혔다)."""
    if not judged:
        if terms or args.document_name:
            subject = f"'{topic_label(terms) if terms else args.document_name}'"
        else:
            subject = period
        return f"{subject} 관련 승인 변경의 영향 팀 기록이 없어 {us}이 대상인 기록도 없습니다."
    if len(judged) == 1:
        verdict = "영향 대상입니다" if targeted else "영향 알림 대상이 아니었습니다"
        return f"{us}은 {judged[0]} 승인 변경의 {verdict}."
    if not targeted:
        return f"{us}은 관련 승인 변경 {len(judged)}건 모두 영향 알림 대상이 아니었습니다."
    shown = ", ".join(targeted[:3]) + (f" 외 {len(targeted) - 3}건" if len(targeted) > 3 else "")
    return f"{us}은 관련 승인 변경 {len(judged)}건 중 {len(targeted)}건의 영향 대상입니다 ({shown})."
