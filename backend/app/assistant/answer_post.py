"""챗봇 답 만들기와 후처리: 근거 자료 구성, 출처 번호, 팀·안내·판정 문장 붙이기, 답 검증 보조."""

from __future__ import annotations

import json
import re

from app.assistant.passages import (
    line_place,
    main_words,
    topic_words,
)
from app.assistant.retrieval_extra import (
    COLUMN_HITS,
    FLOW_GUIDE,
    GUIDE,
    HYPOTHETICAL_MAX_DOCS,
    IMPACT_PASSAGES,
    SAME_LINE_HITS,
    TRACE_ROWS,
    section_label,
    unique_hits,
)
from app.assistant.state import ChatState, Source
from app.assistant.tools.base import (
    ID_PATTERN,
    team_label,
    topic_label,
)

CITATION = re.compile(r"\[(\d+)\]")


ANSWER_PASSAGES = 3  # 5단계(LLM 답변) 전까지 보여 주는 문단 수
PASSAGE_CHARS = 300


def _passage(hit: dict) -> str:
    text = hit["text"].strip()
    heading = (hit.get("heading") or "").strip()
    if heading and text.startswith(heading):  # 청크 본문 첫 줄이 제목 경로와 같다
        text = text[len(heading) :].strip()
    text = " ".join(text.split())
    return text if len(text) <= PASSAGE_CHARS else text[:PASSAGE_CHARS].rstrip() + "…"


def hit_source(hit: dict) -> Source:
    return {
        "doc": hit["document_name"],
        "version": f"HEAD v{hit['version_number']}",
        "section": section_label(hit.get("heading")),
        "version_id": hit["version_id"],
    }


def passages_answer(hits: list[dict]) -> tuple[str, list[Source]]:
    """관련 문단을 원문 그대로 보여 준다 (LLM이 없거나 답을 검증하지 못했을 때)."""
    lines = ["관련 문단입니다."]
    sources: list[Source] = []
    for number, hit in enumerate(unique_hits(hits, ANSWER_PASSAGES), 1):
        source = hit_source(hit)
        section = source["section"]
        lines.append(
            f"{number}. {f'[{section}] ' if section else ''}{_passage(hit)} [{number}]"
        )
        sources.append(source)
    return "\n".join(lines), sources
MATERIAL_PASSAGES = 5  # LLM에 넣는 검색 문단 수 (grade_docs를 통과한 것)


def without_internal_ids(value):
    """LLM 근거에서 DB 번호(이름이 _id로 끝나는 필드)를 뺀다. 답에 "알림 ID 55"가 나오지 않게,
    나와도 근거에 없는 값이라 검증에서 걸리게. 산출물 ID(SFR-014)는 값이라 남는다."""
    if isinstance(value, dict):
        return {
            key: without_internal_ids(item)
            for key, item in value.items()
            if not key.endswith("_id")
        }
    if isinstance(value, list):
        return [without_internal_ids(item) for item in value]
    return value


def _note_line(hit: dict) -> str:
    guide = f"{GUIDE}{hit['guide']}\n" if hit.get("guide") else ""
    return f"연결: {hit['note']}\n{guide}" if hit.get("note") else ""


def _passage_materials(
    state: ChatState, start: int, limit: int = MATERIAL_PASSAGES
) -> tuple[list[dict], list[Source]]:
    hits = unique_hits(state.get("hits", []), limit)
    sources = [hit_source(hit) for hit in hits]
    materials = [
        {
            "n": n,
            **without_internal_ids(source),
            "content": (
                f"소유 팀: {hit['owner_team']}\n" if hit.get("owner_team") else ""
            )
            + (
                "문서 상태: 이 문서의 새 버전이 승인 대기 중 (아직 반영 전)\n"
                if hit.get("pending")
                else ""
            )
            + _note_line(hit)
            + hit["text"],
        }
        for n, (hit, source) in enumerate(zip(hits, sources, strict=True), start)
    ]
    return materials, sources


def build_materials(state: ChatState) -> tuple[list[dict], list[Source], str]:
    """LLM 근거(번호 n = 출처 순서), 출처, 공통 근거(검증 때 모든 출처와 함께 대조하는 글).
    도구 질문에 내용 질문이 섞였으면(doc_query) 도구 결과 뒤에 검색 문단을 이어 붙인다."""
    if state.get("intent") == "doc_qa":
        materials, sources = _passage_materials(
            state, 1, MATERIAL_PASSAGES + SAME_LINE_HITS + COLUMN_HITS
        )
        return materials, sources, ""
    if state.get("hypothetical"):
        return _hypothetical_materials(state)
    result = state.get("tool_result") or {}
    sources = list(result.get("sources", []))
    materials = [
        {
            "n": n,
            **without_internal_ids(source),
            "content": json.dumps(
                without_internal_ids(item), ensure_ascii=False, default=str
            ),
        }
        for n, (source, item) in enumerate(
            zip(sources, result.get("items", []), strict=False), 1
        )
    ]
    sources = sources[: len(materials)]
    if state.get("doc_query") or state.get("topic_passages"):
        limit = (
            IMPACT_PASSAGES + TRACE_ROWS
            if state.get("intent") == "impact"
            else MATERIAL_PASSAGES
        )
        passages, passage_sources = _passage_materials(state, len(materials) + 1, limit)
        materials += passages
        sources += passage_sources
    return materials, sources, result.get("text", "")  # 도구 문장: 건수·기간 등


TEAMS_SOURCE: Source = {
    "doc": "프로젝트 팀 구성",
    "version": "",
    "section": "팀별 담당 업무",
}


def _hypothetical_materials(state: ChatState) -> tuple[list[dict], list[Source], str]:
    """가정형: 문서 문단(첫 줄에 소유 팀) + 마지막에 프로젝트 팀 담당 업무."""
    hits = unique_hits(state.get("hits", []), HYPOTHETICAL_MAX_DOCS)
    sources = [hit_source(hit) for hit in hits]
    materials = [
        {
            "n": n,
            **without_internal_ids(source),
            "content": f"소유 팀: {hit.get('owner_team') or '없음'}\n"
            + (
                f"연결: 질문한 항목의 지금 값({hit['linked']})이 적힌 곳\n"
                if hit.get("linked")
                else ""
            )
            + _note_line(hit)
            + hit["text"],
        }
        for n, (hit, source) in enumerate(zip(hits, sources, strict=True), 1)
    ]
    teams = state.get("project_teams", [])
    team_text = "\n".join(
        f"{team['name']}: {team['description']} (키워드: {', '.join(team['keywords'])})"
        for team in teams
    )
    materials.append({"n": len(materials) + 1, **TEAMS_SOURCE, "content": team_text})
    # 코드가 붙이는 안내 문장(볼 수 없는 문서 수)도 검증 근거에 넣는다
    note = HIDDEN_NOTE.format(count=state.get("hidden_documents", 0))
    return materials, [*sources, TEAMS_SOURCE], f"{team_text}\n{note}"


def hypothetical_empty_answer(state: ChatState) -> str:
    terms = topic_label((state.get("tool_args") or {}).get("topic_terms"))
    target = f"'{terms}'" if terms else "질문한 항목"
    return (
        f"실제 변경 전이라 판정 기록은 없고, 지금 볼 수 있는 문서에서 {target}을 쓰는 곳도 찾지 못해 "
        "영향 팀을 추정할 수 없어요. 항목 ID(SFR-012, TB_ORDER 등)로 다시 물어보거나, "
        "실제로 변경을 올리면 AI가 영향 팀을 판정해 알림을 보내요."
    )


HIDDEN_NOTE = "볼 수 없는 팀 내부 문서 {count}개는 추정에서 빠졌어요."


def with_hidden_note(state: ChatState, answer: str) -> str:
    """가정형 답 끝에 볼 수 없는 문서 수를 알린다 (이름은 알리지 않는다)."""
    count = state.get("hidden_documents", 0)
    return (
        f"{answer}\n{HIDDEN_NOTE.format(count=count)}"
        if state.get("hypothetical") and count
        else answer
    )


def renumber(
    answer: str, sources: list[Source], materials: list[dict]
) -> tuple[str, list[Source], list[str]]:
    """인용된 출처만 남기고 [1]부터 다시 매긴다. 범위 밖 번호가 있으면 그대로 둔다 (검증에서 걸린다)."""
    numbers = [int(n) for n in CITATION.findall(answer)]
    if not numbers or not all(1 <= n <= len(sources) for n in numbers):
        return answer, sources, [_material_text(m) for m in materials]
    order = list(dict.fromkeys(numbers))
    new_number = {old: new for new, old in enumerate(order, 1)}
    answer = CITATION.sub(lambda m: f"[{new_number[int(m.group(1))]}]", answer)
    return (
        answer,
        [sources[n - 1] for n in order],
        [_material_text(materials[n - 1]) for n in order],
    )


def _material_text(material: dict) -> str:
    return " ".join(
        str(material.get(key, "")) for key in ("doc", "version", "section", "content")
    )


_TEAM_LINE = re.compile(r"^(\s*(?:[-•]\s*)?)(.+?)\s+—\s+(.+)$")


# 한 줄에 이어 쓴 팀별 답 ("… [1]. QA — …")은 팀마다 줄을 나눈다
_JOINED_TEAMS = re.compile(r"(?<=\])\.?[ \t]+(?=[가-힣A-Za-z][가-힣A-Za-z&·()]*(?: [가-힣A-Za-z&·()]+)? — )")


def with_owner_teams(answer: str, hits: list[dict], teams: list[str]) -> str:
    """ "팀 — 문서·항목 [n]" 줄의 팀을 인용한 문서의 소유 팀으로 맞춘다. LLM이 요구사항정의서(기획 소유)를
    그 안에 적힌 담당 개발팀 문서처럼 묶기도 한다. 소유 팀이 다른 문서를 한 줄에 묶었으면 줄을 나눈다."""
    lines = []
    for line in _JOINED_TEAMS.sub("\n", answer).splitlines():
        match = _TEAM_LINE.match(line)
        if not match or match[2] not in teams:
            lines.append(line)
            continue
        mark, named, rest = match.groups()
        grouped: list[tuple[str, list[str]]] = []
        for part in re.split(r"(?<=\])\s*;\s*", rest):
            owners = {
                hits[int(n) - 1].get("owner_team")
                for n in CITATION.findall(part)
                if 1 <= int(n) <= len(hits)
            }
            owner = owners.pop() if len(owners) == 1 else None
            if (
                owner is None or owner == named or "담당" in part
            ):  # "담당 개발팀으로 적힌 …"은 맞는 말이다
                owner = named
            else:
                part = f"{part} (담당: {named})"
            if grouped and grouped[-1][0] == owner:
                grouped[-1][1].append(part)
            else:
                grouped.append((owner, [part]))
        lines += [f"{mark}{owner} — {'; '.join(parts)}" for owner, parts in grouped]
    return "\n".join(lines)


HYPOTHETICAL_INTRO = "실제 변경 전이라 판정 기록은 없어요. 지금 문서에서 이 항목을 쓰는 곳과 그 문서의 소유 팀 기준으로 추정한 영향 후보예요."
HYPOTHETICAL_OUTRO = "실제로 변경을 올리면 AI가 영향 팀을 판정해 알림을 보내요."


def screen_condition(state: ChatState) -> str:
    """인터페이스 변경이 화면만 맡은 팀에 영향을 주는 조건 (없으면 빈 문자열)."""
    return next(
        (hit["condition"] for hit in state.get("hits", []) if hit.get("condition")), ""
    )


def with_guides(answer: str, materials: list[dict], *, with_owner: bool = False) -> str:
    """연결된 산출물 안내(추적표·업무 흐름·비슷한 인터페이스)를 답 끝에 붙인다. LLM은 이 목록을 줄이거나 빠뜨릴 때가 많다.
    안내의 산출물 ID가 답에 이미 다 있으면 붙이지 않는다. 업무 흐름은 ID만으로는 이어지는 관계가 드러나지 않아 늘 붙인다."""
    for material in materials:
        lines = material["content"].splitlines()
        guide = next(
            (line.removeprefix(GUIDE) for line in lines[:4] if line.startswith(GUIDE)),
            None,
        )
        if not guide or (
            FLOW_GUIDE not in guide
            and all(item in answer for item in ID_PATTERN.findall(guide))
        ):
            continue
        # 가정형은 "팀 — 문서" 줄로 답한다: 요구사항을 가진 팀도 확인 대상이다
        owner = (
            f"{lines[0].removeprefix('소유 팀:').strip()} — "
            if with_owner and lines[0].startswith("소유 팀:")
            else ""
        )
        answer += f"\n{owner}{guide} [{material['n']}]"
    return answer


_NOTE_KEY = re.compile(r"\d{2}_[^\s,()]+|[A-Z]{1,4}-\d{1,3}|TB_[A-Z0-9_]+")


def with_notes(answer: str, notes: list[str]) -> str:
    """도구가 준 확인 줄(후속 변경·옛 값이 남은 곳) 중 답에 빠진 것을 붙인다. 줄의 문서 이름·ID가 모두 답에 있으면 붙이지 않는다."""
    for note in notes:
        keys = _NOTE_KEY.findall(note)
        if not keys or not all(key in answer for key in keys):
            answer += f"\n{note}"
    return answer


def without_yes(answer: str, teams: list[str]) -> str:
    """어느 팀인지 묻는데 "네, …"로 시작하면 팀별 줄부터 남긴다 (되묻는 답이 아니다). 팀별 줄이 없으면 그대로 둔다."""
    starts = [at for team in teams if (at := answer.find(f"{team} — ")) >= 0]
    return answer[min(starts):] if re.match(r"네[,.\s]", answer) and starts else answer


def with_missing_teams(answer: str, state: ChatState) -> str:
    """어느 팀인지 묻는 가정형: 항목이 글자 그대로 적힌 문서를 가진 팀이 답에 없으면 한 줄씩 붙인다."""
    hits = unique_hits(state.get("hits", []), HYPOTHETICAL_MAX_DOCS)
    direct = [
        hit
        for hit in hits
        if hit.get("literal") and not hit.get("note") and not hit.get("linked")
    ]
    words = main_words(
        direct, topic_words((state.get("tool_args") or {}).get("topic_terms"))
    )
    for number, hit in enumerate(hits, 1):
        team = hit.get("owner_team")
        if (
            hit not in direct
            or not words
            or not team
            or team in answer
            or not (place := line_place(hit, words[0]))
        ):
            continue
        answer += f"\n{team} — {hit['document_name']} {place}: '{words[0]}'이(가) 적혀 있어요 [{number}]"
    return answer


def with_hypothetical_frame(
    body: str, unmatched_team: str | None = None, condition: str = ""
) -> str:
    """가정형 답: 추정이라는 안내(앞)와 실제 판정 안내(뒤)는 코드가 붙인다. LLM은 문서에 적힌 사실만 쓴다."""
    missing = (
        f"\n볼 수 있는 {team_label(unmatched_team)} 문서에서는 이 항목이 적힌 곳을 찾지 못했어요."
        if unmatched_team
        else ""
    )
    condition = f"\n{condition}" if condition else ""
    return f"{HYPOTHETICAL_INTRO}{missing}{condition}\n{body}\n{HYPOTHETICAL_OUTRO}"


def _lead_pattern(lead: str) -> re.Pattern[str]:
    """판정 문장을 찾는 규칙. LLM이 띄어쓰기나 따옴표 모양('결제' → ‘결제’)을 바꿔 써도 같은 문장으로 본다."""

    def exact(text: str) -> str:
        pattern = r"\s*".join(
            "['‘’]" if char in "'‘’" else re.escape(char)
            for char in text
            if not char.isspace()
        )
        # 답은 해요체라 "대상입니다"를 "대상이에요"로 바꿔 쓰기도 한다
        for formal, polite in (("입니다", "(?:이에요|예요)"), ("습니다", "어요")):
            formal = r"\s*".join(formal)
            pattern = pattern.replace(formal, f"(?:{formal}|{polite})")
        return pattern

    # 괄호(팀 이름·문서 목록)는 LLM이 빼고 쓰기도 한다: "우리 팀은 관련 승인 변경 …"
    # 팀 이름 안에 괄호가 또 있을 수 있다: "(공통기술·연계&데이터(DA))"
    parts = re.split(r"(\((?:[^()]|\([^()]*\))*\))", lead)
    return re.compile(
        r"\s*".join(
            f"(?:{exact(part)})?" if part.startswith("(") else exact(part)
            for part in parts
            if part.strip()
        )
    )


def without_lead(lead: str | None, answer: str) -> str:
    """LLM이 판정 문장을 그대로 다시 썼으면 그 부분을 뺀 본문."""
    if not lead:
        return answer
    body = _lead_pattern(lead).sub("", answer, count=1).strip()
    for sentence in re.split(
        r"(?<=니다\.)\s+|(?<=\)\.)\s+", lead  # "…대상입니다 (문서 v3)."도 한 문장이다
    ):  # 판정 문장이 여러 문장이면 일부만 다시 쓰기도 한다
        body = _lead_pattern(sentence).sub("", body, count=1).strip()
    return _without_same_verdict(lead, body)


_VERDICT = re.compile(
    r"(?:^|(?<=[.\]\n])|(?<=[.\]]\s))\s*(?P<team>[^.\[\]\n]{1,40}?팀(?:\((?:[^()]|\([^()]*\))*\))?)[은는]\s*"
    r"(?:[^.\[\]\n,]{0,20}?변경(?:의|에서|에)\s*)?영향\s*(?:알림\s*)?대상"
    r"(?P<denied>이\s*아니(?:었습니다|었어요|에요|예요|며|었고))?(?(denied)|(?:입니다|이에요|예요))"
    r"(?:,?\s*(?:이\s*변경으로\s*)?(?:[^.\[\]\n,]{0,20}\s)?요청된\s*작업[은도]\s*없(?:습니다|었습니다|어요|었어요))?"
    r"\s*\.?(?P<cites>(?:\s*\[\d+\])*)\s*\.?"
)


def _without_same_verdict(lead: str, body: str) -> str:
    """판정 문장을 줄여서 다시 쓴 문장("우리 팀은 영향 대상이 아니었어요. [1]")도 뺀다.
    변경마다 판정이 다르거나 다른 팀 이야기면 두고, 그 문장에만 있는 출처가 사라지게 되면 빼지 않는다."""
    first = re.split(r"(?<=니다\.)\s", lead)[0]
    denied = "대상이 아니" in first
    if not denied and not first.endswith("승인 변경의 영향 대상입니다."):
        return body

    def team_name(text: str) -> str:
        return re.sub(r"\(.*|\s", "", text)

    subject = re.match(r"(.*?팀(?:\((?:[^()]|\([^()]*\))*\))?)[은는]\s", first)
    for match in _VERDICT.finditer(body):
        rest = (
            f"{body[: match.start()].rstrip()} {body[match.end() :].lstrip()}".strip()
        )
        if (
            subject
            and team_name(match["team"]) == team_name(subject[1])
            and bool(match["denied"]) == denied
            and set(CITATION.findall(match["cites"])) <= set(CITATION.findall(rest))
        ):
            return re.sub(r"^(?:다만|하지만),?\s*", "", rest)
    return body


def with_lead(lead: str | None, answer: str) -> str:
    """판정 문장(코드)을 답 첫 문장으로 고정한다. LLM이 같은 문장을 이미 썼으면 다시 붙이지 않는다."""
    if not lead:
        return answer
    return f"{lead} {without_lead(lead, answer)}".strip()


# ── 답변 검증 (코드) ──
# 산출물 ID(SFR-014, TB_ORDER, CHG-B22), 버전(v2), 숫자(2,000·15·±1의 1)
_ID = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9]*(?:[-_][A-Z0-9]+)+")
_VERSION = re.compile(r"(?<![A-Za-z0-9])v\d+(?![0-9])")
_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")


def _normalize(text: str) -> str:
    """천 단위 쉼표만 지운다 (2,000 → 2000). 공백은 두어야 '12/16 15:35'의 16과 15가 붙지 않는다."""
    return re.sub(r"(?<=\d),(?=\d{3})", "", text)


def unsupported_values(answer: str, evidence: str) -> list[str]:
    """답에 있는 ID·버전·숫자 중 근거(인용한 출처 + 질문 + 공통 근거)에 없는 것. 천 단위 쉼표는 무시한다.
    단위를 바꾼 값(70,000원 → 7만 원)은 다른 값으로 본다."""
    body = CITATION.sub(" ", answer)
    normalized = _normalize(evidence)
    missing: list[str] = []
    # 더 긴 값의 앞부분은 같은 값이 아니다 (SFR-01 ≠ SFR-012, TB_ORDER ≠ TB_ORDER_ITEM, v1 ≠ v12)
    for pattern, tail in ((_ID, r"(?![A-Za-z0-9]|[-_][A-Z0-9])"), (_VERSION, r"(?![0-9])")):
        for token in pattern.findall(body):
            found = re.search(rf"(?<![A-Za-z0-9]){re.escape(token)}{tail}", evidence)
            if not found and token not in missing:
                missing.append(token)
    for token in _NUMBER.findall(_VERSION.sub(" ", _ID.sub(" ", body))):
        value = _normalize(token)
        # 숫자 경계로 찾는다: '7만'의 7이 '70000' 안에 있다고 통과시키지 않는다
        found = re.search(rf"(?<![\d.]){re.escape(value)}(?!\d|\.\d)", normalized)
        if value and not found and token not in missing:
            missing.append(token)
    return missing


def citations_valid(answer: str, source_count: int) -> bool:
    """답변의 출처 번호 [n]이 하나 이상 있고, 모두 1~source_count 안에 있으면 True."""
    numbers = [int(n) for n in CITATION.findall(answer)]
    return bool(numbers) and all(1 <= n <= source_count for n in numbers)


def hypothetical_rule_answer(state: ChatState) -> tuple[str, list[Source]]:
    """가정형인데 LLM 답을 쓰지 못했을 때: 항목을 쓰는 문서와 소유 팀 목록 (팀 판단은 하지 않는다)."""
    hits = unique_hits(state.get("hits", []), HYPOTHETICAL_MAX_DOCS)
    if not hits:
        return hypothetical_empty_answer(state), []
    lines = [
        "실제 변경 전이라 판정 기록은 없어요. 지금 문서에서 질문한 항목과 관련된 곳과 그 문서의 소유 팀이에요."
    ]
    if condition := screen_condition(state):
        lines.append(condition)
    sources: list[Source] = []
    for number, hit in enumerate(hits, 1):
        source = hit_source(hit)
        section = f" {source['section']}" if source["section"] else ""
        detail = f": {hit['guide']}" if hit.get("guide") else ""
        lines.append(
            f"{number}. {hit.get('owner_team') or '소유 팀 없음'} — {source['doc']}{section}{detail} [{number}]"
        )
        sources.append(source)
    return with_hidden_note(state, "\n".join(lines)), sources
