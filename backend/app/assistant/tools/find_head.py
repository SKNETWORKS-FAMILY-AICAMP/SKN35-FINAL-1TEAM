"""HEAD(승인된 최신본) 문서 찾기."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tools import queries
from app.assistant.tools.base import (
    TOPIC_SCAN,
    ToolArgs,
    ToolResult,
    build_result,
    format_kst,
)
from app.documents import repository as doc_repo
from app.organizations.models import User

EMPTY_PROJECT = "이 프로젝트에는 아직 볼 수 있는 승인된 최신본(HEAD) 문서가 없어요. 문서가 승인되면 여기서 찾을 수 있어요."
SIMILAR_NAMES = 5  # 문서를 찾지 못했을 때 보여 주는 비슷한 문서 이름 수
# "최신본 링크 보내줘", "열어줘", "원본 다운로드": 문서 화면 주소를 함께 준다 (원본은 그 화면에서 내려받는다)
_ASKS_OPEN = re.compile(r"링크|주소|열어|열기|다운|내려받|받을\s*수|파일|원본|URL", re.IGNORECASE)
HISTORY_VERSIONS = 5  # 바뀐 부분을 물을 때 보여 주는 이전 승인 버전 수
# "최신본 주고 주문서 화면에서 바뀐 부분 알려줘": 최신 버전만이 아니라 문서의 승인 이력에서 찾는다
_ASKS_CHANGES = re.compile(r"바뀐|바뀌|바꼈|변경|달라|수정된|수정\s*(?:내용|사항|내역)")
_SECTION = re.compile(r"^\s*([A-Z]{1,4}-\d{1,3})\s+([^>]+?)\s*$")
# "SCR-006·007" → SCR-006, SCR-007
_ID_GROUP = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,4}-)(\d{1,3})((?:\s*[·,/]\s*(?:[A-Z]{1,4}-)?\d{1,3})*)")


def summary_ids(line: str) -> set[str]:
    ids = set()
    for prefix, first, rest in _ID_GROUP.findall(line):
        ids.add(prefix + first)
        ids |= {prefix + number for number in re.findall(r"(?<![A-Za-z-])(\d{1,3})", rest)}
        ids |= set(re.findall(r"[A-Z]{1,4}-\d{1,3}", rest))
    return ids


def asked_sections(question: str, terms: list[str] | None, headings: list[str]) -> dict[str, str]:
    """질문이 가리키는 문서 안 항목 {ID: 이름}. ID로 말하거나("SCR-007") 이름으로 말한다("주문서 화면")."""
    sections = {}
    for heading in headings:
        if found := _SECTION.match(heading.split(">")[0]):
            sections[found.group(1)] = found.group(2)
    text = " ".join([question, *(terms or [])])
    named = {key: name for key, name in sections.items() if key in text}
    if named:
        return named
    compact = _compact(re.sub(r"\[[^\]]*\]", "", text)).lower()
    named = {key: name for key, name in sections.items()
             if len(core := _compact(re.sub(r"\[[^\]]*\]", "", name)).lower()) >= 2 and core in compact}
    # "주문 내역·상세"를 물었는데 "주문"만 맞는 항목은 뺀다
    return {key: name for key, name in named.items()
            if not any(other != key and _compact(name) in _compact(longer) and name != longer
                       for other, longer in named.items())}


async def section_history(db, user, project_id, team_id, version, question: str, terms) -> tuple[str, dict] | None:
    """질문이 문서 안 항목을 가리키면 승인 이력에서 그 항목이 적힌 변경 요약. 항목을 가리키지 않으면 None (이 버전 요약만 보인다)."""
    sections = asked_sections(question, terms, await queries.version_headings(db, version.version_id))
    if not sections:
        return None
    rows, _ = await queries.list_approved_changes(
        db, user, project_id, team_id, since=None, until=None, document_name=version.name, limit=TOPIC_SCAN)
    changes = [
        f"v{past.version_number} ({format_kst(approval.decided_at)} 승인): {' / '.join(lines)}"
        for approval, past, *_ in rows if past.document_id == version.document_id
        and (lines := [line for line in past.summary or [] if summary_ids(line) & set(sections)])]
    label = ", ".join(f"{name}({key})" for key, name in sections.items())
    text = (f"{label} 변경 이력: " + " | ".join(changes[:HISTORY_VERSIONS]) if changes
            else f"승인된 변경 요약 중 {label}을(를) 바꾼 기록은 없습니다")
    return text, {"asked_sections": label, "change_history": changes[:HISTORY_VERSIONS]}


# 문서 이름 끝의 종류 말. 빼고 남은 핵심어로 맞춘다 ("데이터 이행 정책서" → 데이터이행계획서)
_KIND_SUFFIX = re.compile(r"(정의서|계획서|정책서|설계서|결과서|기준서|명세서|목록|일정표|가이드|문서)+$")
_NAME_PREFIX = re.compile(r"^\s*(\[[^\]]*\]\s*)?(?:[A-Za-z]{1,5}_)?\d+[_.\-\s]+")  # "em_02_…"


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
    """띄어쓰기·밑줄·가운뎃점을 뺀 글 ("주문·결제 인터페이스정의서" ↔ 06_인터페이스정의서_주문결제)."""
    return re.sub(r"[\s_·]+", "", text or "")


def mentions(question: str, name: str) -> bool:
    """질문이 문서 이름의 핵심어(3자 이상)를 담고 있는가. 조각 순서가 바뀌어도 모든 조각이 있으면 맞다
    ("협력사포털 인터페이스정의서" → 06_인터페이스정의서_협력사포털)."""
    compact = _compact(question).lower()
    stem = name_stem(name)
    whole = _compact(_core(name)).lower()  # '화면설계서'는 종류 말을 떼면 '화면' 두 글자라 전체 이름으로도 본다
    if (len(stem) >= 3 and stem.lower() in compact) or (len(whole) >= 4 and whole in compact):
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


_KIND = re.compile(r"정의서|계획서|정책서|설계서|결과서|기준서|명세서|목록|일정표|가이드")


def mentions_kind(question: str) -> bool:
    return bool(_KIND.search(_compact(question)))


def names_with_kind(question: str, name: str) -> bool:
    """질문이 '핵심어 + 종류 말'로 이 문서를 부르는가 ("이행 정책서" → 11_데이터이행_보관정책서).
    내용 질문은 문서 이름과 같은 말을 주제로도 쓰므로("이행 대상 몇 명이야?") 종류 말이 바로 뒤에 있어야 문서로 본다."""
    compact = _compact(question).lower()
    stems = [part.lower() for part in name_parts(name) if len(part) >= 2]
    return any(before.endswith(stem[-size:])
               for match in _KIND.finditer(compact) for before in [compact[:match.start()]]
               for stem in stems for size in range(2, len(stem) + 1))


def restricted_notice(team: str | None) -> str:
    owner = f" 필요하면 소유 팀({team})에 요청하세요." if team else ""
    return f"요청한 문서는 다른 팀의 팀 내부 문서라 볼 수 없어요.{owner}"


def match_names(question: str, names: list[str]) -> list[str]:
    """질문이 이름으로 가리키는 문서들."""
    return [name for name in names if mentions(question, name)]


def _aliases(name: str) -> set[str]:
    """이름 조각 하나로 문서를 부르는 말. 종류 말이 붙어 있어야 한다 ('요구사항'·'테스트케이스'만으로는 문서를 가리키지 않는다).
    '04_UI가이드_퍼블리싱목록' → ui가이드·퍼블리싱목록 / '08_아키텍처_보안_권한설계서' → 아키텍처설계서·보안설계서·권한설계서"""
    core = _compact(_core(name)).lower()
    kind = _KIND_SUFFIX.search(core)
    aliases = set()
    for part in _core(name).split("_"):
        part = _compact(part).lower()
        stem = _strip_kind(part)
        if len(stem) < 2 or _KIND_SUFFIX.fullmatch(part):  # 'WBS_일정표'의 일정표: 다른 일정표와 구분되지 않는다
            continue
        if stem != part:
            aliases.add(part)
        elif kind:
            aliases.add(stem + kind.group())
    return aliases


def named_document(question: str, names: list[str]) -> str | None:
    """질문이 이름으로 가리키는 문서 하나 (띄어쓰기·밑줄 무시). 이름 전체 → 모든 조각 → 이름 조각+종류 말 순서로 찾는다.
    두 문서에 맞으면 고르지 않는다. 단 앞 조각을 함께 쓰는 문서들("인터페이스정의서")은 그 조각으로 함께 찾는다."""
    compact = _compact(question).lower()
    whole = [name for name in names if len(_compact(name)) >= 2 and _compact(name).lower() in compact]
    if whole:
        return max(whole, key=len)
    every_part = [name for name in names if "_" in name and all(
        len(part) >= 2 and part.lower() in compact for part in name_parts(name))]
    if len(every_part) == 1:
        return every_part[0]
    found = {name: hits for name in names if (hits := [alias for alias in _aliases(name) if alias in compact])}
    if len(found) == 1:
        return next(iter(found))
    shared = {name.split("_")[0] for name in found}
    if found and len(shared) == 1 and _compact(prefix := shared.pop()).lower() in compact:
        return prefix
    return None


# 분류 LLM이 목록 요청(list_all)을 판단한다. 이 말은 LLM을 쓰지 못할 때(키 없음·호출 실패)의 보조 규칙이다
LIST_WORDS = ("목록", "전체", "모든", "모두", "다 보여", "리스트", "뭐 있", "뭐가 있", "어떤 문서",
              "문서들", "최신본들", "올라와", "올라온", "등록된")


def asks_for_list(question: str) -> bool:
    """특정 문서가 아니라 최신본 목록을 달라는 질문."""
    question = re.sub(r"(?:문서|최신본)들\s*중", " ", question)  # "결제 문서들 중 …"은 그중 하나를 찾는 말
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
    if not rows:
        # 볼 수 있는 HEAD가 하나도 없으면 문서 이름을 다시 묻지 않는다 (물어도 찾을 문서가 없다).
        # 다른 팀의 팀 내부 문서를 가리키면 그 사실은 알린다
        hidden = [team for name, team in await queries.hidden_heads(db, project_id, team_id)
                  if question and mentions_loosely(question, name)]
        return ToolResult(text=restricted_notice(hidden[0]) if hidden else EMPTY_PROJECT, empty=True)
    specific = bool(args.document_name or args.topic_terms or args.document_candidates is not None)

    # 분류는 문서를 하나만 고른다. 질문이 둘 이상을 이름으로 부르면 이름을 따른다
    named_many = len(match_names(question, visible)) > 1 if question else False
    if args.document_name and not named_many:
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
            return ToolResult(text=restricted_notice(hidden[0]), empty=True)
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
    # "바뀐 부분"을 물으면 후보가 몇 건 안 될 때는 문서마다 바뀐 내용을 붙인다
    detail = single or (len(rows) <= 3 and bool(_ASKS_CHANGES.search(question)))
    lines = []
    for document, version, team_name, owner, pending, *_ in rows:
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
        history = {}
        if detail and _ASKS_CHANGES.search(question) and (found := await section_history(
                db, user, project_id, team_id, version, question, args.topic_terms)):
            text, history = found
            sentence += " · " + text
        elif detail and summary:  # 문서 하나면 이 버전에서 바뀐 내용(승인 때 3줄 요약)도 붙인다
            sentence += " · 이 버전 변경 요약: " + " / ".join(summary)
        if single and not history and (args.topic_terms or _ASKS_OPEN.search(question)) and (sections := asked_sections(
                question, args.topic_terms, await queries.version_headings(db, version.version_id))):
            # "주문서 화면 설계 최신 거 열어줘": 문서 안에서 물은 화면이 어디인지
            sentence += " · 물은 항목: " + ", ".join(f"{name}({key})" for key, name in sections.items())
        if _ASKS_OPEN.search(question):
            sentence += f" · 문서 화면: /documents/{document.document_id} (이 화면의 '원본 다운로드'로 파일을 받을 수 있어요)"
        lines.append((
            sentence,
            {"doc": version.name, "version": f"HEAD v{version.version_number}", "section": "문서 정보",
             "document_id": document.document_id},
            {"document_id": document.document_id, "version_id": version.version_id,
             "document": version.name, "version_number": version.version_number,
             "team": team_name, "owner": owner, "pending": "새 버전이 승인 대기 중 (아직 반영 전)" if pending else "없음",
             # 참·거짓 값을 넘기면 답에 "승인 여부가 false"처럼 그대로 나온다: 문장으로 넘긴다
             "reflected": reflected,
             **({"summary": summary} if detail and summary and not history else {}), **history},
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
