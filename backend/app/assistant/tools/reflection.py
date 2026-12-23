"""변경 반영 확인: 승인된 변경의 옛 값이 아직 남아 있는 HEAD 문서를 찾는다 ("정책서 바뀐 거 다 반영됐어?").

알림 응답은 팀이 확인했는지만 알려 주고 문서를 고쳤는지는 알려 주지 않는다. 그래서 문서를 직접 비교한다.
요약의 "옛 값 → 새 값"에서 숫자 값만 비교할 수 있다. 비교하지 못한 변경은 못 했다고 알린다.
"""

from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import AsyncSession

# passages가 tools.base를 가져오므로 이름이 아니라 모듈로 참조한다 (순환 가져오기 방지)
from app.assistant import passages as passage_rules
from app.assistant.tools import queries
from app.assistant.tools.base import (
    TOPIC_SCAN,
    ToolArgs,
    ToolResult,
    filter_by_topic,
    format_kst,
    resolve_scoped_period,
    topic_label,
)
from app.assistant.tools.find_head import _strip_kind
from app.organizations.models import User

MAX_PLACES = 12  # 답에 적는 위치 수
MAX_UNCHECKED = 3  # 비교하지 못했다고 적는 변경 수

_REFLECTED = re.compile(
    r"(?:다|모두|전부|제대로|빠짐\s*없이)\s*(?:반영|적용)|(?:반영|적용)(?:이|은)?\s*(?:다|모두|전부|안|못|덜)\s*(?:됐|된|되|했|한)"
    r"|(?:반영|적용)(?:이|은)?\s*(?:되|하)지\s*(?:않|못)|(?:안|못|덜)\s*(?:반영|적용)|미반영|반영\s*(?:누락|빠진)|옛\s*값"
    # "화면설계서에 반영됐어?": 대상이 문서면 '다·안' 없이도 확인 질문이다 ("주문에 적용된 시점"은 아니다)
    r"|(?:설계서|정의서|기준서|정책서|계획서|결과서|문서)(?:에|에도|까지)\s*(?:반영|적용)(?:이|은)?\s*(?:됐|되었|돼\s*있|했)(?:어|나|니|는지|을까|습니까)")
_CHANGE = re.compile(r"바뀐|바뀌|바꾼|변경|개정|수정|미반영|옛\s*값|(?:반영|적용)\s*(?:안|덜|못)\s*(?:된|한)\s*(?:곳|데|문서|거|것)")


# "허용 오차 문서마다 다른데 뭐가 맞아?": 문서끼리 값이 다를 때 어느 값이 기준인지 (승인된 최신 변경이 기준이다)
_ASKS_CORRECT = re.compile(r"(?:뭐|무엇|어느|어떤)\s*(?:가|게|것이|거|값이|문서가|쪽이)?\s*(?:맞|정답|기준)")
_DIFFERENT = re.compile(r"다르|다른|달라|틀리|안\s*맞|불일치")
_NOT_TOPIC = {"문서", "문서마다", "다른데", "다른", "뭐가", "맞아", "어느", "어떤", "기준", "정답"}


def asks_which_correct(question: str) -> bool:
    return bool(_ASKS_CORRECT.search(question) and _DIFFERENT.search(question))


def correct_topic(question: str) -> list[str]:
    """"허용 오차 문서마다 다른데 뭐가 맞아?" → ['허용 오차']: 값이 다르다고 한 말 앞부분."""
    head = re.split(r"(?:이|가|은|는)?\s*(?:문서|파일)?\s*(?:마다|끼리|별로)?\s*(?:다르|다른|달라|틀리|안\s*맞|불일치)", question)[0]
    return [head.strip()] if head.strip() and head.strip() not in _NOT_TOPIC else []


def asks_reflection(question: str) -> bool:
    """승인된 변경이 다른 문서까지 반영됐는지 묻는 말. "전표가 다 반영됐어?"처럼 업무 데이터를 묻는 말은 아니다."""
    return bool(_REFLECTED.search(question) and _CHANGE.search(question))


def _standard_lines(changes: list[passage_rules.ValueChange], rows: list) -> list[str]:
    """새 값마다 한 문장 ("승인된 변경 기준으로는 ±1%가 맞아요 (04_구매정책기준서.hwpx v3 11/11 승인, …)")."""
    lines = []
    for new in dict.fromkeys(change.new for change in changes):
        labels = [change.label for change in changes if change.new == new]
        sources = list(dict.fromkeys(
            f"{version.name} v{version.version_number} {format_kst(approval.decided_at)} 승인"
            for approval, version, *_ in reversed(rows)  # 먼저 승인된 것부터
            if any(label in line for line in version.summary or [] for label in labels)))
        where = f" ({', '.join(sources[:3])})" if sources else ""
        lines.append(f"승인된 변경 기준 값은 {new}예요{where}.")
    return lines[:3]


async def reflection(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    since, until, period = resolve_scoped_period(args, default_days=None)
    rows, _ = await queries.list_approved_changes(
        db, user, project_id, team_id, since=since, until=until, document_name=args.document_name, limit=TOPIC_SCAN)
    if not rows and args.document_name and (core := _strip_kind(args.document_name)) != args.document_name:
        # '정책서'는 '04_구매정책기준서'에 글자 그대로 들어 있지 않다 → '정책'으로 찾는다
        rows, _ = await queries.list_approved_changes(
            db, user, project_id, team_id, since=since, until=until, document_name=core, limit=TOPIC_SCAN)
    if args.topic_terms:
        rows = filter_by_topic(args.topic_terms, rows)
    subject = " ".join(filter(None, [
        f"'{args.document_name}'" if args.document_name else "",
        f"'{topic_label(args.topic_terms)}'" if args.topic_terms else ""])) or "프로젝트 문서"
    if not rows:
        return ToolResult(text=f"{period} 동안 {subject}의 승인된 변경을 찾지 못해 반영 여부를 확인할 수 없어요.", empty=True)

    summaries = [line for row in rows for line in row[1].summary or [] if line]
    changes, unchecked = passage_rules.value_changes(summaries, args.topic_terms)
    found: list[tuple[passage_rules.ValueChange, dict, str]] = []
    if changes:
        passages = await queries.head_passages_with(
            db, user, project_id, team_id, list(dict.fromkeys(change.old for change in changes)))
        my_team = (await queries.all_team_names(db, project_id)).get(team_id) if args.team == "mine" else None
        found = [item for item in passage_rules.unreflected_places(passages, changes) if my_team in (None, item[1]["owner_team"])]
    pending = await queries.pending_document_ids(db, project_id)

    notes = []
    if unchecked:
        shown = ", ".join(f"'{part}'" for part in unchecked[:MAX_UNCHECKED])
        more = f" 외 {len(unchecked) - MAX_UNCHECKED}건" if len(unchecked) > MAX_UNCHECKED else ""
        notes.append(f"숫자로 비교할 수 없는 변경({shown}{more})은 확인하지 못했어요.")
    if hidden := await queries.count_hidden_heads(db, project_id, team_id):
        notes.append(f"볼 수 없는 팀 내부 문서 {hidden}개는 확인하지 못했어요.")

    if not found:
        if not changes:
            text = f"{subject}의 승인된 변경에 옛 값과 새 값이 숫자로 적힌 것이 없어, 다른 문서에 반영됐는지 비교하지 못했어요."
            return ToolResult(text=" ".join([text, *notes[1 if unchecked else 0:]]), empty=True)
        checked = ", ".join(f"{change.label}" for change in changes[:MAX_UNCHECKED])
        scope = "우리 팀 문서" if args.team == "mine" else "볼 수 있는 최신 문서"
        return ToolResult(
            text=" ".join([f"{subject} 변경의 옛 값이 남아 있는 곳을 {scope}에서 찾지 못했어요 (확인한 변경: {checked}).", *notes]), empty=True)

    shown = found[:MAX_PLACES]
    lines: dict[str, list[str]] = {}
    items, sources = [], []
    for number, (change, row, place) in enumerate(shown, 1):
        waiting = ", 새 버전 승인 대기 중" if row["document_id"] in pending else ""
        lines.setdefault(change.label, []).append(f"{row['document_name']} {place} ({row['owner_team']}{waiting}) [{number}]")
        sources.append({"doc": row["document_name"], "version": f"HEAD v{row['version_number']}", "section": place, "version_id": row["version_id"]})
        items.append({"변경": change.label, "남아 있는 옛 값": change.old, "위치": place, "소유 팀": row["owner_team"], "내용": row["text"]})
    more = f"\n외 {len(found) - MAX_PLACES}곳이 더 있어요." if len(found) > MAX_PLACES else ""
    first = f"아직 다 반영되지 않았어요. {subject} 변경의 옛 값이 남아 있는 곳이 {len(found)}곳이에요."
    if asks_which_correct(args.question or ""):
        first = " ".join(_standard_lines(changes, rows)) + f" 다른 값은 반영되지 않은 옛 값이에요. 옛 값이 남은 곳은 {len(found)}곳이에요."
    text = "\n".join([
        first,
        *(f"- {label}: {', '.join(places)}" for label, places in lines.items())]) + more
    return ToolResult(items=items, sources=sources, text="\n".join([text, *notes]), final=True)
