from __future__ import annotations

import json
import re

from langgraph.runtime import Runtime

from app.assistant import llm
from app.assistant.schemas import HISTORY_PROMPT_ANSWER_CHARS
from app.assistant.search import search_documents
from app.assistant.state import ChatContext, ChatState, Intent, Source
from app.assistant.tools import TOOLS, ToolArgs
from app.core.exceptions import ForbiddenError
from app.db.session import SessionLocal
from app.documents import repository as doc_repo
from app.organizations import repository as user_repo
from app.projects import repository as project_repo

FALLBACK_ANSWER = (
    "HEAD 문서에서 근거를 찾지 못했습니다. 승인된 문서에 없는 내용은 답하지 않습니다. "
    "질문을 문서명이나 요구사항 ID와 함께 다시 적어주세요."
)
OUT_OF_SCOPE_ANSWER = (
    "프로젝트 문서에 관한 질문만 답할 수 있어요. "
    "문서 내용·변경 이력·변경 영향·내 할 일·최신본을 물어보세요."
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
    ("지난주", "last_week"),
    ("이번주", "this_week"),
    ("이번 주", "this_week"),
    ("오늘", "today"),
    ("최근", "recent"),
)


def stub_tool_args(question: str) -> dict:
    args: dict = {}
    for word, period in _STUB_PERIODS:
        if word in question:
            args["period"] = period
            break
    if "우리 팀" in question or "우리팀" in question:
        args["team"] = "mine"
    elif "전체" in question or "모든 팀" in question:
        args["team"] = "all"
    return args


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


async def _head_document_names(runtime: Runtime[ChatContext]) -> list[str]:
    """사용자가 볼 수 있는 HEAD 문서의 핵심 이름 (LLM 입력·문서 이름 검증용)."""
    async with SessionLocal() as db:
        user = await user_repo.get_active_user_by_id(db, runtime.context.user_id)
        if user is None:
            raise ForbiddenError("사용자를 찾을 수 없습니다.")
        heads = await doc_repo.list_head_documents(db, user, runtime.context.project_id)
    return sorted({document_core_name(version.name) for _, version, *_ in heads})


async def route_intent(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """LLM이 의도와 조회 조건을 고른다. 키가 없거나 실패하면 키워드 규칙."""
    question = state["question"]
    documents = await _head_document_names(runtime)
    route = await llm.classify(
        question, documents, _history_for_prompt(state.get("history", []))
    )
    if route is None:  # 키워드 규칙은 앞 대화를 쓰지 못한다: 질문 그대로
        return {
            "intent": rule_intent(question),
            "tool_args": stub_tool_args(question),
            "intent_source": "rule",
            "head_documents": documents,
            "standalone_question": question,
        }
    args = {
        key: value
        for key, value in route.model_dump(
            exclude={"intent", "standalone_question"}
        ).items()
        if value is not None
    }
    return {
        "intent": route.intent,
        "tool_args": args,
        "intent_source": "llm",
        "head_documents": documents,
        "standalone_question": route.standalone_question or question,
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
        return {**reset, "search_query": asked(state)}
    previous = state.get("search_query", asked(state))
    query = await llm.rewrite(
        asked(state),
        previous,
        state.get("previous_results", []),
        state.get("head_documents", []),
    )
    if query is None or query == previous:
        return {**reset, "rewrite_failed": True}
    return {**reset, "search_query": query}


PREVIOUS_RESULTS = 5  # 재작성 LLM에 넘기는 빗나간 결과 수


async def retrieve(state: ChatState, runtime: Runtime[ChatContext]) -> dict:
    """RAG 담당 retrieve()로 HEAD 문서 검색 (질문 나누기·하이브리드 검색·재랭킹). 권한은 검색 쿼리에서 거른다."""
    async with SessionLocal() as db:
        user = await user_repo.get_active_user_by_id(db, runtime.context.user_id)
        if user is None:
            raise ForbiddenError("사용자를 찾을 수 없습니다.")
    hits = await search_documents(
        user, runtime.context.project_id, state["search_query"],
        rewritten=state.get("retrieve_attempts", 1) > 1,
    )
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
        result = await TOOLS[state["intent"]](
            db, user, context.project_id, state.get("team_id"), args
        )
    return {"tool_result": result.model_dump(mode="json")}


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


def build_materials(state: ChatState) -> tuple[list[dict], list[Source], str]:
    """LLM 근거(번호 n = 출처 순서), 출처, 공통 근거(검증 때 모든 출처와 함께 대조하는 글)."""
    if state.get("intent") == "doc_qa":
        hits = unique_hits(state.get("hits", []), MATERIAL_PASSAGES)
        sources = [_hit_source(hit) for hit in hits]
        materials = [
            {"n": n, **source, "content": hit["text"]}
            for n, (hit, source) in enumerate(zip(hits, sources, strict=True), 1)
        ]
        return materials, sources, ""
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
    return materials, sources, result.get("text", "")  # 도구 문장: 건수·기간 등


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
    if state.get("intent") != "doc_qa" and result.get("empty"):
        return {
            "answer": result.get("text", ""),
            "sources": [],
            "evidence": [],
            "generate_attempts": attempts,
            "answer_source": "rule",
        }

    materials, sources, common = build_materials(state)
    output = await llm.answer(
        asked(state),
        materials,
        feedback=state.get("feedback", []),
        effort=DOC_QA_EFFORT if state.get("intent") == "doc_qa" else TOOL_EFFORT,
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
    return {**base, "answer": answer, "sources": cited, "evidence": evidence}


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
    if tool_result.get("empty") and not sources:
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
    supported = await llm.check_grounding(answer, cited_evidence, common_evidence)
    if supported is None:
        return {"verified": False, "llm_failed": True}
    if not supported:
        return {
            "verified": False,
            "feedback": ["인용한 근거가 뒷받침하는 사실만 답변하세요. 조건과 부정 표현을 확인하세요."],
        }
    return {"verified": True, "feedback": []}


async def rule_answer(state: ChatState) -> dict:
    """LLM이 없거나 답을 검증하지 못했을 때: 원문 문단·도구 문장 (출처가 확실한 답).
    문서 질문은 CONFIDENT_SCORE 이상인 문단만 보여 준다. 없으면 답하지 않는다."""
    if state.get("intent") == "doc_qa":
        confident = [
            hit
            for hit in state.get("hits", [])
            if hit.get("rerank_score", 0) >= CONFIDENT_SCORE
        ]
        if not confident:
            return {"answer": FALLBACK_ANSWER, "sources": [], "answer_source": "rule"}
        answer, sources = passages_answer(confident)
    else:
        result = state.get("tool_result") or {"text": "", "sources": []}
        answer, sources = result["text"], list(result["sources"])
    return {"answer": answer, "sources": sources, "answer_source": "rule"}


async def out_of_scope(state: ChatState) -> dict:
    """인사면 인사, 범위 밖 질문이면 안내, 근거가 부족하면 답하지 않는다는 문구. LLM 없이 고정 문구."""
    answer = {"greeting": GREETING_ANSWER, "out_of_scope": OUT_OF_SCOPE_ANSWER}.get(
        state.get("intent"), FALLBACK_ANSWER
    )
    return {"answer": answer, "sources": []}
