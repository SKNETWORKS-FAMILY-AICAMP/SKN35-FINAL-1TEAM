"""변경 이력: 기간 안에 승인된 변경과 검증된 3줄 요약.

주제어(topic_terms)가 있으면 기간 제한 없이 훑어 요약·변경 상세·문서 이름에 주제어가 든 변경만 남기고,
같은 주제의 반려·승인 대기 건을 참고로 붙인다 (승인 대기 건은 승인 전이라 내용을 적지 않는다).
"""

from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import AsyncSession

# passages가 tools.base를 가져오므로 이름이 아니라 모듈로 참조한다 (순환 가져오기 방지)
from app.assistant import passages as passage_rules
from app.assistant.tools import queries
from app.assistant.tools.base import (
    ID_PATTERN,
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
    versioned_name,
)
from app.core.enums import ApprovalMode, ApprovalStatus
from app.documents.models import DocumentApproval, DocumentVersion
from app.organizations.models import User

DEFAULT_DAYS = 7
# 바뀐 이유를 묻는 말. 승인된 변경에는 이유를 저장하지 않으므로 그렇다고 알린다 (반려 사유는 저장한다)
_ASKS_REASON = re.compile(r"(?<![가-힣])왜(?![가-힣])|이유|(?<!반려 )(?<!반려)사유|때문")
REASON_NOTE = "변경 기록에는 바뀐 이유가 따로 저장되어 있지 않습니다."
PERIOD_ITEMS = 15  # 기간으로 물을 때 보여 주는 변경 수 ("지난주 승인된 변경 요약해줘": 한 주에 10건을 넘기도 한다)
STALE_PLACES = 6  # 주제 변경의 옛 값이 아직 남은 곳으로 알리는 수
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
        limit=TOPIC_SCAN if terms else PERIOD_ITEMS,
    )
    follow = {}
    partial = False
    if terms:
        scanned = rows
        rows = filter_by_topic(terms, scanned)
        partial = partial_topic(terms, rows)
        # 같은 값을 다른 말로 반영한 승인 변경도 잇는다 (무료배송 70,000원 → DLV_FEE 설명 70,000원).
        # 주제가 맞는지 모르는 변경에는 잇지 않는다
        follow = {} if partial else {row[1].version_id: value for row, value in follow_up_rows(rows, scanned, terms=terms)}
        rows = rows + [row for row in scanned if row[1].version_id in follow]
        total = len(rows)

    names = await queries.member_names(db, project_id, {row[0].to_user_id for row in rows})
    lines = []
    for approval, version, team_name, base_number, is_head in rows:
        decision, approver = _decision(approval, names)
        minor = approval.approval_mode == ApprovalMode.MINOR
        summary = " / ".join(version.summary) if version.summary else "요약 없음"
        prefix = f"(같은 값 {follow[version.version_id]} 반영한 후속 변경) " if version.version_id in follow else ""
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
    only_open = False  # 승인된 변경 없이 반려·승인 대기만 있다
    if terms:
        notes = await open_lines(db, user, project_id, team_id, args)
        if notes and not lines:
            only_open = True
            intro = f"{period} 동안 {target}승인된 변경은 없습니다. 참고로 승인되지 않은 변경이 있습니다."
        if notes:  # 승인 변경이 많아도 참고 줄이 잘리지 않게 앞쪽만 남긴다
            lines = lines[:MAX_ITEMS - len(notes)] + notes
            total += len(notes)
    # 답변 지침으로 넣으면 문서 내용 질문("이 컬럼은 왜 있어?")까지 거절해서, 이유를 물은 결과 문장에만 붙인다 (26.12.21)
    if rows and _ASKS_REASON.search(args.question or ""):
        intro += f" {REASON_NOTE}"
    if terms and not rows and (last := await _last_approved(db, user, project_id, team_id, terms)):
        intro += f" {last}"
    result = build_result(
        intro=intro, lines=lines, total=total,
        empty_text=f"{period} 동안 {target}승인된 변경이 없습니다.",
        max_items=MAX_ITEMS if terms else PERIOD_ITEMS,
    )
    if terms and rows and not partial:
        main = [row for row in rows if row[1].version_id not in follow]
        result.notes = [
            f"같은 값을 반영한 후속 변경: {row[1].name} v{row[1].version_number} ({format_kst(row[0].decided_at)} 승인) — "
            + " / ".join(row[1].summary or []) for row in rows if row[1].version_id in follow
        ] + await _stale_notes(db, user, project_id, team_id, main, terms)
        result.notes = list(dict.fromkeys(result.notes))  # 같은 변경을 두 문서에 적으면 옛 값 위치가 같다
        if result.notes:  # 규칙 답(LLM 없이)에도 보이게. LLM 답에는 빠진 것만 다시 붙는다
            stale = [note for note in result.notes if note.startswith("아직 옛 값")]
            result.text += "".join(f"\n{note}" for note in stale)
    if only_open:  # LLM이 다시 쓰면 "승인된 변경은 없다"는 결론을 빠뜨리고 반려 내용만 답하기도 한다
        result.final = True
    return result


async def _last_approved(db, user, project_id, team_id, terms: list[str]) -> str | None:
    """주제가 산출물 ID인데 승인된 변경이 없으면, 그 ID가 정의된 문서의 마지막 승인본 ("IF-008 마지막으로 언제 바뀌었어?")."""
    ids = [term for term in terms if ID_PATTERN.fullmatch(term.strip())]
    if not ids:
        return None
    rows = await queries.head_passages_with(db, user, project_id, team_id, ids[:1])
    defining = [row for row in rows if ids[0] in (row.get("heading") or "")] or rows
    if not defining:
        return None
    row = defining[0]
    approved = (await queries.head_approved_at(db, [row["version_id"]])).get(row["version_id"])
    if approved is None and (version := await db.get(DocumentVersion, row["version_id"])):
        approved = version.created_at  # 처음 등록한 문서는 승인 기록 없이 HEAD가 된다
    when = f" ({format_kst(approved)} 반영)" if approved else ""
    return (f"{ids[0]}이(가) 정의된 {row['document_name']}의 마지막 승인본은 v{row['version_number']}{when}이고, "
            "그 뒤로 승인된 변경이 없습니다.")


async def _stale_notes(db, user, project_id, team_id, rows, terms) -> list[str]:
    """주제 변경의 옛 값이 아직 적힌 HEAD 문서 위치 ("리드타임 바뀐 이력": 업무프로세스 P-03 BR-08은 아직 7영업일)."""
    changes, _ = passage_rules.value_changes([line for row in rows for line in row[1].summary or []], terms)
    if not changes:
        return []
    passages = await queries.head_passages_with(
        db, user, project_id, team_id, list(dict.fromkeys(change.old for change in changes)))
    notes = []
    for change in changes:
        places = [f"{row['document_name']} {place}" for found, row, place in passage_rules.unreflected_places(passages, [change])]
        if places:
            shown = ", ".join(places[:STALE_PLACES]) + (f" 외 {len(places) - STALE_PLACES}곳" if len(places) > STALE_PLACES else "")
            notes.append(f"아직 옛 값({change.old})이 적힌 곳: {shown}")
    return notes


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
            sentence = (f"(참고·반려) {versioned_name(version)} 제출본은 "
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
