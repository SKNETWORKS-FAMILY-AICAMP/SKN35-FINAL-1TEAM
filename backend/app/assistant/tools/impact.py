"""영향: 승인된 변경이 우리 팀을 알림 대상으로 삼았는지와 확인 응답 현황.

챗봇은 사용자가 보고 있는 화면을 모르므로 "이 변경"은 기본으로 최근 DEFAULT_DAYS일의 승인 변경으로 본다.
문서를 지정하면 그 문서의 마지막 승인 버전 하나만 본다.
판정 근거(팀별 이유·확신도)는 DB에 저장되지 않아 답하지 않는다 (승인 때 남는 것은 확정 팀 ID와 요약뿐).
"""

from __future__ import annotations

import logging
import re

from sqlalchemy.ext.asyncio import AsyncSession

# passages가 tools.base를 가져오므로 이름이 아니라 모듈로 참조한다 (순환 가져오기 방지)
from app.assistant import passages as passage_rules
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
    team_label,
    topic_label,
    versioned_name,
)
from app.assistant.tools.change_history import open_lines
from app.core.enums import ApprovalMode
from app.core.exceptions import ConflictError
from app.notifications import service as notification_service
from app.organizations.models import User

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 14
SCAN_LIMIT = 50  # 우리 팀 대상인 것을 고르기 전에 훑어보는 승인 건수
# 어느 팀이 대상인지 묻는 말. 이때는 질문자 팀이 아니라 대상 팀 전체를 답한다
_ASKS_WHICH_TEAM = re.compile(r"(?:어느|어떤|무슨)\s*팀|누가|누구")
RESPONSE_LABEL = {"NEED_WORK": "작업 필요", "NOT_NEED": "작업 불필요", None: "미응답"}


def asks_which_team(question: str | None) -> bool:
    return bool(_ASKS_WHICH_TEAM.search(question or ""))


def _team_line(status) -> str:
    if not status.recipient_count:
        return f"{status.team_name} 수신자 없음"
    confirmed = "확인 완료" if status.responded_count else "미확인"
    return f"{status.team_name} {confirmed}({status.responded_count}/{status.recipient_count}명)"


NO_WORK = "이 변경으로 이 팀에 요청된 작업은 없습니다."
MAX_KEYS = 3  # 대상이 아닌 이유 참고: 팀 문서에서 찾아 보는 항목 수


async def _stale_note(db, user, project_id, team_id, team: str, terms, versions) -> str:
    """대상 팀이 가진 문서에 바뀐 항목이 옛 값으로 남아 있는 곳. 무엇을 해야 하는지 묻는 말의 답이라 LLM에 맡기지 않는다."""
    summaries = [line for version in versions for line in version.summary or [] if line]
    keys = passage_rules.search_keys(terms, summaries)[:MAX_KEYS]
    if not keys:
        return ""
    rows = await queries.head_passages_with(db, user, project_id, team_id, passage_rules.prefilter(keys, []), owner_team=team, owned=[])
    places = dict.fromkeys(spot for key in keys for spot in passage_rules.stale_places(
        [row for row in rows if row["owner_team"] == team], key, summaries, team, []))
    if not places:
        return ""
    pending = await queries.pending_document_ids(db, project_id)
    waiting = tuple(row["document_name"] for row in rows if row["document_id"] in pending)
    return "이 팀 문서에 옛 값이 남아 있는 곳: " + ", ".join(
        f"{place}({old}{', 새 버전 승인 대기 중' if waiting and place.startswith(waiting) else ''})"
        for place, old, _ in list(places)[:MAX_KEYS]) + "."


async def _untargeted_note(db, user, project_id, team_id, judge_team: int, team: str, us: str, terms, versions) -> str:
    """대상이 아닌 팀에게 참고로 알리는 사실. 판정 이유는 저장되지 않으므로 이유를 지어내지 않고,
    같은 항목의 다른 변경을 이미 알렸는지와 바뀐 항목이 그 팀 문서에 적혀 있는지만 말한다."""
    summaries = [line for version in versions for line in version.summary or [] if line]
    items = passage_rules.changed_items(summaries)
    notes = []
    if items:
        others, _ = await queries.list_approved_changes(
            db, user, project_id, team_id, since=None, until=None, document_name=None, limit=TOPIC_SCAN)
        judged_ids = {version.version_id for version in versions}
        for _, version, *_ in others:
            shared = [item for item in passage_rules.changed_items(version.summary or []) if item in items]
            if version.version_id in judged_ids or not shared:
                continue
            try:
                targets = notification_service.load_impact_targets(version, project_id)
            except ConflictError:
                continue
            if judge_team in targets.team_ids:
                notes.append(f"같은 항목({', '.join(shared[:MAX_KEYS])})이 바뀐 {versioned_name(version)} 변경은 {us}에 알렸습니다.")
                break
    if keys := passage_rules.search_keys(terms, summaries)[:MAX_KEYS]:
        ids = [item for item in passage_rules.changed_words(summaries, terms)[0] if item not in keys]
        owned = await queries.team_items(db, user, project_id, team_id, team)
        rows = await queries.head_passages_with(
            db, user, project_id, team_id, passage_rules.prefilter([*keys, *ids], []), owner_team=team, owned=owned)
        places = {key: passage_rules.written_at(rows, key, team, owned) for key in keys}
        if any(places.values()):
            keys_at: dict[str, list[str]] = {}  # 같은 곳에 적힌 항목은 묶어서 한 번만 쓴다
            for key, place in places.items():
                keys_at.setdefault(place or "없음", []).append(f"'{key}'")
            notes.append("바뀐 항목이 이 팀 관련 문서에 적힌 곳: " + ", ".join(
                f"{'·'.join(names)} {place}" for place, names in keys_at.items()) + ".")
            stale = list(dict.fromkeys(spot for key in keys for spot in passage_rules.stale_places(rows, key, summaries, team, owned)))[:MAX_KEYS]
            if mine := [f"{place}({old})" for place, old, owner in stale if owner == team]:
                notes.append(f"알림과 별개로, 이 팀 문서에 옛 값이 남아 있어 확인이 필요한 곳: {', '.join(mine)}.")
            for place, old, owner in stale:
                if owner != team:
                    notes.append(f"{place}에는 옛 값({old})이 남아 있어, 이 문서를 가진 {team_label(owner)}이 후속으로 고칠 곳입니다.")
            if ids and not any(passage_rules.written_at(rows, item, team, owned) for item in ids):
                # 이름이 비슷한 곳만 있고 실제로 바뀐 산출물은 이 팀 문서에 없다
                shown = ", ".join(ids[:MAX_KEYS]) + (f" 외 {len(ids) - MAX_KEYS}개" if len(ids) > MAX_KEYS else "")
                notes.append(f"실제로 바뀐 산출물({shown})은 이 팀 관련 문서에 적혀 있지 않습니다.")
        else:
            names = ", ".join(f"'{key}'" for key in keys)
            notes.append(f"볼 수 있는 {team} 문서에 바뀐 항목({names})이 적힌 곳을 찾지 못해, 기록과 문서로는 고칠 곳이 확인되지 않습니다.")
    return " ".join(notes)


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
    widened = ""
    if terms:
        scanned = rows
        rows = filter_by_topic(terms, scanned)
        if not rows and since is not None:
            # "이번 배송비 변경"을 이번 주로 읽는 경우가 있다: 그 기간에 없으면 전체 기간에서 찾고 그렇게 밝힌다
            scanned, _ = await queries.list_approved_changes(
                db, user, project_id, team_id, since=None, until=None, document_name=args.document_name, limit=TOPIC_SCAN)
            rows = filter_by_topic(terms, scanned)
            if rows:
                widened = f"{period}에는 관련 승인 변경이 없어 전체 기간에서 찾았습니다. "
                args, period = args.model_copy(update={"period": None}), "전체 기간"
        # 같은 값을 다른 말로 반영한 승인 변경도 잇는다 (무료배송 70,000원 → DLV_FEE 설명 70,000원)
        follow = {row[1].version_id: value for row, value in follow_up_rows(rows, scanned, terms=terms)}
        rows = rows + [row for row in scanned if row[1].version_id in follow]
    explain = single or bool(terms) or args.with_changes  # 대상이 아닌 변경·경미한 변경도 한 줄로 알린다
    # 질문에 다른 팀이 나오면("회원·상품팀 영향 있어?") 그 팀을 기준으로 본다. 없으면 질문자 팀
    teams = await queries.all_team_names(db, project_id)
    asked_team = mentioned_team(args.question, teams)
    judge_team = asked_team or team_id
    # 답변 LLM이 "어느 팀 소속인지 모른다"고 하지 않게 팀 이름을 문장에 넣는다
    my_team = teams.get(judge_team) if judge_team else None
    if judge_team and judge_team != team_id:
        us = team_label(my_team)
    else:
        us = f"우리 팀({my_team})" if my_team else "우리 팀"
    # 팀이 없는 사용자(PM 등)가 팀을 말하지 않았거나 '전체'를 물으면 모든 영향 팀 현황을 본다
    which_team = asks_which_team(args.question) and asked_team is None and args.team != "mine"
    whole_project = judge_team is None or args.team == "all" or which_team
    target_ids: list[int] = []  # 판정 대상 변경들의 영향 팀 (중복 없이)
    judged: list[str] = []  # 판정 대상 승인 변경 (경미한 변경·대상 팀 없는 변경 제외)
    judged_versions = []
    targets_by_change: dict[str, list[int]] = {}
    targeted: list[str] = []  # 그중 judge_team이 대상인 변경

    lines = []
    for approval, version, _, _, is_head in rows:
        label = f"{'HEAD ' if is_head else ''}v{version.version_number}"
        source = {"doc": version.name, "version": label, "section": "영향 팀 · 확인 현황"}
        prefix = f"(같은 값 {follow[version.version_id]} 반영한 후속 변경) " if version.version_id in follow else ""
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
        judged_versions.append(version)
        targets_by_change[f"{version.name} v{version.version_number}"] = targets.team_ids
        target_ids += [target for target in targets.team_ids if target not in target_ids]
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
        if not rows:
            about = topic_label(terms) if terms else args.document_name
            lead = f"{period} 동안 " + (f"'{about}' 관련 " if about else "") + f"승인된 변경이 없어 {us}에 영향이 있는 변경도 없습니다."
        elif judged and not targeted and my_team:
            note = await _untargeted_note(
                db, user, project_id, team_id, judge_team, my_team, us, terms, judged_versions)
            # 알림이 작업 요청이다. "대상이 아니었다"만으로는 작업해야 하는지 묻는 말의 답이 되지 않았다
            lead = f"{lead} {NO_WORK} {note}".strip()
        elif targeted and my_team:
            note = await _stale_note(db, user, project_id, team_id, my_team, terms, judged_versions)
            lead = f"{lead} {note}".strip()
    elif which_team and judged and (terms or single):
        names = ", ".join(teams[target] for target in target_ids if target in teams)
        lead = f"관련 승인 변경 {len(judged)}건의 영향 알림 대상 팀은 {names}입니다." if names else None
        # 변경마다 대상 팀이 다르면 나눠 적는다 (같은 주제라도 뒤따른 일정 변경의 대상 팀이 섞인다)
        if lead and 1 < len(judged) <= MAX_KEYS and len({frozenset(ids) for ids in targets_by_change.values()}) > 1:
            lead += " 변경별 대상: " + " / ".join(
                f"{change} → {', '.join(teams[target] for target in ids if target in teams)}"
                for change, ids in targets_by_change.items()) + "."
        roles = {team["name"]: team["description"] for team in await queries.project_teams(db, project_id)}
        for _, _, item in lines:  # 대상 팀이 무엇을 맡는지 (문서에 적힌 작업 담당과 섞이지 않게)
            item["대상 팀의 담당 업무"] = {status["팀"]: roles.get(status["팀"]) for status in item.get("teams", [])}
    if lead and widened:
        lead = widened + lead
    approved = total = len(lines)
    if terms and args.with_changes:  # 변경 이력 답처럼 같은 주제의 반려·승인 대기 건도 참고로 알린다
        notes = await open_lines(db, user, project_id, team_id, args)
        lines = lines[:MAX_ITEMS - len(notes)] + notes  # 승인 변경이 많아도 참고 줄이 잘리지 않게
        total += len(notes)
    if terms:
        target = f"'{topic_label(terms)}' 관련 " + (f"'{args.document_name}' " if args.document_name else "")
        intro = f"{widened}{period} 동안 {target}승인된 변경 {approved}건의 영향 팀 기준입니다."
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
