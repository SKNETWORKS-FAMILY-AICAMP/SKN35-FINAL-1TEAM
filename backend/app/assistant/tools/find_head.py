"""HEAD(승인된 최신본) 문서 찾기."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tools import queries
from app.assistant.tools.base import ToolArgs, ToolResult, build_result, format_kst
from app.documents import repository as doc_repo
from app.organizations.models import User

SIMILAR_NAMES = 5  # 문서를 찾지 못했을 때 보여 주는 비슷한 문서 이름 수
# 문서 이름 끝의 종류 말. 빼고 남은 핵심어로 맞춘다 ("데이터 이행 정책서" → 데이터이행계획서)
_KIND_SUFFIX = re.compile(r"(정의서|계획서|정책서|설계서|결과서|기준서|명세서|목록|일정표|가이드|문서)+$")
_NAME_PREFIX = re.compile(r"^\s*(\[[^\]]*\]\s*)?\d+[_.\-\s]+")


def _core(name: str) -> str:
    core = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name.strip())
    return _NAME_PREFIX.sub("", core)


def _strip_kind(text: str) -> str:
    return _KIND_SUFFIX.sub("", text) or text


def name_stem(name: str) -> str:
    """'08_데이터이행계획서.docx' → '데이터이행'. 공백·밑줄을 빼고 앞 번호·확장자·종류 말을 지운다."""
    return _strip_kind(re.sub(r"[\s_]+", "", _core(name)))


def name_parts(name: str) -> list[str]:
    """'06_인터페이스정의서_협력사포털.docx' → ['인터페이스', '협력사포털']. 밑줄로 나눈 조각마다 종류 말을 지운다."""
    return [_strip_kind(re.sub(r"\s+", "", part)) for part in _core(name).split("_") if part.strip()]


def _compact(text: str) -> str:
    return re.sub(r"[\s_]+", "", text or "")


def mentions(question: str, name: str) -> bool:
    """질문이 문서 이름의 핵심어(3자 이상)를 담고 있는가. 조각 순서가 바뀌어도 모든 조각이 있으면 맞다
    ("협력사포털 인터페이스정의서" → 06_인터페이스정의서_협력사포털)."""
    compact = _compact(question).lower()
    stem = name_stem(name)
    if len(stem) >= 3 and stem.lower() in compact:
        return True
    parts = [part.lower() for part in name_parts(name) if len(part) >= 2]
    return len(parts) > 1 and all(part in compact for part in parts)


def mentions_loosely(question: str, name: str) -> bool:
    """이름 조각 하나(3자 이상)라도 질문에 있는가. 볼 수 없는 문서를 가리키는지 맞출 때만 쓴다
    ("데이터 이행 정책서" → 11_데이터이행_보관정책서)."""
    compact = _compact(question).lower()
    return mentions(question, name) or any(
        len(part) >= 3 and part.lower() in compact for part in name_parts(name)
    )


def match_names(question: str, names: list[str]) -> list[str]:
    """질문이 이름으로 가리키는 문서들."""
    return [name for name in names if mentions(question, name)]


LIST_WORDS = ("목록", "전체", "모든", "모두", "다 보여", "리스트", "뭐 있", "뭐가 있", "어떤 문서")


def asks_for_list(question: str) -> bool:
    """특정 문서가 아니라 최신본 목록을 달라는 질문."""
    return any(word in question for word in LIST_WORDS)


def similar_names(question: str, names: list[str]) -> list[str]:
    compact = _compact(question)
    scored = sorted(names, key=lambda name: SequenceMatcher(None, name_stem(name), compact).ratio(), reverse=True)
    return scored[:SIMILAR_NAMES]


async def find_head(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    # 권한(멤버·회사·팀 내부) 조건은 list_head_documents에 있다
    rows = await doc_repo.list_head_documents(db, user, project_id)
    visible = [row[1].name for row in rows]
    question = args.question or ""
    specific = bool(args.document_name or args.topic_terms or args.document_candidates is not None)

    if args.document_name:
        keyword = args.document_name.lower()
        rows = [row for row in rows if keyword in row[1].name.lower()]
    elif question and (matched := match_names(question, visible)):
        # 분류가 문서 이름을 고르지 못한 경우 (Decisions 경로·조각 순서가 다른 이름)
        rows = [row for row in rows if row[1].name in matched]
        specific = True
    elif question:
        # 볼 수 있는 문서 이름은 없고 다른 팀의 팀 내부 문서 이름이 있으면, 목록 대신 볼 수 없다고 알린다
        hidden = [team for name, team in await queries.hidden_heads(db, project_id, team_id)
                  if mentions_loosely(question, name)]
        if hidden:
            owner = f" 필요하면 소유 팀({hidden[0]})에 요청하세요." if hidden[0] else ""
            return ToolResult(text=f"요청한 문서는 다른 팀의 팀 내부 문서라 볼 수 없어요.{owner}", empty=True)
    if not args.document_name and not (question and match_names(question, visible)) \
            and args.document_candidates is not None:
        order = {name: rank for rank, name in enumerate(args.document_candidates)}
        rows = sorted((row for row in rows if row[1].name in order), key=lambda row: order[row[1].name])
    if args.team == "mine":
        if team_id is None:
            return ToolResult(text="소속 팀이 없어 '우리 팀' 문서를 고를 수 없습니다. 문서 이름으로 물어봐 주세요.", empty=True)
        rows = [row for row in rows if row[1].project_team_id == team_id]

    if not rows and specific:
        # 전체 목록 대신 되묻는다
        names = ", ".join(similar_names(question, visible)) if question else ""
        return ToolResult(
            text="어떤 문서인지 찾지 못했어요. 문서 이름으로 다시 물어봐 주세요."
            + (f" 볼 수 있는 비슷한 문서: {names}" if names else ""),
            empty=True,
        )

    approved = await queries.head_approved_at(db, [row[1].version_id for row in rows])
    single = len(rows) == 1
    lines = []
    for document, version, team_name, owner, pending in rows:
        decided = approved.get(version.version_id)
        reflected = f"승인 반영 {format_kst(decided)}" if decided else f"등록 {format_kst(version.created_at)}"
        sentence = (
            f"{version.name}: HEAD v{version.version_number} ({team_name or 'PM 문서'}, "
            f"담당 {owner}, {reflected})"
        )
        if pending:
            sentence += (f" · 지금 볼 수 있는 최신본은 HEAD v{version.version_number}입니다. "
                         "새 버전이 승인 대기 중이라 아직 반영 전입니다")
        summary = list(version.summary or [])
        if single and summary:  # 문서 하나면 이 버전에서 바뀐 내용(승인 때 3줄 요약)도 붙인다
            sentence += " · 이 버전 변경 요약: " + " / ".join(summary)
        lines.append((
            sentence,
            {"doc": version.name, "version": f"HEAD v{version.version_number}", "section": "문서 정보",
             "document_id": document.document_id},
            {"document_id": document.document_id, "version_id": version.version_id,
             "document": version.name, "version_number": version.version_number,
             "team": team_name, "owner": owner, "pending": bool(pending),
             "reflected_at": (decided or version.created_at).isoformat(), "approved": bool(decided),
             **({"summary": summary} if single and summary else {})},
        ))

    if args.document_candidates:
        scope = "질문과 관련된"
    elif args.team == "mine":
        scope = "우리 팀"
    else:
        scope = "열람할 수 있는"
    return build_result(
        intro=f"{scope} HEAD 문서는 {len(lines)}건입니다.",
        lines=lines, total=len(lines),
        empty_text=f"{scope} HEAD 문서 중 조건에 맞는 문서가 없습니다.",
    )
