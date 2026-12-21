from __future__ import annotations

import json
import re

from langgraph.runtime import Runtime

from app.assistant import llm
from app.assistant.schemas import HISTORY_PROMPT_ANSWER_CHARS
from app.assistant.search import (
    FINAL_LIMIT,
    gather_candidates,
    rerank,
    search_documents,
)
from app.assistant.state import ChatContext, ChatState, Intent, Source
from app.assistant.tools import TOOLS, ToolArgs, queries
from app.assistant.tools.base import ID_PATTERN, MAX_TOPIC_TERMS, topic_label
from app.assistant.tools.find_head import asks_for_list, match_names
from app.core.exceptions import ForbiddenError
from app.db.session import SessionLocal
from app.documents import repository as doc_repo
from app.organizations import repository as user_repo
from app.projects import repository as project_repo

FALLBACK_ANSWER = (
    "HEAD 문서에서 근거를 찾지 못했습니다. 승인된 문서에 없는 내용은 답하지 않습니다. "
    "질문을 문서명이나 요구사항 ID와 함께 다시 적어주세요."
)
# 승인 직후: HEAD는 바로 바뀌지만 검색용 임베딩은 워커가 나중에 끝낸다. 그 사이에는 "없다"고 단정하지 않는다
PREPARING_ANSWER = (
    "검색할 수 있는 HEAD 문서에서는 근거를 찾지 못했습니다. 다만 최근 승인된 문서({documents})는 아직 검색 준비가 "
    "끝나지 않아 확인하지 못했어요. 잠시 후 다시 물어봐 주세요. 같은 안내가 계속 나오면 관리자에게 알려 주세요."
)
NOT_SEARCHABLE_STATUSES = ("PENDING", "RUNNING", "FAILED")  # core.document_workflow.with_embedding_status
MAX_PREPARING_NAMES = 3
OUT_OF_SCOPE_ANSWER = (
    "프로젝트 문서에 관한 질문만 답할 수 있어요. "
    "문서 내용·변경 이력·변경 영향·내 할 일·최신본을 물어보세요."
)
CLARIFY_ANSWER = (
    "어떤 변경을 말하는지 알 수 없어요. 문서 이름이나 항목(예: 요구사항정의서 v3, 배송비 기준, SFR-012)으로 "
    "다시 물어봐 주세요."
)
GREETING_ANSWER = "네, 언제든 물어보세요. 문서 내용·변경 이력·변경 영향·내 할 일·최신본을 찾아 드릴 수 있어요."

_CITATION = re.compile(r"\[(\d+)\]")


async def load_context(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """요청한 사용자가 이 프로젝트 멤버인지 DB로 확인하고, 사용자의 팀을 상태에 둔다."""
    async with SessionLocal() as db:
        member = await project_repo.get_project_member(
            db, runtime.context.project_id, runtime.context.user_id
        )
    if member is None:
        raise ForbiddenError("프로젝트 멤버만 챗봇을 사용할 수 있습니다.")
    return {"team_id": member.project_team_id}


# ── 키워드 규칙: LLM 키가 없거나 호출이 실패할 때 쓰는 의도 분류 ──
# 키워드는 프론트 목업(mocks/data.ts assistantKnowledge)과 맞췄다. 위에서부터 먼저 맞는 것을 쓴다.
_STUB_INTENT_KEYWORDS: tuple[tuple[Intent, tuple[str, ...]], ...] = (
    (
        "out_of_scope",
        ("날씨", "점심"),
    ),  # 인사·감사는 rule_intent가 먼저 greeting으로 본다
    ("find_head", ("최신본", "최신", "화면설계서")),
    (
        "change_history",
        ("지난주", "이번주", "뭐 바뀐", "바뀐", "변경 이력", "최근 승인"),
    ),
    ("my_todo", ("확인 안", "미확인", "할 일")),
    ("impact", ("영향",)),
)


# 키워드 규칙: 기간·팀 범위 (LLM이 실패할 때 ToolArgs를 채운다)
_STUB_PERIODS = (
    ("지난달", "last_month"),
    ("이번 달", "this_month"),
    ("이번달", "this_month"),
    ("어제", "yesterday"),
    ("지난주", "last_week"),
    ("이번주", "this_week"),
    ("이번 주", "this_week"),
    ("오늘", "today"),
    ("최근", "recent"),
)


# 내 할 일 종류 (LLM이 실패하거나 Decisions 경로라 todo_kind가 없을 때). 위에서부터 먼저 맞는 것
_TODO_KIND_KEYWORDS = (
    ("submissions", ("올린", "제출", "반려된 내", "내 제출", "승인됐", "승인 났")),
    ("approvals", ("승인해야", "승인할", "결재")),
    ("notifications", ("알림", "리마인드", "확인 안", "응답 안", "응답해야", "미확인")),
)


# 이미 응답한 알림을 묻는 말 ("작업 필요로 응답한 거", "작업 불필요 누른 변경"). "응답 안 한·응답해야 할"은 아니다
_RESPONDED = re.compile(r"(?:답|표시|체크|선택)(?:한|했|하신)(?!\s*적\s*(?:이\s*)?없)|누른|눌렀")


def rule_todo_kind(question: str) -> str | None:
    if _RESPONDED.search(question):
        return "responded"
    for kind, words in _TODO_KIND_KEYWORDS:
        if any(word in question for word in words):
            return kind
    return None


def stub_tool_args(question: str) -> dict:
    args: dict = {}
    if kind := rule_todo_kind(question):  # my_todo가 아니면 도구가 쓰지 않는다
        args["todo_kind"] = kind
    for word, period in _STUB_PERIODS:
        if word in question:
            args["period"] = period
            break
    ids = list(dict.fromkeys(ID_PATTERN.findall(question)))[:MAX_TOPIC_TERMS]
    if ids:  # 키워드 규칙은 산출물 ID만 주제어로 쓴다
        args["topic_terms"] = ids
    if "우리 팀" in question or "우리팀" in question:
        args["team"] = "mine"
    elif "전체" in question or "모든 팀" in question:
        args["team"] = "all"
    return args


# 가리키는 말만 있는 질문 ("이 변경 우리 팀이 봐야 돼?"): 화면 문맥이 없으면 무엇인지 알 수 없다
_DEICTIC = re.compile(r"(?<![가-힣])(?:이|그)\s?(?:변경|문서|건)|(?<![가-힣])(?:이거|그거)")


def needs_clarification(state_intent: str, args: dict, question: str, has_history: bool) -> bool:
    """앞 대화가 없고, 변경 이력·영향 질문이 문서·주제 없이 '이 변경·이거'로만 가리키면 되묻는다."""
    return (
        not has_history
        and state_intent in ("change_history", "impact")
        and not args.get("document_name")
        and not args.get("topic_terms")
        and bool(_DEICTIC.search(question))
    )


# 가정형 영향 질문: 아직 일어나지 않은 변경 ("바꾸면 어느 팀이 고쳐야 해?")
_HYPOTHETICAL = re.compile(r"(바뀌|바꾸|늘리|줄이|늘어나|줄어들|변경하|변경되|바꿔지)면|(으로|로) 하면")
_HYPOTHETICAL_ASK = ("팀", "누구", "알려", "고쳐", "고칠", "바꿔야", "영향", "작업", "수정", "반영")


def is_hypothetical(question: str) -> bool:
    """가정한 변경 + 영향을 묻는 말이 함께 있으면 가정형 (키워드 규칙·LLM 결과 보정)."""
    return bool(_HYPOTHETICAL.search(question)) and any(word in question for word in _HYPOTHETICAL_ASK)


_GREETING_WORDS = ("안녕", "고마워", "고맙", "감사", "땡큐", "수고")
_GREETING_MAX_CHARS = 12  # 짧은 말만 인사로 본다 ("고마워 근데 배송비는?"은 질문)


def rule_intent(question: str) -> Intent:
    compact = re.sub(r"[\s!.~?ㅎㅋ^]+", "", question)
    if len(compact) <= _GREETING_MAX_CHARS and any(
        word in compact for word in _GREETING_WORDS
    ):
        return "greeting"
    for candidate, keywords in _STUB_INTENT_KEYWORDS:
        if any(keyword in question for keyword in keywords):
            return candidate
    return "doc_qa"


# 변경 내용을 묻는 말 + 팀 영향을 묻는 말이 함께 있는 질문 ("바뀐 거 요약하고 우리 팀 영향 있는지")
_ASKS_CHANGES = re.compile(
    r"요약|정리|(?:뭐|뭘|무엇|무슨|어떻게|언제|어디).{0,8}(?:바뀌|바뀐|바꼈|달라|변경)|바뀐\s*(?:내용|점|부분)|변경\s*(?:내용|사항|내역|점)"
)
_ASKS_IMPACT = re.compile(
    r"영향|팀[가-힣]*\s.{0,12}(?:(?:고쳐|수정해|반영해|작업해|확인해|봐|바꿔)야|고칠|작업할|할\s*(?:거|것|일))"
)


def asks_changes_and_impact(question: str) -> bool:
    return bool(_ASKS_CHANGES.search(question) and _ASKS_IMPACT.search(question))


async def _head_document_names(runtime: Runtime[ChatContext]) -> list[str]:
    """사용자가 볼 수 있는 HEAD 문서의 핵심 이름 (LLM 입력·문서 이름 검증용)."""
    async with SessionLocal() as db:
        user = await user_repo.get_active_user_by_id(db, runtime.context.user_id)
        if user is None:
            raise ForbiddenError("사용자를 찾을 수 없습니다.")
        heads = await doc_repo.list_head_documents(db, user, runtime.context.project_id)
    return sorted({document_core_name(version.name) for _, version, *_ in heads})


async def route_intent(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """LLM이 의도와 조회 조건을 고른다. 키가 없거나 실패하면 키워드 규칙.
    앞 대화가 없으면 Decisions API를 먼저 써 본다 (빠르다). 확신이 없으면 기존 분류(구조화 출력)로 넘긴다."""
    question = state["question"]
    documents = await _head_document_names(runtime)
    history = _history_for_prompt(state.get("history", []))
    route = None if history else await llm.decide_route(question, documents)
    source = "decision"
    if route is None:
        route = await llm.classify(question, documents, history)
        source = "llm"
    if route is None:  # 키워드 규칙은 앞 대화를 쓰지 못한다: 질문 그대로
        hypothetical = is_hypothetical(question)
        return {
            "intent": "impact" if hypothetical else rule_intent(question),
            "tool_args": stub_tool_args(question),
            "intent_source": "rule",
            "head_documents": documents,
            "standalone_question": question,
            "doc_query": None,
            "hypothetical": hypothetical,
        }
    args = {
        key: value
        for key, value in route.model_dump(
            exclude={"intent", "standalone_question", "doc_query", "hypothetical"}
        ).items()
        if value is not None
    }
    standalone = route.standalone_question or question
    clarify = needs_clarification(route.intent, args, question, bool(history))
    if route.intent == "my_todo":
        kind = rule_todo_kind(standalone)
        # "응답한"은 표현이 분명해 LLM보다 먼저 본다
        args["todo_kind"] = kind if kind == "responded" else args.get("todo_kind") or kind
    intent = route.intent
    hypothetical = intent == "impact" and bool(_HYPOTHETICAL.search(standalone)) and (
        route.hypothetical or is_hypothetical(standalone))
    if intent in ("change_history", "impact") and not hypothetical and asks_changes_and_impact(standalone):
        # 의도를 하나만 고르면 다른 요청이 빠진다: 영향 도구가 변경 내용까지 함께 답한다
        intent = "impact"
        args["with_changes"] = True
    return {
        "intent": intent,
        "tool_args": args,
        "intent_source": source,
        "head_documents": documents,
        "standalone_question": standalone,
        "doc_query": route.doc_query,
        # 조건 표현(~하면·바뀌면)이 있어야 가정형이다. LLM이 놓쳐도 표현이 분명하면 가정형으로 본다
        # ("비밀번호 10자 변경 우리 팀도 작업해야 돼?"는 이미 승인된 변경이라 가정형이 아니다)
        "hypothetical": hypothetical,
        "clarify": clarify,
    }


def _history_for_prompt(history: list[dict]) -> list[dict] | None:
    """분류 LLM에 넣는 앞 대화: 답은 짧게 자르고 출처 문서 이름을 붙인다. 없으면 None."""
    turns = [
        {
            "question": turn["question"],
            "answer": turn["answer"][:HISTORY_PROMPT_ANSWER_CHARS],
            **({"sources": turn["sources"]} if turn.get("sources") else {}),
        }
        for turn in history
    ]
    return turns or None


def asked(state: ChatState) -> str:
    """검색·도구·답변에 쓰는 질문: 앞 대화를 채운 독립 질문 (없으면 입력 그대로).
    값 검증은 이것이 아니라 사용자가 입력한 question만 근거로 인정한다 (앞 답의 숫자가 검증을 통과하지 않게)."""
    return state.get("standalone_question") or state["question"]


def search_question(state: ChatState) -> str:
    """문서 검색에 쓰는 질문: 내용 부분만 떼어 낸 doc_query (복합·범위 밖이 섞인 질문),
    변경 이력·영향의 주제 문단이면 주제어, 없으면 독립 질문."""
    if state.get("doc_query"):
        return state["doc_query"]
    terms = (state.get("tool_args") or {}).get("topic_terms")
    if state.get("topic_passages") and terms:
        return " ".join(terms)
    return asked(state)


async def rewrite_query(state: ChatState) -> dict:
    """처음 검색은 질문 그대로 (12/17 실측: 미리 바꿔도 효과가 없었다).
    재검색 때는 처음 검색어와 빗나간 결과를 보고 LLM이 검색어를 고쳐 쓴다. 실패하거나 같은 검색어면 재검색하지 않는다."""
    attempts = state.get("retrieve_attempts", 0) + 1
    # 앞 시도의 답변 상태를 지운다 (재검색 뒤 generate가 처음부터 다시 쓴다)
    reset = {
        "retrieve_attempts": attempts,
        "generate_attempts": 0,
        "feedback": [],
        "insufficient": False,
        "llm_failed": False,
        "rewrite_failed": False,
    }
    if attempts == 1:
        return {**reset, "search_query": search_question(state)}
    previous = state.get("search_query", search_question(state))
    query = await llm.rewrite(
        search_question(state),
        previous,
        state.get("previous_results", []),
        state.get("head_documents", []),
    )
    if query is None or query == previous:
        return {**reset, "rewrite_failed": True}
    return {**reset, "search_query": query}


PREVIOUS_RESULTS = 5  # 재작성 LLM에 넘기는 빗나간 결과 수


HYPOTHETICAL_DOCS = 6  # 가정형: 점수 순으로 먼저 고르는 문서 수 (문서당 문단 1개)
HYPOTHETICAL_QUERIES = 4  # 가정형: 검색 횟수 상한 (주제어 전체 1번 + 주제어별)
HYPOTHETICAL_TEAM_SEARCHES = 4  # 가정형: 후보에 문서가 하나도 없는 팀을 그 팀 문서 이름과 함께 다시 찾는 횟수 상한
HYPOTHETICAL_TEAM_PER_QUERY = 3  # 가정형: 팀 보완 검색어마다 후보 수
TOPIC_PER_QUERY = 10  # 변경 이력·영향의 주제 문단: 후보 수 (일반 문서 질문 retrieve()는 20개)
HYPOTHETICAL_MAX_DOCS = HYPOTHETICAL_DOCS + HYPOTHETICAL_TEAM_SEARCHES


def hypothetical_queries(state: ChatState) -> list[str]:
    """가정형 검색어: 주제어를 모은 검색어 1개 + 주제어가 여럿이면 하나씩. RAG 검색은 5개까지만 돌려줘서
    한 번으로는 요구사항·화면·인터페이스·테이블·테스트 문서를 다 덮지 못한다."""
    terms = (state.get("tool_args") or {}).get("topic_terms") or []
    if not terms:
        return [asked(state)]
    queries_ = [" ".join(terms)] + (terms if len(terms) > 1 else [])
    return list(dict.fromkeys(queries_))[:HYPOTHETICAL_QUERIES]


def best_per_document(hit_lists: list[list[dict]], limit: int) -> list[dict]:
    """여러 검색 결과에서 문서마다 재랭커 점수가 가장 높은 문단 하나. 점수 순, limit개."""
    best: dict[str, dict] = {}
    for hits in hit_lists:
        for hit in hits:
            if hit.get("rerank_score", 0) < CANDIDATE_SCORE:
                continue
            kept = best.get(hit["document_name"])
            if kept is None or hit.get("rerank_score", 0) > kept.get("rerank_score", 0):
                best[hit["document_name"]] = hit
    return sorted(best.values(), key=lambda hit: hit.get("rerank_score", 0), reverse=True)[:limit]


async def _hypothetical_retrieve(state: ChatState, runtime: Runtime[ChatContext], user) -> dict:
    """가정형 영향 질문: 질문 대상을 지금 쓰고 있는 문서를 찾고 문서마다 소유 팀을 붙인다.
    검색어(주제어)마다 후보를 모으고, 후보에 문서가 없는 팀은 그 팀 문서 이름을 붙여 후보를 더 모은 뒤
    재랭킹은 질문으로 한 번만 한다. 권한(팀 내부)은 후보 검색과 소유 팀 조회 둘 다에서 거른다."""
    context = runtime.context
    async with SessionLocal() as db:
        heads = await doc_repo.list_head_documents(db, user, context.project_id)  # 볼 수 있는 HEAD만
        teams = await queries.project_teams(db, context.project_id)
        hidden = await queries.count_hidden_heads(db, context.project_id, state.get("team_id"))
    owner_of = {version.name: team for _, version, team, *_ in heads}
    team_docs: dict[str, list[str]] = {}
    for _, version, team, *_ in heads:
        if team:
            team_docs.setdefault(team, []).append(version.name)

    pool = await gather_candidates(user, context.project_id, hypothetical_queries(state))
    # 요구사항·화면·인터페이스·테이블·테스트 문서를 팀마다 가진다. QA 테스트케이스가 자주 빠졌다
    covered = {owner_of.get(hit["document_name"]) for hit in pool}
    missing = [team for team in team_docs if team not in covered][:HYPOTHETICAL_TEAM_SEARCHES]
    if missing:
        terms = " ".join((state.get("tool_args") or {}).get("topic_terms") or [asked(state)])
        pool += await gather_candidates(
            user, context.project_id,
            [f"{terms} {' '.join(document_core_name(name) for name in team_docs[team])}" for team in missing],
            per_query=HYPOTHETICAL_TEAM_PER_QUERY,
        )
    pool = list({hit["chunk_id"]: hit for hit in pool}.values())
    ranked = best_per_document([await rerank(asked(state), pool)], len(pool))

    hits = ranked[:HYPOTHETICAL_DOCS]
    covered = {owner_of.get(hit["document_name"]) for hit in hits}
    # 점수 순 6개 안에 문서가 없는 팀은 그 팀 문서 중 가장 관련 높은 문단을 하나 더 넣는다 (기준 점수 이상만)
    for team in team_docs:
        if team in covered:
            continue
        extra = next((hit for hit in ranked[HYPOTHETICAL_DOCS:] if owner_of.get(hit["document_name"]) == team), None)
        if extra:
            hits.append(extra)
    hits = unique_hits(hits, HYPOTHETICAL_MAX_DOCS)
    hits = [{**hit, "owner_team": owner_of.get(hit["document_name"])} for hit in hits]
    return {
        "hits": hits,
        "previous_results": [
            {"doc": hit["document_name"], "section": section_label(hit.get("heading"))} for hit in hits
        ],
        "project_teams": teams,
        "hidden_documents": hidden,
    }


async def retrieve(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """RAG 담당 retrieve()로 HEAD 문서 검색 (질문 나누기·하이브리드 검색·재랭킹). 권한은 검색 쿼리에서 거른다."""
    async with SessionLocal() as db:
        user = await user_repo.get_active_user_by_id(db, runtime.context.user_id)
        if user is None:
            raise ForbiddenError("사용자를 찾을 수 없습니다.")
    if state.get("hypothetical"):
        return await _hypothetical_retrieve(state, runtime, user)
    if state.get("topic_passages"):
        # 변경 이력·영향의 주제 문단: 보조 근거라 후보를 줄이고 질문 나누기 없이 찾는다 (재랭킹 1번)
        pool = await gather_candidates(
            user, runtime.context.project_id, [state["search_query"]], per_query=TOPIC_PER_QUERY
        )
        hits = (await rerank(state["search_query"], pool))[:FINAL_LIMIT]
    else:
        hits = await search_documents(
            user, runtime.context.project_id, state["search_query"],
            rewritten=state.get("retrieve_attempts", 1) > 1,
        )
    if state.get("topic_passages") and hits:
        # 변경 이력·영향의 문서 근거: 문단마다 소유 팀 (어느 팀이 어디를 고치는지)
        async with SessionLocal() as db:
            owners = await queries.head_owner_teams(
                db, user, runtime.context.project_id, state.get("team_id"),
                [hit["version_id"] for hit in hits if hit.get("version_id")],
            )
        hits = [{**hit, "owner_team": owners.get(hit.get("version_id"))} for hit in hits]
    previous_results = [
        {"doc": hit["document_name"], "section": section_label(hit.get("heading"))}
        for hit in hits[:PREVIOUS_RESULTS]
    ]
    return {"hits": hits, "previous_results": previous_results}


# 재랭커(KURE) 점수 기준 두 단계. 12/17 로컬 실측: 질문과 맞는 문단 -0.5~+8, 맞지 않는 문단 -2 아래.
# - CANDIDATE: 이 이상이면 답변 LLM에 근거로 넘긴다. 적합한지는 LLM이 판단한다(insufficient). 판정용 호출은 따로 없다
# - CONFIDENT: LLM 없이 원문으로 보여 줄 때의 기준. 관련이 약한 문단이 원문으로 노출되지 않게 높게 둔다
# 평가셋으로 다시 맞춘다
CANDIDATE_SCORE = -1.5
CONFIDENT_SCORE = 0.0


async def grade_docs(state: ChatState) -> dict:
    """재랭커 점수로 후보 문단을 남긴다. 후보가 없으면 재검색 또는 거절."""
    candidates = [
        hit
        for hit in state.get("hits", [])
        if hit.get("rerank_score", 0) >= CANDIDATE_SCORE
    ]
    return {"hits": candidates, "grounded": bool(candidates)}


_NAME_PREFIX = re.compile(r"^\s*\[[^\]]*\]\s*|^\s*\d+[_.\-\s]+")


def document_core_name(name: str) -> str:
    """'[E2E1216] 01_요구사항정의서.xlsx' → '요구사항정의서'. 질문 속 문서 이름 찾기에 쓴다."""
    core = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", name.strip())
    while True:
        stripped = _NAME_PREFIX.sub("", core, count=1)
        if stripped == core:
            return core.strip()
        core = stripped


async def _mentioned_document(db, user, project_id: int, question: str) -> str | None:
    """질문에 들어 있는 HEAD 문서 이름(핵심 부분). 여럿이면 가장 긴 것. 4단계에서 LLM 추출로 바꾼다."""
    names = {
        document_core_name(version.name)
        for _, version, *_ in await doc_repo.list_head_documents(db, user, project_id)
    }
    found = [name for name in names if len(name) >= 2 and name in question]
    return max(found, key=len) if found else None


TOPIC_PASSAGE_INTENTS = ("change_history", "impact")  # 주제어가 있으면 문서 문단도 근거로 붙이는 의도
HEAD_CANDIDATES = 3  # 최신본: 내용으로 찾은 후보 문서 수
HEAD_CANDIDATE_GAP = 2.0  # 최신본: 1위 문서와 재랭커 점수 차가 이보다 크면 후보에서 뺀다


async def head_candidates(user, project_id: int, terms: list[str]) -> list[str]:
    """최신본을 내용(ID·화면·기능)으로 가리킬 때: 그 말로 문서를 검색해 관련 문서 이름 (점수 순, 최대 3개)."""
    hits = best_per_document([await search_documents(user, project_id, " ".join(terms))], HEAD_CANDIDATES)
    if not hits:
        return []
    top = hits[0].get("rerank_score", 0)
    return [hit["document_name"] for hit in hits if top - hit.get("rerank_score", 0) <= HEAD_CANDIDATE_GAP]


async def db_tools(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """의도별 DB 도구를 부른다. 읽기 전용이라 커밋하지 않는다."""
    context = runtime.context
    args = ToolArgs.model_validate(state.get("tool_args") or {})
    async with SessionLocal() as db:
        user = await user_repo.get_active_user_by_id(db, context.user_id)
        if user is None:
            raise ForbiddenError("사용자를 찾을 수 없습니다.")
        if args.document_name is None and state["intent"] != "my_todo":
            args.document_name = await _mentioned_document(
                db, user, context.project_id, asked(state)
            )
        if state["intent"] in ("impact", "my_todo"):
            args.question = asked(state)  # 질문에 나온 팀("회원·상품팀 영향 있어?")을 판정 기준으로 쓴다
        if state["intent"] == "find_head":
            args.question = asked(state)
            if args.document_name is None and args.team != "mine":
                visible = [version.name for _, version, *_ in
                           await doc_repo.list_head_documents(db, user, context.project_id)]
                if args.topic_terms:
                    args.document_candidates = await head_candidates(user, context.project_id, args.topic_terms)
                elif not match_names(args.question, visible) and not asks_for_list(args.question):
                    # 이름도 주제어도 없지만 특정 문서를 찾는 질문 ("결제 승인 API 명세 최신본"): 질문으로 검색한다
                    args.document_candidates = await head_candidates(user, context.project_id, [args.question])
        result = await TOOLS[state["intent"]](
            db, user, context.project_id, state.get("team_id"), args
        )
    topic = state["intent"] in TOPIC_PASSAGE_INTENTS and bool(args.topic_terms)
    return {"tool_result": result.model_dump(mode="json"), "topic_passages": topic}


ANSWER_PASSAGES = 3  # 5단계(LLM 답변) 전까지 보여 주는 문단 수
PASSAGE_CHARS = 300


def section_label(heading: str | None) -> str:
    """제목 경로의 마지막 두 단계. '문서 > 3. 프로세스 상세 > P-03 결재 > 업무 규칙' → 'P-03 결재 > 업무 규칙'."""
    if not heading:
        return ""
    parts = [part.strip() for part in heading.split(">") if part.strip()]
    return " > ".join(parts[-2:])


def _passage(hit: dict) -> str:
    text = hit["text"].strip()
    heading = (hit.get("heading") or "").strip()
    if heading and text.startswith(heading):  # 청크 본문 첫 줄이 제목 경로와 같다
        text = text[len(heading) :].strip()
    text = " ".join(text.split())
    return text if len(text) <= PASSAGE_CHARS else text[:PASSAGE_CHARS].rstrip() + "…"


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


def _hit_source(hit: dict) -> Source:
    return {
        "doc": hit["document_name"],
        "version": f"HEAD v{hit['version_number']}",
        "section": section_label(hit.get("heading")),
    }


def passages_answer(hits: list[dict]) -> tuple[str, list[Source]]:
    """관련 문단을 원문 그대로 보여 준다 (LLM이 없거나 답을 검증하지 못했을 때)."""
    lines = ["관련 문단입니다."]
    sources: list[Source] = []
    for number, hit in enumerate(unique_hits(hits, ANSWER_PASSAGES), 1):
        source = _hit_source(hit)
        section = source["section"]
        lines.append(
            f"{number}. {f'[{section}] ' if section else ''}{_passage(hit)} [{number}]"
        )
        sources.append(source)
    return "\n".join(lines), sources


# ── 답변 생성 (LLM) ──
MATERIAL_PASSAGES = 5  # LLM에 넣는 검색 문단 수 (grade_docs를 통과한 것)
# 영향 질문의 주제 문단 수: 문단이 많으면 답이 문서 내용 쪽으로 끌려가 팀 판정을 놓쳤다 (26.12.18)
IMPACT_PASSAGES = 3
DOC_QA_EFFORT = "low"  # 문서 간 값 불일치를 찾으려면 약간의 추론이 필요하다
TOOL_EFFORT = "none"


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


def _passage_materials(
    state: ChatState, start: int, limit: int = MATERIAL_PASSAGES
) -> tuple[list[dict], list[Source]]:
    hits = unique_hits(state.get("hits", []), limit)
    sources = [_hit_source(hit) for hit in hits]
    materials = [
        {"n": n, **source,
         "content": (f"소유 팀: {hit['owner_team']}\n" if hit.get("owner_team") else "") + hit["text"]}
        for n, (hit, source) in enumerate(zip(hits, sources, strict=True), start)
    ]
    return materials, sources


def build_materials(state: ChatState) -> tuple[list[dict], list[Source], str]:
    """LLM 근거(번호 n = 출처 순서), 출처, 공통 근거(검증 때 모든 출처와 함께 대조하는 글).
    도구 질문에 내용 질문이 섞였으면(doc_query) 도구 결과 뒤에 검색 문단을 이어 붙인다."""
    if state.get("intent") == "doc_qa":
        materials, sources = _passage_materials(state, 1)
        return materials, sources, ""
    if state.get("hypothetical"):
        return _hypothetical_materials(state)
    result = state.get("tool_result") or {}
    sources = list(result.get("sources", []))
    materials = [
        {
            "n": n,
            **source,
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
        limit = IMPACT_PASSAGES if state.get("intent") == "impact" else MATERIAL_PASSAGES
        passages, passage_sources = _passage_materials(state, len(materials) + 1, limit)
        materials += passages
        sources += passage_sources
    return materials, sources, result.get("text", "")  # 도구 문장: 건수·기간 등


TEAMS_SOURCE: Source = {"doc": "프로젝트 팀 구성", "version": "", "section": "팀별 담당 업무"}


def _hypothetical_materials(state: ChatState) -> tuple[list[dict], list[Source], str]:
    """가정형: 문서 문단(첫 줄에 소유 팀) + 마지막에 프로젝트 팀 담당 업무."""
    hits = unique_hits(state.get("hits", []), HYPOTHETICAL_MAX_DOCS)
    sources = [_hit_source(hit) for hit in hits]
    materials = [
        {"n": n, **source, "content": f"소유 팀: {hit.get('owner_team') or '없음'}\n{hit['text']}"}
        for n, (hit, source) in enumerate(zip(hits, sources, strict=True), 1)
    ]
    teams = state.get("project_teams", [])
    team_text = "\n".join(
        f"{team['name']}: {team['description']} (키워드: {', '.join(team['keywords'])})" for team in teams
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
    return f"{answer}\n{HIDDEN_NOTE.format(count=count)}" if state.get("hypothetical") and count else answer


def renumber(
    answer: str, sources: list[Source], materials: list[dict]
) -> tuple[str, list[Source], list[str]]:
    """인용된 출처만 남기고 [1]부터 다시 매긴다. 범위 밖 번호가 있으면 그대로 둔다 (검증에서 걸린다)."""
    numbers = [int(n) for n in _CITATION.findall(answer)]
    if not numbers or not all(1 <= n <= len(sources) for n in numbers):
        return answer, sources, [_material_text(m) for m in materials]
    order = list(dict.fromkeys(numbers))
    new_number = {old: new for new, old in enumerate(order, 1)}
    answer = _CITATION.sub(lambda m: f"[{new_number[int(m.group(1))]}]", answer)
    return (
        answer,
        [sources[n - 1] for n in order],
        [_material_text(materials[n - 1]) for n in order],
    )


def _material_text(material: dict) -> str:
    return " ".join(
        str(material.get(key, "")) for key in ("doc", "version", "section", "content")
    )


async def generate(state: ChatState) -> dict:
    """근거로 LLM이 답한다. 결과 없음(도구)은 LLM 없이 도구 문장 그대로."""
    attempts = state.get("generate_attempts", 0) + 1
    result = state.get("tool_result") or {}
    hypothetical = bool(state.get("hypothetical"))
    if hypothetical and not state.get("hits"):
        return {
            "answer": hypothetical_empty_answer(state),
            "sources": [],
            "evidence": [],
            "generate_attempts": attempts,
            "answer_source": "rule",
        }
    has_passages = bool(
        (state.get("doc_query") or state.get("topic_passages") or hypothetical) and state.get("hits")
    )
    if state.get("intent") != "doc_qa" and result.get("empty") and not has_passages:
        return {
            "answer": result.get("text", ""),
            "sources": [],
            "evidence": [],
            "generate_attempts": attempts,
            "answer_source": "rule",
        }

    materials, sources, common = build_materials(state)
    # 판정 문장(코드)은 최종 답 맨 앞에 붙는다 (화면에는 검증이 끝난 최종 답만 보낸다)
    lead = None if hypothetical else result.get("lead")
    output = await llm.answer(
        asked(state),
        materials,
        feedback=state.get("feedback", []),
        effort=DOC_QA_EFFORT if state.get("intent") == "doc_qa" or has_passages else TOOL_EFFORT,
        **({"mode": "hypothetical_impact"} if hypothetical else {}),
        **({"lead": lead} if lead else {}),
    )
    base = {
        "generate_attempts": attempts,
        "answer_source": "llm",
        "common_evidence": common,
    }
    if output is None:
        return {**base, "llm_failed": True, "answer": "", "sources": []}
    if output.insufficient or not output.answer.strip():
        return {**base, "insufficient": True, "answer": "", "sources": []}
    answer, cited, evidence = renumber(output.answer.strip(), sources, materials)
    body = without_lead(lead, answer)
    framed = with_hypothetical_frame(body) if hypothetical else with_lead(lead, answer)
    # answer_body: LLM이 쓴 부분만. 코드가 붙인 문장(판정·가정형 안내·볼 수 없는 문서 수)은 근거 검증에 넘기지 않는다
    return {**base, "answer": with_hidden_note(state, framed), "answer_body": body, "sources": cited,
            "evidence": evidence}


HYPOTHETICAL_INTRO = (
    "실제 변경 전이라 판정 기록은 없어요. 지금 문서에서 이 항목을 쓰는 곳과 그 문서의 소유 팀 기준으로 추정한 영향 후보예요."
)
HYPOTHETICAL_OUTRO = "실제로 변경을 올리면 AI가 영향 팀을 판정해 알림을 보내요."


def with_hypothetical_frame(body: str) -> str:
    """가정형 답: 추정이라는 안내(앞)와 실제 판정 안내(뒤)는 코드가 붙인다. LLM은 문서에 적힌 사실만 쓴다."""
    return f"{HYPOTHETICAL_INTRO}\n{body}\n{HYPOTHETICAL_OUTRO}"


def _lead_pattern(lead: str) -> re.Pattern[str]:
    """판정 문장을 찾는 규칙. LLM이 띄어쓰기나 따옴표 모양('결제' → ‘결제’)을 바꿔 써도 같은 문장으로 본다."""
    return re.compile(r"\s*".join("['‘’]" if char in "'‘’" else re.escape(char) for char in lead if not char.isspace()))


def without_lead(lead: str | None, answer: str) -> str:
    """LLM이 판정 문장을 그대로 다시 썼으면 그 부분을 뺀 본문."""
    return _lead_pattern(lead).sub("", answer, count=1).strip() if lead else answer


def with_lead(lead: str | None, answer: str) -> str:
    """판정 문장(코드)을 답 첫 문장으로 고정한다. LLM이 같은 문장을 이미 썼으면 다시 붙이지 않는다."""
    if not lead:
        return answer
    if _lead_pattern(lead).search(answer):
        return answer
    return f"{lead} {answer}"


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
    body = _CITATION.sub(" ", answer)
    normalized = _normalize(evidence)
    missing: list[str] = []
    for pattern in (_ID, _VERSION):
        for token in pattern.findall(body):
            if token not in evidence and token not in missing:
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
    numbers = [int(n) for n in _CITATION.findall(answer)]
    return bool(numbers) and all(1 <= n <= source_count for n in numbers)


async def verify_answer(state: ChatState) -> dict:
    """출처 번호와 값을 대조한 뒤, 인용이 답변의 의미를 뒷받침하는지 검사한다."""
    if state.get("llm_failed") or state.get("insufficient"):
        return {"verified": False}
    sources = state.get("sources", [])
    answer = state.get("answer", "")
    tool_result = state.get("tool_result") or {}
    if (tool_result.get("empty") or state.get("hypothetical")) and not sources:
        # "알림이 없습니다"처럼 결과가 없다는 답은 출처 없이 낸다. 번호를 지어내면 안 된다
        return {"verified": bool(answer) and not _CITATION.search(answer)}
    if not citations_valid(answer, len(sources)):
        return {
            "verified": False,
            "feedback": ["출처 번호 [n]이 없거나 materials에 없는 번호를 썼습니다."],
        }
    # 질문은 사용자가 직접 입력한 것만 근거로 인정한다 (독립 질문에 들어간 앞 답의 값은 이번 근거에 있어야 한다)
    cited_evidence = state.get("evidence", [])
    common_evidence = state.get("common_evidence", "")
    # 의미 대조는 LLM이 쓴 부분만 (판정 문장·가정형 안내는 코드가 도구 결과·고정 문구로 만든 것)
    body = state.get("answer_body") or answer
    evidence = " ".join(
        [
            *cited_evidence,
            state["question"],
            common_evidence,
        ]
    )
    missing = unsupported_values(answer, evidence)
    if missing:
        return {
            "verified": False,
            "feedback": [f"근거에 없는 값: {', '.join(missing)}"],
        }
    supported = await llm.check_grounding(body, cited_evidence, common_evidence)
    if supported is None:
        return {"verified": False, "llm_failed": True}
    if not supported:
        return {
            "verified": False,
            "feedback": ["인용한 근거가 뒷받침하는 사실만 답변하세요. 조건과 부정 표현을 확인하세요."],
        }
    return {"verified": True, "feedback": []}


async def _preparing_documents(runtime: Runtime[ChatContext]) -> list[str]:
    """사용자가 볼 수 있는 HEAD 중 검색 준비(임베딩)가 끝나지 않은 문서 이름. 상태 기록이 없는 예전 문서는 준비된 것으로 본다."""
    async with SessionLocal() as db:
        user = await user_repo.get_active_user_by_id(db, runtime.context.user_id)
        if user is None:
            return []
        heads = await doc_repo.list_head_documents(db, user, runtime.context.project_id)
    return [
        version.name
        for _, version, *_ in heads
        if ((version.analysis_metadata or {}).get("embedding") or {}).get("status") in NOT_SEARCHABLE_STATUSES
    ]


async def _no_evidence_answer(state: ChatState, runtime: Runtime[ChatContext]) -> str:
    """근거를 찾지 못했을 때의 문구. 준비 중인 문서가 있으면 알린다 (질문이 이름으로 가리킨 문서가 있으면 그 문서만)."""
    preparing = await _preparing_documents(runtime)
    if not preparing:
        return FALLBACK_ANSWER
    names = match_names(asked(state), preparing) or preparing
    documents = ", ".join(names[:MAX_PREPARING_NAMES])
    if len(names) > MAX_PREPARING_NAMES:
        documents += f" 외 {len(names) - MAX_PREPARING_NAMES}건"
    return PREPARING_ANSWER.format(documents=documents)


async def rule_answer(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """LLM이 없거나 답을 검증하지 못했을 때: 원문 문단·도구 문장 (출처가 확실한 답).
    문서 질문은 CONFIDENT_SCORE 이상인 문단만 보여 준다. 없으면 답하지 않는다."""
    if state.get("intent") == "doc_qa":
        confident = [
            hit
            for hit in state.get("hits", [])
            if hit.get("rerank_score", 0) >= CONFIDENT_SCORE
        ]
        if not confident:
            return {"answer": await _no_evidence_answer(state, runtime), "sources": [], "answer_source": "rule"}
        answer, sources = passages_answer(confident)
    elif state.get("hypothetical"):
        answer, sources = hypothetical_rule_answer(state)
    else:
        result = state.get("tool_result") or {"text": "", "sources": []}
        answer, sources = result["text"], list(result["sources"])
    return {"answer": answer, "sources": sources, "answer_source": "rule"}


def hypothetical_rule_answer(state: ChatState) -> tuple[str, list[Source]]:
    """가정형인데 LLM 답을 쓰지 못했을 때: 항목을 쓰는 문서와 소유 팀 목록 (팀 판단은 하지 않는다)."""
    hits = unique_hits(state.get("hits", []), HYPOTHETICAL_MAX_DOCS)
    if not hits:
        return hypothetical_empty_answer(state), []
    lines = ["실제 변경 전이라 판정 기록은 없어요. 지금 문서에서 질문한 항목과 관련된 곳과 그 문서의 소유 팀이에요."]
    sources: list[Source] = []
    for number, hit in enumerate(hits, 1):
        source = _hit_source(hit)
        section = f" {source['section']}" if source["section"] else ""
        lines.append(f"{number}. {hit.get('owner_team') or '소유 팀 없음'} — {source['doc']}{section} [{number}]")
        sources.append(source)
    return with_hidden_note(state, "\n".join(lines)), sources


async def out_of_scope(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """인사면 인사, 범위 밖 질문이면 안내, 근거가 부족하면 답하지 않는다는 문구. LLM 없이 고정 문구."""
    if state.get("clarify"):
        return {"answer": CLARIFY_ANSWER, "sources": []}
    answer = {"greeting": GREETING_ANSWER, "out_of_scope": OUT_OF_SCOPE_ANSWER}.get(state.get("intent"))
    if answer is None:
        answer = await _no_evidence_answer(state, runtime)
    return {"answer": answer, "sources": []}
