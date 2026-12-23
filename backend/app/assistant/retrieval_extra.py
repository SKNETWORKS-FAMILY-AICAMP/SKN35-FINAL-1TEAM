"""챗봇 보조 검색: 기본 검색이 놓치는 팀 문단·변경 문단·연결 문단·같은 줄·컬럼 문단을 더한다."""

from __future__ import annotations

import logging
import re

from langgraph.runtime import Runtime
from sqlalchemy.exc import SQLAlchemyError

from app.assistant.passages import (
    COLUMN_NAME_LABEL,
    RANGE_VALUE,
    SAME_LINE_WORDS,
    best_literal,
    changed_words,
    current_values,
    flow_summary,
    has_unit_value,
    interface_summary,
    last_item,
    lines_with,
    linked_passages,
    literal_score,
    main_words,
    named_columns,
    places_of,
    prefilter,
    question_words,
    requirement_ids,
    requirements_with_value,
    same_line_passages,
    same_topic_interfaces,
    screens_of,
    search_keys,
    topic_words,
    trace_rows,
    trace_sentence,
    traced_requirements,
    value_units,
    with_column_names,
)
from app.assistant.routing import (
    OUR_TEAM,
    asked,
    document_core_name,
    search_question,
)
from app.assistant.search import (
    gather_candidates,
    rerank,
)
from app.assistant.state import ChatContext, ChatState
from app.assistant.tools import queries
from app.assistant.tools.base import (
    ID_PATTERN,
    mentioned_team,
    team_label,
    term_in_text,
)
from app.assistant.tools.find_head import named_document
from app.db.session import SessionLocal
from app.documents import repository as doc_repo

logger = logging.getLogger(__name__)


HYPOTHETICAL_DOCS = 6  # 가정형: 점수 순으로 먼저 고르는 문서 수 (문서당 문단 1개)
HYPOTHETICAL_QUERIES = 4  # 가정형: 검색 횟수 상한 (주제어 전체 1번 + 주제어별)
HYPOTHETICAL_TEAM_SEARCHES = 4  # 가정형: 후보에 문서가 하나도 없는 팀을 그 팀 문서 이름과 함께 다시 찾는 횟수 상한
HYPOTHETICAL_TEAM_PER_QUERY = 3  # 가정형: 팀 보완 검색어마다 후보 수
LINKED_VALUES = 2  # 가정형: 항목의 지금 값 중 따라가 찾는 값 수
LINKED_PASSAGES = 4  # 가정형: 항목의 지금 값이 적힌 문단 수 (이름이 달라도 찾는다)
LINKED_POOL = 12  # 그 문단을 고르기 전 후보 수
TRACE_ROWS = 2  # 영향: 요구사항 추적표에서 따라가는 요구사항 수
FLOW_PASSAGES = 1  # 승인된 변경의 영향: 바뀐 인터페이스가 들어 있는 업무 흐름 문단 수
SCREEN_PASSAGES = 2  # 가정형: 물은 인터페이스가 쓰이는 화면이 적힌 팀 문서 문단 수
SIBLING_PASSAGES = 2  # 가정형: 같은 산출물에서 지금 값이 적힌 항목 문단 수
CONNECTED_PASSAGES = (
    TRACE_ROWS + SCREEN_PASSAGES + SIBLING_PASSAGES
)  # 위에서 더하는 문단 수 상한
HYPOTHETICAL_MAX_DOCS = (
    HYPOTHETICAL_DOCS
    + HYPOTHETICAL_TEAM_SEARCHES
    + LINKED_PASSAGES
    + CONNECTED_PASSAGES
)


def hypothetical_queries(state: ChatState) -> list[str]:
    """가정형 검색어: 주제어를 모은 검색어 1개 + 주제어가 여럿이면 하나씩. RAG 검색은 5개까지만 돌려줘서
    한 번으로는 요구사항·화면·인터페이스·테이블·테스트 문서를 다 덮지 못한다."""
    terms = (state.get("tool_args") or {}).get("topic_terms") or []
    if not terms:
        return [asked(state)]
    queries_ = [" ".join(terms)] + (terms if len(terms) > 1 else [])
    return list(dict.fromkeys(queries_))[:HYPOTHETICAL_QUERIES]


def is_candidate(hit: dict) -> bool:
    """답변 근거로 쓸 문단인지: 재랭커 점수가 기준 이상이거나, 물은 항목이 글자 그대로 적혀 있다."""
    return bool(hit.get("literal")) or hit.get("rerank_score", 0) >= CANDIDATE_SCORE


def best_per_document(hit_lists: list[list[dict]], limit: int) -> list[dict]:
    """여러 검색 결과에서 문서마다 재랭커 점수가 가장 높은 문단 하나. 점수 순, limit개.
    항목이 글자 그대로 적힌 문단(literal)은 점수가 낮아도 남기고, 같은 문서에서는 먼저 고른다."""

    def rank(hit: dict) -> tuple:
        return hit.get("literal", 0), hit.get("rerank_score", 0)

    best: dict[str, dict] = {}
    for hits in hit_lists:
        for hit in hits:
            if not is_candidate(hit):
                continue
            kept = best.get(hit["document_name"])
            if kept is None or rank(hit) > rank(kept):
                best[hit["document_name"]] = hit
    return sorted(
        best.values(), key=lambda hit: hit.get("rerank_score", 0), reverse=True
    )[:limit]


LITERAL_PER_TEAM = 3  # 가정형: 팀마다 재랭킹에 더하는 글자 일치 문단 수
TEAM_PASSAGE_POOL = 6  # 그 문단을 고를 때 재랭킹하는 후보 수


async def team_passages(state: ChatState, db, user, project_id: int) -> list[dict]:
    """영향 대상인 팀의 문서에서 바뀐 항목·값이 적힌 문단 후보 (고치거나 확인할 위치)."""
    items = [
        item
        for item in (state.get("tool_result") or {}).get("items", [])
        if item.get("my_team")
    ]
    # 대상이 아닌 팀도 바뀐 항목이 적힌 자기 문서를 보여 준다 (왜 영향이 없는지 문서로 확인할 수 있게)
    targeted = [item for item in items if item.get("my_team_targeted")]
    items = targeted or items
    if state.get("intent") != "impact" or not items:
        return []
    terms = (state.get("tool_args") or {}).get("topic_terms")
    summaries = []
    for item in items:
        summary = item.get("summary") or []
        summaries += [summary] if isinstance(summary, str) else summary
    ids, values = changed_words(summaries, terms)
    words = list(dict.fromkeys([*topic_words(terms), *ids]))
    if not targeted:  # 값만 같은 문단은 관련이 약하다
        values = []
    team = items[0]["my_team"]
    in_charge = await queries.team_items(
        db, user, project_id, state.get("team_id"), team
    )
    rows = await queries.head_passages_with(
        db,
        user,
        project_id,
        state.get("team_id"),
        prefilter(words, values),
        owner_team=team,
        owned=in_charge,
    )
    own = [row for row in rows if row["owner_team"] == team]
    keys = search_keys(terms, summaries) + values
    assigned = [
        {**row, "assigned": True}
        for row in rows
        if row["owner_team"] != team and places_of(row, keys, team, in_charge)
    ]
    return best_literal(own, words, values, TEAM_PASSAGE_POOL) + best_literal(
        assigned, words, values, TEAM_PASSAGE_POOL // 2
    )


async def _trace_hits(
    db, user, project_id: int, team_id: int | None, requirements: list[str]
) -> list[dict]:
    """요구사항 추적표에서 그 요구사항에 연결된 화면·인터페이스·테이블·테스트케이스.
    항목 이름이 적혀 있지 않은 인터페이스(검수 판정 기한 → IF-017)는 글자나 의미로 찾을 수 없다."""
    requirements = requirements[:TRACE_ROWS]
    rows = await queries.head_passages_with(
        db, user, project_id, team_id, [f"요구사항ID:{item}" for item in requirements]
    )
    return [
        {
            **row,
            "literal": 1,
            "note": "요구사항 추적표에서 이 요구사항에 연결된 산출물 (그 산출물에 항목의 값이 적혀 있다는 뜻은 아님)",
            "guide": trace_sentence(row["text"].splitlines()[0])[0],
        }
        for row in trace_rows(rows, requirements)[:TRACE_ROWS]
    ]


async def changed_hits(state: ChatState, db, user, project_id: int) -> list[dict]:
    """승인된 변경의 대상 팀이 함께 확인할 산출물: 바뀐 요구사항의 추적표, 바뀐 인터페이스가 들어 있는 업무 흐름."""
    items = (state.get("tool_result") or {}).get("items", [])
    items = [item for item in items if item.get("my_team")]
    if state.get("intent") != "impact" or not items:
        return []
    terms = (state.get("tool_args") or {}).get("topic_terms")
    team_id = state.get("team_id")
    summaries = []
    for item in items:
        summary = item.get("summary") or []
        summaries += summary.splitlines() if isinstance(summary, str) else summary
    ids, values = changed_words(summaries, terms)
    if not any(item.get("my_team_targeted") for item in items):
        # 대상이 아닌 팀: 이름이 비슷해 헷갈리는 인터페이스를 참고로 보여 준다 (ERP 재고 주기 IF-033 ↔ 재고 차감 전송 IF-034)
        owned = await queries.team_items(
            db, user, project_id, team_id, items[0]["my_team"]
        )
        rows = await queries.head_passages_with(
            db, user, project_id, team_id, prefilter(topic_words(terms), [])
        )
        documents = {item.get("document") for item in items}
        near = same_topic_interfaces(
            [row for row in rows if row["document_name"] in documents],
            terms,
            ids,
            owned,
        )
        return [
            {
                **row,
                "literal": 1,
                "note": f"이 팀이 맡은 {table} 테이블을 쓰는 같은 주제의 다른 인터페이스. 이번 변경 내용에는 없다",
                "guide": f"참고로 이 팀이 맡은 {table} 테이블을 쓰는 다른 인터페이스는 이번 변경 내용에 없습니다: {interface_summary(row)}",
            }
            for row, table in near[:FLOW_PASSAGES]
        ]
    requirements = [item for item in ids if item.startswith("SFR-")]
    if not requirements and values and terms:
        requirements = requirements_with_value(
            await queries.head_passages_with(db, user, project_id, team_id, values),
            terms,
            values,
        )
    hits = (
        await _trace_hits(db, user, project_id, team_id, requirements)
        if requirements
        else []
    )
    interfaces = [item for item in ids if item.startswith("IF-")]
    if interfaces and not hits:
        rows = await queries.head_passages_with(
            db, user, project_id, team_id, interfaces
        )
        flows = [row for row in rows if "흐름" in (row.get("heading") or "")]
        hits = [
            {
                **row,
                "literal": 1,
                **(
                    {
                        "guide": f"{FLOW_GUIDE}: {steps}. 앞 단계가 끝나는 때에 다음 단계가 시작되므로, 앞 단계의 방식이나 시점이 바뀌면 다음 단계를 시작하는 조건(트리거)도 그에 맞춰 고쳐야 합니다"
                    }
                    if (steps := flow_summary(row, interfaces))
                    else {}
                ),
                "note": f"바뀐 {', '.join(interfaces[:2])}이(가) 들어 있는 업무 흐름 (앞뒤 단계가 이어진다)",
            }
            for row in flows[:FLOW_PASSAGES]
        ]
    return hits


async def _connected_hits(
    state: ChatState,
    db,
    user,
    project_id: int,
    hits: list[dict],
    words: list[str],
    team: str | None,
) -> list[dict]:
    """가정형: 항목이 적힌 문단에서 이어지는 산출물. 요구사항 추적표, 물은 인터페이스가 쓰이는 화면을 가진 팀 문서,
    같은 산출물에서 지금 값이 적힌 항목 문단."""
    team_id = state.get("team_id")
    asked_ids = [item for word in words for item in ID_PATTERN.findall(word)]
    requirements = requirement_ids(hits, words)
    if not requirements and asked_ids:
        # 테이블·인터페이스 ID로 물으면 요구사항 줄에는 그 ID가 없다. 여러 요구사항이 함께 쓰는 ID면 넓어서 쓰지 않는다
        traced = traced_requirements(
            await queries.head_passages_with(db, user, project_id, team_id, asked_ids),
            asked_ids,
        )
        requirements = traced if len(traced) <= TRACE_ROWS else []
    found = (
        await _trace_hits(db, user, project_id, team_id, requirements)
        if requirements
        else []
    )
    # 디자인팀의 퍼블리싱 목록에는 인터페이스 ID가 없고 화면 ID만 있다
    interfaces = [item for item in asked_ids if item.startswith("IF-")]
    defined = (
        await queries.head_passages_with(db, user, project_id, team_id, interfaces)
        if interfaces and team
        else []
    )
    if defined and not any(row["owner_team"] == team for row in defined):
        screens = screens_of(defined, interfaces)
        rows = (
            await queries.head_passages_with(
                db, user, project_id, team_id, screens, owner_team=team, owned=[]
            )
            if screens
            else []
        )
        found += [
            {
                **row,
                "literal": 1,
                "note": f"물은 {', '.join(interfaces)}이(가) 쓰이는 화면 {', '.join(screens)}을(를) 이 팀 문서가 다룬다",
                "condition": f"{', '.join(interfaces)}이(가) 쓰이는 화면({', '.join(screens)})을 {team_label(team)} 문서가 다루지만, "
                "화면에 보이는 항목이 바뀔 때만 이 팀도 영향이 있어요.",
            }
            for row in lines_with(
                [row for row in rows if row["owner_team"] == team],
                screens,
                SCREEN_PASSAGES,
            )
        ]
    # 인터페이스 개요 문단만 찾고 값이 적힌 '요청 항목' 문단은 놓칠 때가 있다 (IF-015의 10~500자)
    if units := value_units(asked(state)):
        siblings = []
        for hit in hits:
            item = last_item(hit.get("heading"))
            if not item or has_unit_value(hit["text"], units):
                continue
            rows = await queries.head_passages_with(
                db, user, project_id, team_id, [item]
            )
            siblings += [
                {**row, "literal": 1, "note": f"{item}에 지금 적힌 값"}
                for row in rows
                if row["version_id"] == hit.get("version_id")
                and last_item(row.get("heading")) == item
                and has_unit_value(row["text"], units)
            ]
        found += siblings[:SIBLING_PASSAGES]
    return found


async def hypothetical_retrieve(
    state: ChatState, runtime: Runtime[ChatContext], user
) -> dict:
    """가정형 영향 질문: 질문 대상을 지금 쓰고 있는 문서를 찾고 문서마다 소유 팀을 붙인다.
    검색어(주제어)마다 후보를 모으고, 후보에 문서가 없는 팀은 그 팀 문서 이름을 붙여 후보를 더 모은 뒤
    재랭킹은 질문으로 한 번만 한다. 권한(팀 내부)은 후보 검색과 소유 팀 조회 둘 다에서 거른다."""
    context = runtime.context
    async with SessionLocal() as db:
        heads = await doc_repo.list_head_documents(
            db, user, context.project_id
        )  # 볼 수 있는 HEAD만
        teams = await queries.project_teams(db, context.project_id)
        hidden = await queries.count_hidden_heads(
            db, context.project_id, state.get("team_id")
        )
        words = topic_words((state.get("tool_args") or {}).get("topic_terms"))
        literal = await queries.head_passages_with(
            db, user, context.project_id, state.get("team_id"), prefilter(words, [])
        )
        team_names = await queries.all_team_names(db, context.project_id)
        words = main_words(literal, words)
        # 항목 이름 없이 값만 적힌 곳 ("결제 유효시간 15분" → 배치 IF-027 "15분 경과")
        linked = []
        if words:
            values, ids = current_values(literal, words[0])
            linked = (
                linked_passages(
                    await queries.head_passages_with(
                        db,
                        user,
                        context.project_id,
                        state.get("team_id"),
                        values[:LINKED_VALUES],
                    ),
                    words[0],
                    values[:LINKED_VALUES],
                    ids,
                    LINKED_POOL,
                )
                if values
                else []
            )
    owner_of = {version.name: team for _, version, team, *_ in heads}
    team_docs: dict[str, list[str]] = {}
    for _, version, team, *_ in heads:
        if team:
            team_docs.setdefault(team, []).append(version.name)

    pool = await gather_candidates(
        user, context.project_id, hypothetical_queries(state)
    )
    # 요구사항·화면·인터페이스·테이블·테스트 문서를 팀마다 가진다. QA 테스트케이스가 자주 빠졌다
    covered = {owner_of.get(hit["document_name"]) for hit in pool}
    missing = [team for team in team_docs if team not in covered][
        :HYPOTHETICAL_TEAM_SEARCHES
    ]
    if missing:
        terms = " ".join(
            (state.get("tool_args") or {}).get("topic_terms") or [asked(state)]
        )
        pool += await gather_candidates(
            user,
            context.project_id,
            [
                f"{terms} {' '.join(document_core_name(name) for name in team_docs[team])}"
                for team in missing
            ],
            per_query=HYPOTHETICAL_TEAM_PER_QUERY,
        )
    # 항목이 글자 그대로 적힌 문단을 팀마다 더한다. 의미 검색은 컬럼 하나에 적힌 '주문번호'를 자주 놓친다
    for team in team_docs:
        pool += best_literal(
            [row for row in literal if row["owner_team"] == team],
            words,
            [],
            LITERAL_PER_TEAM,
        )
    pool = [
        {**hit, "literal": literal_score(hit["text"], words, [])}
        for hit in {hit["chunk_id"]: hit for hit in pool}.values()
    ]
    ranked = best_per_document([await rerank(asked(state), pool)], len(pool))

    hits = ranked[:HYPOTHETICAL_DOCS]
    covered = {owner_of.get(hit["document_name"]) for hit in hits}
    # 점수 순 6개 안에 문서가 없는 팀은 그 팀 문서 중 가장 관련 높은 문단을 하나 더 넣는다 (기준 점수 이상만)
    for team in team_docs:
        if team in covered:
            continue
        extra = next(
            (
                hit
                for hit in ranked[HYPOTHETICAL_DOCS:]
                if owner_of.get(hit["document_name"]) == team
            ),
            None,
        )
        if extra:
            hits.append(extra)
    # 검색이 이미 고른 문단에도 "지금 값이 적힌 곳" 표시를 붙인다: 표시가 없으면 LLM이 그 팀을 빠뜨린다
    marks = {hit["chunk_id"]: hit["linked"] for hit in linked}
    hits = [{**hit, "linked": marks[hit["chunk_id"]]} if hit["chunk_id"] in marks else hit for hit in hits]
    chosen = {hit["chunk_id"] for hit in hits}
    covered = {hit["document_name"] for hit in hits}
    batch = "배치" in asked(state)
    # 아직 없는 문서 먼저. "배치도 고쳐야 해?"는 문서가 이미 있어도 배치 항목을 가장 먼저 둔다 (상한에 잘리면 답하지 못한다)
    linked = sorted(
        (hit for hit in linked if hit["chunk_id"] not in chosen),
        key=lambda hit: (not (batch and "배치" in (hit.get("heading") or "")), hit["document_name"] in covered),
    )[:LINKED_PASSAGES]
    question = asked(state)
    team_id = mentioned_team(question, team_names) or (
        state.get("team_id") if OUR_TEAM.search(question) else None
    )
    team = team_names.get(team_id)
    async with SessionLocal() as db:
        connected = await _connected_hits(
            state, db, user, context.project_id, hits, words, team
        )
    hits = unique_hits(hits + linked + connected, HYPOTHETICAL_MAX_DOCS)
    hits = [{**hit, "owner_team": owner_of.get(hit["document_name"])} for hit in hits]
    # 다른 팀 문서에 "담당 개발팀"으로 적혀 있으면 관련이 있을 수 있어 '찾지 못했다'고 하지 않는다
    found = team is None or any(
        team == hit["owner_team"] or team in hit["text"] for hit in hits
    )
    return {
        "unmatched_team": None if found else team,
        "hits": hits,
        "previous_results": [
            {"doc": hit["document_name"], "section": section_label(hit.get("heading"))}
            for hit in hits
        ],
        "project_teams": teams,
        "hidden_documents": hidden,
    }


# "화면 몇 개야?"처럼 문서 전체를 봐야 하는 질문은 검색 상위 문단만으로 답하지 못한다
_COUNT = re.compile(r"(화면|요구사항|인터페이스|테이블|테스트\s*케이스)\S{0,8}?\s*(?:총\s*)?(?:몇\s*(?:개|건)|개수|갯수)")
_COUNT_LABELS = {"화면": "화면ID", "요구사항": "요구사항ID", "인터페이스": "인터페이스ID", "테이블": "테이블명", "테스트케이스": "테스트케이스ID"}
_SUMMARY = re.compile(r"요약|개요|전체\s*내용")
DEFINITION_HITS = 2  # ID 하나마다 더하는 정의 문단 수
OVERVIEW_SECTIONS = 30
OVERVIEW_CHARS = 150


def _definitions(rows: list[dict], item: str) -> list[dict]:
    """item의 값을 정의하는 문단: 'ID: item'이 적힌 줄이 긴 것부터 (권한표·추적표의 짧은 줄보다 요구사항 본문)."""
    line = re.compile(rf"(?:ID|테이블명)\s*:\s*{re.escape(item)}(?![A-Za-z0-9_-])")
    scored = [(max(len(found) for found in row["text"].splitlines() if line.search(found)), row)
              for row in rows if line.search(row["text"])]
    return [row for _, row in sorted(scored, key=lambda pair: -pair[0])[:DEFINITION_HITS]]


def _count_hits(rows: list[dict], kind: str) -> list[dict]:
    """문서마다 그 종류의 ID를 모두 세어 근거 한 덩어리로 만든다."""
    label = _COUNT_LABELS[kind]
    pattern = re.compile(rf"{label.removesuffix('ID')}\s*{'ID' if label.endswith('ID') else ''}\s*:\s*([A-Z]+[-_][A-Z0-9_-]+)")
    found: dict[int, tuple[dict, list[str]]] = {}
    for row in rows:
        if ids := pattern.findall(row["text"]):
            found.setdefault(row["version_id"], (row, []))[1].extend(ids)
    hits = []
    for row, ids in sorted(found.values(), key=lambda pair: -len(set(pair[1])))[:DEFINITION_HITS + 1]:
        ids = sorted(set(ids))
        hits.append({**row, "chunk_id": -row["version_id"], "heading": f"{kind} 전체", "literal": 1,
                     "text": f"{row['document_name']}의 {kind} 수: {len(ids)}개. 목록: {', '.join(ids)}"})
    return hits


def _overview_hits(rows: list[dict]) -> list[dict]:
    """문서 요약: 구간마다 첫 문단의 앞부분을 모은다."""
    sections: dict[str, str] = {}
    for row in rows:
        sections.setdefault(section_label(row.get("heading")), " ".join(row["text"].split())[:OVERVIEW_CHARS])
    if not sections:
        return []
    text = "\n".join(f"- {name}: {body}" for name, body in list(sections.items())[:OVERVIEW_SECTIONS])
    return [{**rows[0], "chunk_id": -rows[0]["version_id"], "heading": "문서 전체 구성", "literal": 1, "text": text}]


async def lookup_hits(state: ChatState, user, project_id: int) -> list[dict]:
    """검색 순위에 맡기면 빠지는 근거: 물은 ID의 정의 문단, 개수를 셀 전체 목록, 요약할 문서의 구간들."""
    question = asked(state)
    items = list(dict.fromkeys(ID_PATTERN.findall(question)))[:DEFINITION_HITS]
    count = _COUNT.search(question)
    named = named_document(question, state.get("head_documents") or []) if _SUMMARY.search(question) else None
    if not (items or count or named):
        return []
    team_id = state.get("team_id")
    hits: list[dict] = []
    try:
        async with SessionLocal() as db:
            if items:
                rows = await queries.head_passages_with(db, user, project_id, team_id, items)
                hits += [{**row, "literal": 1} for item in items for row in _definitions(rows, item)]
            if count:
                kind = re.sub(r"\s", "", count[1])
                rows = await queries.head_passages_with(db, user, project_id, team_id, [f"{_COUNT_LABELS[kind]}:"])
                hits += _count_hits(rows, kind)
            if named:
                rows = await queries.head_passages_with(db, user, project_id, team_id, [""], named=named)
                hits += _overview_hits([row for row in rows if row["version_id"] == rows[0]["version_id"]])
    except SQLAlchemyError:
        logger.warning("보조 근거 조회에 실패했습니다. 기본 검색 결과로 답합니다.", exc_info=True)
        return []
    return hits


async def same_line_hits(
    state: ChatState, user, project_id: int, hits: list[dict]
) -> list[dict]:
    """검색이 놓친 문단: 질문의 낱말이 한 줄에 함께 적힌 것. 표 한 줄에만 적힌 값(IF-032 상품명 최대 120자)은
    의미 검색 순위가 낮아 빠지고, 그러면 문서마다 값이 다르다는 것도 알리지 못한다."""
    words = question_words(state["search_query"])
    if len(words) < SAME_LINE_WORDS:
        return []
    try:
        async with SessionLocal() as db:
            rows = await queries.head_passages_with(
                db, user, project_id, state.get("team_id"), words
            )
    except SQLAlchemyError:
        # 보조 검색이라 실패해도 원래 검색 결과로 답한다
        logger.warning(
            "같은 줄 문단 검색에 실패했습니다. 기본 검색 결과로 답합니다.",
            exc_info=True,
        )
        return []
    found = {hit["chunk_id"] for hit in hits}
    known = {re.sub(r"\s+", "", value) for hit in hits for value in _line_values(hit.get("text") or "", words)}
    candidates = [
        row
        for row in same_line_passages(rows, words, SAME_LINE_POOL * NEW_VALUE_SCAN)
        if row["chunk_id"] not in found
    ]
    # 검색 결과에 없는 값(8~16자)이 적힌 문단을 먼저: 문서마다 값이 다르다는 것을 알리려면 그 문단이 있어야 한다
    documents = {hit.get("document_name") for hit in hits}
    # 같은 문서의 다른 문단보다 아직 없는 문서(화면설계서)를 먼저
    candidates.sort(key=lambda row: (not _new_value_line(row["text"], words, known), row["document_name"] in documents))
    return candidates[:SAME_LINE_HITS]


def _line_values(text: str, words: list[str]) -> list[str]:
    """질문 낱말이 함께 적힌 줄의 값 (비밀번호 규칙 줄의 10~20자)."""
    return [value for line in text.splitlines()
            if sum(term_in_text(word, line) for word in words) >= SAME_LINE_WORDS
            for value in RANGE_VALUE.findall(line)]


def _unit(value: str) -> str:
    return re.sub(r"^[±\d,.~\s]+", "", value)


def _new_value_line(text: str, words: list[str], known: set[str]) -> bool:
    """질문 낱말이 함께 적힌 줄에 아는 값과 단위는 같고 크기가 다른 값이 있는가 (10~20자 ↔ 8~16자). 5회·30분처럼 다른 항목의 값은 아니다."""
    units = {_unit(value) for value in known}
    return any(re.sub(r"\s+", "", value) not in known and _unit(value) in units
               for value in _line_values(text, words))


async def column_hits(
    state: ChatState, user, project_id: int, hits: list[dict]
) -> list[dict]:
    """질문한 항목이 컬럼 이름으로만 적힌 문단. 이행계획서는 신용등급을 CREDIT_GRADE로만 적어 검색으로는 찾지 못한다.
    테이블정의서의 컬럼 한글명으로 이어 찾고, 질문은 처음 것을 쓴다 (고쳐 쓴 검색어는 항목 이름이 바뀔 수 있다)."""
    question = search_question(state)
    words = question_words(question)
    try:
        async with SessionLocal() as db:
            team_id = state.get("team_id")
            definitions = await queries.head_passages_with(
                db, user, project_id, team_id, [COLUMN_NAME_LABEL]
            )
            columns = named_columns([row["text"] for row in definitions], words)
            if not columns:
                return []
            rows = await queries.head_passages_with(
                db, user, project_id, team_id, list(columns)
            )
    except SQLAlchemyError:
        logger.warning(
            "컬럼 이름 문단 검색에 실패했습니다. 기본 검색 결과로 답합니다.",
            exc_info=True,
        )
        return []
    known = {
        hit["chunk_id"] for hit in [*hits, *definitions]
    }  # 컬럼 정의 자체는 한글명이 있어 원래 검색이 찾는다
    rows = {
        row["chunk_id"]: {
            **row,
            "text": with_column_names(row["text"], columns),
            "literal": 1,
        }
        for row in rows
        if row["chunk_id"] not in known
    }
    # 문단 전체로 견주면 다른 컬럼 줄에 묻힌다: 그 컬럼이 적힌 줄만 문서 이름과 함께 질문과 견준다
    lines = [
        {
            "chunk_id": key,
            "heading": f"{row['document_name']} {row['heading'] or ''}",
            "text": "\n".join(
                line
                for line in row["text"].splitlines()
                if any(column in line for column in columns)
            )
            or row["text"],
        }
        for key, row in rows.items()
    ]
    return [
        rows[hit["chunk_id"]] for hit in (await rerank(question, lines))[:COLUMN_HITS]
    ]


# 재랭커(KURE) 점수 기준 두 단계. 12/17 로컬 실측: 질문과 맞는 문단 -0.5~+8, 맞지 않는 문단 -2 아래.
# - CANDIDATE: 이 이상이면 답변 LLM에 근거로 넘긴다. 적합한지는 LLM이 판단한다(insufficient). 판정용 호출은 따로 없다
# - CONFIDENT: LLM 없이 원문으로 보여 줄 때의 기준. 관련이 약한 문단이 원문으로 노출되지 않게 높게 둔다
# 평가셋으로 다시 맞춘다
CANDIDATE_SCORE = -1.5


def section_label(heading: str | None) -> str:
    """제목 경로의 마지막 두 단계. '문서 > 3. 프로세스 상세 > P-03 결재 > 업무 규칙' → 'P-03 결재 > 업무 규칙'."""
    if not heading:
        return ""
    parts = [part.strip() for part in heading.split(">") if part.strip()]
    return " > ".join(parts[-2:])


def unique_hits(hits: list[dict], limit: int) -> list[dict]:
    """같은 문서 이름·같은 본문(같은 문서가 두 번 올라간 경우)은 하나로 합친다."""
    seen: set[tuple[str, str]] = set()
    picked = []
    for hit in hits:
        key = (hit["document_name"], " ".join(hit["text"].split()))
        if key in seen:
            continue
        seen.add(key)
        picked.append(hit)
        if len(picked) == limit:
            break
    return picked


# ── 답변 생성 (LLM) ──
NEW_VALUE_SCAN = 4  # 다른 값이 적힌 문단을 찾을 때 더 넓게 보는 배수
SAME_LINE_POOL = 8  # 질문 낱말이 한 줄에 함께 적힌 문단 후보 수
COLUMN_HITS = 2  # 컬럼 이름으로만 적혀 있어서 더하는 문단 수
SAME_LINE_HITS = 2  # 그중 검색 결과에 없어서 더하는 문단 수
# 영향 질문의 주제 문단 수: 문단이 많으면 답이 문서 내용 쪽으로 끌려가 팀 판정을 놓쳤다 (26.12.18)
IMPACT_PASSAGES = 4  # 대상 팀 문서 문단(최대 2개) + 그 밖의 관련 문단


FLOW_GUIDE = "바뀐 단계와 이어지는 다음 단계"
GUIDE = (
    "안내: "  # 코드가 문서에서 뽑은 문장. 답에 빠져 있으면 그대로 붙인다 (with_guides)
)
