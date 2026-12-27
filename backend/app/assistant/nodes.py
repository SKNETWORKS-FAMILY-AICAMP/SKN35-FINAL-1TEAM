from __future__ import annotations

import logging
import re

from langgraph.runtime import Runtime

from app.assistant import llm
from app.assistant.answer_post import (
    CITATION,
    build_materials,
    citations_valid,
    hit_source,
    hypothetical_empty_answer,
    hypothetical_rule_answer,
    passages_answer,
    renumber,
    screen_condition,
    unsupported_values,
    with_guides,
    with_hidden_note,
    with_hypothetical_frame,
    with_lead,
    with_missing_teams,
    with_notes,
    with_owner_teams,
    without_lead,
    without_yes,
)
from app.assistant.passages import (
    approved_already,
)
from app.assistant.retrieval_extra import (
    HYPOTHETICAL_MAX_DOCS,
    IMPACT_PASSAGES,
    best_per_document,
    changed_hits,
    column_hits,
    hypothetical_retrieve,
    is_candidate,
    lookup_hits,
    same_line_hits,
    section_label,
    team_passages,
    unique_hits,
)
from app.assistant.routing import (
    HYPOTHETICAL,
    OUR_TEAM,
    asked,
    asks_approved_documents,
    asks_changes_and_impact,
    asks_owner,
    document_core_name,
    history_for_prompt,
    is_hypothetical,
    needs_clarification,
    rule_intent,
    rule_todo_kind,
    search_question,
    stub_tool_args,
)
from app.assistant.search import (
    FINAL_LIMIT,
    gather_candidates,
    rerank,
    search_documents,
)
from app.assistant.state import ChatContext, ChatState
from app.assistant.tools import TOOLS, ToolArgs, queries
from app.assistant.tools.base import (
    TOPIC_SCAN,
)
from app.assistant.tools.find_head import (
    asks_for_list,
    match_names,
    mentions_kind,
    named_document,
    names_with_kind,
    restricted_notice,
)
from app.assistant.tools.impact import asks_which_team
from app.assistant.tools.reflection import (
    asks_reflection,
    asks_which_correct,
    correct_topic,
)
from app.assistant.tools.sql import asks_sql
from app.assistant.tools.team_lead import asks_team_lead
from app.core.exceptions import ForbiddenError
from app.db.session import SessionLocal
from app.documents import repository as doc_repo
from app.organizations import repository as user_repo
from app.projects import repository as project_repo

logger = logging.getLogger(__name__)

FALLBACK_ANSWER = (
    "HEAD 문서에서 근거를 찾지 못했습니다. 승인된 문서에 없는 내용은 답하지 않습니다. "
    "질문을 문서명이나 요구사항 ID와 함께 다시 적어주세요."
)
# 승인 직후: HEAD는 바로 바뀌지만 검색용 임베딩은 워커가 나중에 끝낸다. 그 사이에는 "없다"고 단정하지 않는다
PREPARING_ANSWER = (
    "검색할 수 있는 HEAD 문서에서는 근거를 찾지 못했습니다. 다만 최근 승인된 문서({documents})는 아직 검색 준비가 "
    "끝나지 않아 확인하지 못했어요. 잠시 후 다시 물어봐 주세요. 같은 안내가 계속 나오면 관리자에게 알려 주세요."
)
NOT_SEARCHABLE_STATUSES = (
    "PENDING",
    "RUNNING",
    "FAILED",
)  # core.document_workflow.with_embedding_status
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


async def load_context(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """요청한 사용자가 이 프로젝트 멤버인지 DB로 확인하고, 사용자의 팀을 상태에 둔다."""
    async with SessionLocal() as db:
        member = await project_repo.get_project_member(
            db, runtime.context.project_id, runtime.context.user_id
        )
    if member is None:
        raise ForbiddenError("프로젝트 멤버만 챗봇을 사용할 수 있습니다.")
    return {"team_id": member.project_team_id}


async def _is_already_approved(
    state: ChatState,
    runtime: Runtime[ChatContext],
    question: str,
    terms: list[str] | None,
) -> bool:
    """ "~로 바뀌면"이라고 물었지만 이미 승인된 변경인지. 그러면 추정하지 않고 승인 기록으로 답한다."""
    if not terms:
        return False
    async with SessionLocal() as db:
        user = await user_repo.get_active_user_by_id(db, runtime.context.user_id)
        if user is None:
            return False
        rows, _ = await queries.list_approved_changes(
            db,
            user,
            runtime.context.project_id,
            state.get("team_id"),
            since=None,
            until=None,
            document_name=None,
            limit=TOPIC_SCAN,
        )
    return approved_already(
        question, terms, [line for row in rows for line in row[1].summary or [] if line]
    )


async def _head_document_names(runtime: Runtime[ChatContext]) -> list[str]:
    """사용자가 볼 수 있는 HEAD 문서의 핵심 이름 (LLM 입력·문서 이름 검증용)."""
    async with SessionLocal() as db:
        user = await user_repo.get_active_user_by_id(db, runtime.context.user_id)
        if user is None:
            raise ForbiddenError("사용자를 찾을 수 없습니다.")
        heads = await doc_repo.list_head_documents(db, user, runtime.context.project_id)
    return sorted({document_core_name(version.name) for _, version, *_ in heads})


async def _restricted_document(
    state: ChatState, runtime: Runtime[ChatContext], question: str, documents: list[str]
) -> str | None:
    """내용 질문이 볼 수 없는 '팀 내부' 문서를 이름으로 가리키면 볼 수 없다는 안내.
    답변 LLM에 맡기면 다른 문서의 값을 그 문서의 내용처럼 답할 때가 있다. 볼 수 있는 문서도 함께 가리키면 평소대로 답한다."""
    if not mentions_kind(question) or any(
        names_with_kind(question, name) for name in documents
    ):
        return None
    async with SessionLocal() as db:
        hidden = await queries.hidden_heads(
            db, runtime.context.project_id, state.get("team_id")
        )
    teams = [team for name, team in hidden if names_with_kind(question, name)]
    return restricted_notice(teams[0]) if teams else None


async def _is_team_lead_question(question: str, runtime: Runtime[ChatContext]) -> bool:
    if not re.search(r"리더|팀장|매니저|피엘|피엠|PL|PM", question, re.IGNORECASE):
        return False
    async with SessionLocal() as db:
        teams = await queries.all_team_names(db, runtime.context.project_id)
    return asks_team_lead(question, list(teams.values()))


async def route_intent(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """LLM이 의도와 조회 조건을 고른다. 키가 없거나 실패하면 키워드 규칙.
    앞 대화가 없으면 Decisions API를 먼저 써 본다 (빠르다). 확신이 없으면 기존 분류(구조화 출력)로 넘긴다."""
    question = state["question"]
    documents = await _head_document_names(runtime)
    if await _is_team_lead_question(question, runtime):  # 표현이 분명해 분류 LLM을 부르지 않는다
        return {
            "intent": "team_lead",
            "tool_args": {},
            "intent_source": "rule",
            "head_documents": documents,
            "standalone_question": question,
            "doc_query": None,
        }
    history = history_for_prompt(state.get("history", []))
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
    if history and args.get("document_name") and not named_document(standalone, [args["document_name"]]):
        # 앞 답의 출처 문서를 조회 조건으로 고르면 "그거 언제 바뀌었어?"가 그 문서의 변경만 찾다 없다고 답한다
        del args["document_name"]
    clarify = needs_clarification(route.intent, args, question, bool(history))
    intent = route.intent
    if intent == "my_todo" and asks_approved_documents(question):
        # 앞에서 내 할 일을 물었으면 분류기가 가끔 이어지는 질문으로 본다. 사용자가 쓴 질문으로 바로잡는다
        intent = "change_history"
        standalone = question
        args = {
            **stub_tool_args(question),
            **{key: value for key, value in args.items() if key != "todo_kind"},
        }
        args.pop("todo_kind", None)
    if intent == "my_todo":
        kind = rule_todo_kind(standalone)
        # "응답한"은 표현이 분명해 LLM보다 먼저 본다
        args["todo_kind"] = (
            kind if kind == "responded" else args.get("todo_kind") or kind
        )
    hypothetical = (
        intent == "impact"
        and bool(HYPOTHETICAL.search(standalone))
        and (route.hypothetical or is_hypothetical(standalone))
    )
    if hypothetical and await _is_already_approved(
        state, runtime, f"{standalone}\n{question}", args.get("topic_terms")
    ):
        hypothetical = False
    if (
        intent in ("change_history", "impact")
        and not hypothetical
        and asks_changes_and_impact(standalone)
    ):
        # 의도를 하나만 고르면 다른 요청이 빠진다: 영향 도구가 변경 내용까지 함께 답한다
        intent = "impact"
        args["with_changes"] = True
    doc_query = route.doc_query
    if not hypothetical and not clarify:
        # 분류기에 없는 의도: 문서 내용이나 범위 밖으로 가면 답하지 못한다
        if intent in ("doc_qa", "out_of_scope") and asks_sql(f"{standalone}\n{question}"):
            intent, doc_query = "sql", None
        elif intent in ("doc_qa", "impact", "change_history") and asks_reflection(f"{standalone}\n{question}"):
            intent = "reflection"
            doc_query = doc_query if route.intent != "doc_qa" else None
        elif intent in ("doc_qa", "change_history") and asks_which_correct(question) and (
                topic := args.get("topic_terms") or correct_topic(question)):
            # 문서끼리 값이 다를 때 어느 값이 맞는지: 승인된 최신 변경이 기준이고, 다른 값은 반영 안 된 옛 값이다
            intent, doc_query = "reflection", None
            args["topic_terms"] = topic
        elif standalone != question and await _is_team_lead_question(standalone, runtime):  # "그럼 QA는?"
            intent, doc_query = "team_lead", None
        elif intent == "impact" and asks_owner(question):  # 영향 판정 목록이 앞에 붙어 소유 팀 답이 묻힌다
            intent, doc_query = "doc_qa", None
    return {
        "restricted": await _restricted_document(state, runtime, standalone, documents)
        if intent == "doc_qa"
        else None,
        "intent": intent,
        "tool_args": args,
        "intent_source": source,
        "head_documents": documents,
        "standalone_question": standalone,
        "doc_query": doc_query,
        # 조건 표현(~하면·바뀌면)이 있어야 가정형이다. LLM이 놓쳐도 표현이 분명하면 가정형으로 본다
        # ("비밀번호 10자 변경 우리 팀도 작업해야 돼?"는 이미 승인된 변경이라 가정형이 아니다)
        "hypothetical": hypothetical,
        "clarify": clarify,
    }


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
TOPIC_PER_QUERY = (
    10  # 변경 이력·영향의 주제 문단: 후보 수 (일반 문서 질문 retrieve()는 20개)
)
TEAM_PASSAGES = 2  # 승인된 변경의 영향: 대상 팀 문서에서 항목·값이 적힌 문단 수
ASSIGNED_PASSAGES = 1  # 다른 팀 문서지만 대상 팀이 담당 개발팀으로 적힌 문단 수 (요구사항의 관련 화면 등)


async def retrieve(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """RAG 담당 retrieve()로 HEAD 문서 검색 (질문 나누기·하이브리드 검색·재랭킹). 권한은 검색 쿼리에서 거른다."""
    async with SessionLocal() as db:
        user = await user_repo.get_active_user_by_id(db, runtime.context.user_id)
        if user is None:
            raise ForbiddenError("사용자를 찾을 수 없습니다.")
    asker_team = None
    if state.get("hypothetical"):
        return await hypothetical_retrieve(state, runtime, user)
    if state.get("topic_passages"):
        # 변경 이력·영향의 주제 문단: 보조 근거라 후보를 줄이고 질문 나누기 없이 찾는다 (재랭킹 1번)
        pool = await gather_candidates(
            user,
            runtime.context.project_id,
            [state["search_query"]],
            per_query=TOPIC_PER_QUERY,
        )
        async with SessionLocal() as db:
            team_pool = await team_passages(
                state, db, user, runtime.context.project_id
            )
            connected = await changed_hits(state, db, user, runtime.context.project_id)
        pool = list({hit["chunk_id"]: hit for hit in [*pool, *team_pool]}.values())
        ranked = await rerank(state["search_query"], pool)
        # 대상 팀 문서의 문단을 앞에 둔다: 다른 문서가 점수로 밀어내면 고칠 위치를 답하지 못한다
        literal = sorted(
            (hit for hit in ranked if hit.get("literal")),
            key=lambda hit: hit["literal"],
            reverse=True,
        )
        team_hits = [hit for hit in literal if not hit.get("assigned")][
            :TEAM_PASSAGES
        ] + [hit for hit in literal if hit.get("assigned")][:ASSIGNED_PASSAGES]
        hits = (team_hits + [hit for hit in ranked if not hit.get("literal")])[
            :FINAL_LIMIT
        ]
        if connected:  # 뒤에 붙이면 문단 수 상한에 잘린다
            hits = hits[:IMPACT_PASSAGES] + connected
    else:
        hits = await search_documents(
            user,
            runtime.context.project_id,
            state["search_query"],
            rewritten=state.get("retrieve_attempts", 1) > 1,
        )
        if state.get("intent") == "doc_qa":
            columns = await column_hits(state, user, runtime.context.project_id, hits)
            if any(is_candidate(hit) for hit in hits):
                hits = hits + await same_line_hits(
                    state, user, runtime.context.project_id, hits + columns
                )
            hits = hits + columns
            extra = await lookup_hits(state, user, runtime.context.project_id)
            if extra:  # 앞에 둔다: 뒤에 두면 근거 수 상한에 잘린다
                known = {hit["chunk_id"] for hit in extra}
                hits = extra + [hit for hit in hits if hit.get("chunk_id") not in known]
            if OUR_TEAM.search(asked(state)):
                async with SessionLocal() as db:
                    asker_team = (
                        await queries.all_team_names(db, runtime.context.project_id)
                    ).get(state.get("team_id"))
                    owners = await queries.head_owner_teams(
                        db,
                        user,
                        runtime.context.project_id,
                        state.get("team_id"),
                        [hit["version_id"] for hit in hits if hit.get("version_id")],
                    )
                hits = [
                    {**hit, "owner_team": owners.get(hit.get("version_id"))}
                    for hit in hits
                ]
    if state.get("topic_passages") and hits:
        # 변경 이력·영향의 문서 근거: 문단마다 소유 팀 (어느 팀이 어디를 고치는지)
        async with SessionLocal() as db:
            owners = await queries.head_owner_teams(
                db,
                user,
                runtime.context.project_id,
                state.get("team_id"),
                [hit["version_id"] for hit in hits if hit.get("version_id")],
            )
            pending = await queries.pending_document_ids(db, runtime.context.project_id)
        hits = [
            {
                **hit,
                "owner_team": owners.get(hit.get("version_id")),
                "pending": hit.get("document_id") in pending,
            }
            for hit in hits
        ]
    previous_results = [
        {"doc": hit["document_name"], "section": section_label(hit.get("heading"))}
        for hit in hits[:PREVIOUS_RESULTS]
    ]
    return {
        "hits": hits,
        "previous_results": previous_results,
        "asker_team": asker_team,
    }
CONFIDENT_SCORE = 0.0


async def grade_docs(state: ChatState) -> dict:
    """재랭커 점수로 후보 문단을 남긴다. 후보가 없으면 재검색 또는 거절."""
    candidates = [hit for hit in state.get("hits", []) if is_candidate(hit)]
    return {"hits": candidates, "grounded": bool(candidates)}


async def _mentioned_document(db, user, project_id: int, question: str) -> str | None:
    """질문이 이름으로 가리키는 HEAD 문서 (LLM이 문서를 고르지 못했을 때). 이름 일부만 말해도 찾는다."""
    names = {
        document_core_name(version.name)
        for _, version, *_ in await doc_repo.list_head_documents(db, user, project_id)
    }
    return named_document(question, sorted(names))


TOPIC_PASSAGE_INTENTS = (
    "change_history",
    "impact",
)  # 주제어가 있으면 문서 문단도 근거로 붙이는 의도
HEAD_CANDIDATES = 3  # 최신본: 내용으로 찾은 후보 문서 수
HEAD_CANDIDATE_GAP = (
    2.0  # 최신본: 1위 문서와 재랭커 점수 차가 이보다 크면 후보에서 뺀다
)


async def head_candidates(user, project_id: int, terms: list[str]) -> list[str]:
    """최신본을 내용(ID·화면·기능)으로 가리킬 때: 그 말로 문서를 검색해 관련 문서 이름 (점수 순, 최대 3개)."""
    hits = best_per_document(
        [await search_documents(user, project_id, " ".join(terms))], HEAD_CANDIDATES
    )
    if not hits:
        return []
    top = hits[0].get("rerank_score", 0)
    return [
        hit["document_name"]
        for hit in hits
        if top - hit.get("rerank_score", 0) <= HEAD_CANDIDATE_GAP
    ]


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
        if state["intent"] in ("impact", "my_todo", "change_history", "reflection", "sql", "team_lead"):
            args.question = asked(
                state
            )  # 질문에 나온 팀("회원·상품팀 영향 있어?")을 판정 기준으로 쓴다
            args.typed_question = state["question"]
        if state["intent"] == "find_head":
            args.question = asked(state)
            if args.document_name is None and args.team != "mine":
                visible = [
                    version.name
                    for _, version, *_ in await doc_repo.list_head_documents(
                        db, user, context.project_id
                    )
                ]
                if args.topic_terms:
                    args.document_candidates = await head_candidates(
                        user, context.project_id, args.topic_terms
                    )
                elif (
                    not args.list_all
                    and not match_names(args.question, visible)
                    # 낱말 규칙은 분류 LLM을 쓰지 못했을 때만. LLM이 분류했으면 list_all을 따른다
                    and not (state.get("intent_source") == "rule" and asks_for_list(args.question))
                ):
                    # 이름도 주제어도 없지만 특정 문서를 찾는 질문 ("결제 승인 API 명세 최신본"): 질문으로 검색한다
                    args.document_candidates = await head_candidates(
                        user, context.project_id, [args.question]
                    )
        result = await TOOLS[state["intent"]](
            db, user, context.project_id, state.get("team_id"), args
        )
    topic = state["intent"] in TOPIC_PASSAGE_INTENTS and bool(args.topic_terms)
    if state["intent"] == "impact" and result.lead and asks_which_team(args.question):
        topic = False  # 대상 팀은 알림 기록으로 답한다. 일정표의 작업 담당 같은 문단이 섞이면 그 팀이라고 답했다
    return {"tool_result": result.model_dump(mode="json"), "topic_passages": topic}
# 도구 문장만 답으로 낼 때 섞여 있던 문서 내용 질문(doc_query)이 빠졌을 수 있음을 알린다.
# 도구 문장이 이미 답한 경우도 있어 '확인하지 못했다'고 단정하지 않는다
DOC_PART_UNANSWERED = "위는 조회한 기록이에요. 함께 물으신 내용 중 빠진 것이 있으면 그 부분만 따로 다시 물어봐 주세요."


def _tool_text(state: ChatState, text: str) -> str:
    return f"{text}\n{DOC_PART_UNANSWERED}" if state.get("doc_query") else text


DOC_QA_EFFORT = "low"  # 문서 간 값 불일치를 찾으려면 약간의 추론이 필요하다
TOOL_EFFORT = "none"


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
    if result.get("final") and not state.get("doc_query"):
        return {
            "answer": result["text"],
            "sources": result["sources"],
            "evidence": [],
            "generate_attempts": attempts,
            "answer_source": "rule",
        }
    has_passages = bool(
        (state.get("doc_query") or state.get("topic_passages") or hypothetical)
        and state.get("hits")
    )
    if state.get("intent") != "doc_qa" and result.get("empty") and not has_passages:
        return {
            "answer": _tool_text(state, result.get("text", "")),
            "sources": [],
            "evidence": [],
            "generate_attempts": attempts,
            "answer_source": "rule",
        }

    materials, sources, common = build_materials(state)
    asker_team = state.get("asker_team")
    if asker_team:
        common = (
            f"{common}\n질문한 사람의 팀(우리 팀): {asker_team}".strip()
        )  # 근거 검증도 "우리 팀"이 어디인지 알아야 한다
    # 판정 문장(코드)은 최종 답 맨 앞에 붙는다 (화면에는 검증이 끝난 최종 답만 보낸다)
    lead = None if hypothetical else result.get("lead")
    output = await llm.answer(
        asked(state),
        materials,
        feedback=state.get("feedback", []),
        effort=DOC_QA_EFFORT
        if state.get("intent") == "doc_qa" or has_passages
        else TOOL_EFFORT,
        **({"mode": "hypothetical_impact"} if hypothetical else {}),
        **({"lead": lead} if lead else {}),
        **({"with_conditions": True} if state.get("intent") == "doc_qa" else {}),
        **({"asker_team": asker_team} if asker_team else {}),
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
    written = output.answer.strip()
    if hypothetical:
        written = with_owner_teams(
            written,
            unique_hits(state["hits"], HYPOTHETICAL_MAX_DOCS),
            [team["name"] for team in state.get("project_teams", [])],
        )
    if hypothetical and asks_which_team(asked(state)):
        written = with_missing_teams(without_yes(written, [team["name"] for team in state.get("project_teams", [])]), state)
    written = with_guides(written, materials, with_owner=hypothetical)
    written = with_notes(written, result.get("notes") or [])
    answer, cited, evidence = renumber(written, sources, materials)
    body = without_lead(lead, answer)
    framed = (
        with_hypothetical_frame(
            body, state.get("unmatched_team"), screen_condition(state)
        )
        if hypothetical
        else with_lead(lead, answer)
    )
    # answer_body: LLM이 쓴 부분만. 코드가 붙인 문장(판정·가정형 안내·볼 수 없는 문서 수)은 근거 검증에 넘기지 않는다
    return {
        **base,
        "answer": with_hidden_note(state, framed),
        "answer_body": body,
        "sources": cited,
        "evidence": evidence,
    }


async def verify_answer(state: ChatState) -> dict:
    """출처 번호와 값을 대조한 뒤, 인용이 답변의 의미를 뒷받침하는지 검사한다."""
    if state.get("llm_failed") or state.get("insufficient"):
        return {"verified": False}
    sources = state.get("sources", [])
    answer = state.get("answer", "")
    tool_result = state.get("tool_result") or {}
    if tool_result.get("final") and state.get("answer_source") == "rule":
        return {"verified": True, "feedback": []}  # 코드가 조회한 기록으로 만든 답
    if (tool_result.get("empty") or state.get("hypothetical")) and not sources:
        # "알림이 없습니다"처럼 결과가 없다는 답은 출처 없이 낸다. 번호를 지어내면 안 된다
        return {"verified": bool(answer) and not CITATION.search(answer)}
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
            "feedback": [
                "인용한 근거가 뒷받침하는 사실만 답변하세요. 조건과 부정 표현을 확인하세요."
            ],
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
        if ((version.analysis_metadata or {}).get("embedding") or {}).get("status")
        in NOT_SEARCHABLE_STATUSES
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
            # 글자·컬럼 이름으로 더한 문단은 점수가 없다: 관련 있는지 LLM이 보지 않았으므로 원문으로 보여 주지 않는다
            if "rerank_score" in hit and hit["rerank_score"] >= CONFIDENT_SCORE
        ]
        if not confident:
            return {
                "answer": await _no_evidence_answer(state, runtime),
                "sources": [],
                "answer_source": "rule",
            }
        answer, sources = passages_answer(confident)
    elif state.get("hypothetical"):
        answer, sources = hypothetical_rule_answer(state)
    else:
        result = state.get("tool_result") or {"text": "", "sources": []}
        answer, sources = result["text"], list(result["sources"])
        if state.get("intent") == "impact":  # 기록만 나열하면 함께 확인할 곳이 빠진다
            for hit in state.get("hits", []):
                if hit.get("guide"):
                    sources.append(hit_source(hit))
                    answer += f"\n{hit['guide']} [{len(sources)}]"
        answer = _tool_text(state, answer)
    return {"answer": answer, "sources": sources, "answer_source": "rule"}


async def out_of_scope(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """인사면 인사, 범위 밖 질문이면 안내, 근거가 부족하면 답하지 않는다는 문구. LLM 없이 고정 문구."""
    if state.get("clarify"):
        return {"answer": CLARIFY_ANSWER, "sources": []}
    if state.get("restricted"):
        return {"answer": state["restricted"], "sources": []}
    answer = {"greeting": GREETING_ANSWER, "out_of_scope": OUT_OF_SCOPE_ANSWER}.get(
        state.get("intent")
    )
    if answer is None:
        answer = await _no_evidence_answer(state, runtime)
    return {"answer": answer, "sources": []}
