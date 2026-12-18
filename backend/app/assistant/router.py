import json
import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.assistant.graph import RECURSION_LIMIT, graph
from app.assistant.schemas import AskRequest, AssistantAnswer
from app.assistant.state import ChatContext
from app.assistant.tracing import run_config
from app.auth.dependencies import CurrentUser
from app.core.exceptions import ForbiddenError
from app.db.session import SessionDep
from app.projects import repository as project_repo

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/assistant", tags=["assistant"])

STREAM_ERROR = "답변 중 문제가 생겼습니다. 잠시 후 다시 질문해 주세요."
TOOL_STEPS = {
    "change_history": "변경 이력 조회 중",
    "impact": "영향 조회 중",
    "my_todo": "할 일 조회 중",
    "find_head": "최신본 조회 중",
}


def _run(body: AskRequest, current_user, mode: str) -> tuple[dict, dict]:
    """그래프 입력과 실행 옵션. mode(ask·stream)는 LangSmith 태그로 남는다."""
    return (
        {
            "question": body.question.strip(),
            "history": [turn.model_dump() for turn in body.history],
        },
        {
            "context": ChatContext(
                user_id=current_user.user_id, project_id=body.project_id
            ),
            "config": run_config(
                mode=mode,
                user_id=current_user.user_id,
                project_id=body.project_id,
                history_turns=len(body.history),
                recursion_limit=RECURSION_LIMIT,
            ),
        },
    )


@router.post("/ask", response_model=AssistantAnswer, response_model_exclude_none=True)
async def ask(body: AskRequest, current_user: CurrentUser):
    """HEAD 문서·변경 기록을 근거로 답한다. 프로젝트 멤버가 아니면 load_context 노드가 403을 낸다."""
    state, options = _run(body, current_user, "ask")
    result = await graph.ainvoke(state, **options)
    return AssistantAnswer(text=result["answer"], sources=result.get("sources", []))


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def next_step(node: str, update: dict) -> tuple[str, str] | None:
    """노드가 끝났을 때 화면에 보일 다음 단계 (step, label). 없으면 None."""
    if node == "route_intent":
        intent = update.get("intent")
        if intent == "doc_qa":
            return "search", "문서 검색 중"
        return ("tools", TOOL_STEPS[intent]) if intent in TOOL_STEPS else None
    if (
        node == "rewrite_query"
        and update.get("retrieve_attempts", 1) > 1
        and not update.get("rewrite_failed")
    ):
        return "search", "바꾼 검색어로 다시 검색 중"
    if node in ("grade_docs", "db_tools") and update.get("grounded", True):
        return "answer", "답변 작성 중"
    if (
        node == "generate"
        and update.get("answer")
        and update.get("answer_source") == "llm"
    ):
        return "verify", "근거 확인 중"
    if node == "verify_answer" and update.get("feedback"):
        return "answer", "다시 작성 중"
    return None


async def stream_events(state: dict, options: dict) -> AsyncIterator[str]:
    """step(단계) · delta(검증 전 글자) · reset(다시 작성) · final(확정 답, /ask 응답과 같은 모양) · error."""
    yield sse("step", {"step": "route", "label": "질문 이해 중"})
    final: dict = {"answer": "", "sources": []}
    try:
        async for mode, chunk in graph.astream(
            state, stream_mode=["updates", "custom"], **options
        ):
            if mode == "custom":
                event = chunk.pop("event")
                yield sse(event, chunk)
                continue
            for node, update in chunk.items():
                update = update or {}
                if (
                    "answer" in update
                ):  # 마지막으로 답을 쓴 노드(generate·rule_answer·out_of_scope)가 확정 답
                    final = {
                        "answer": update["answer"],
                        "sources": update.get("sources", []),
                    }
                step = next_step(node, update)
                if step:
                    yield sse("step", {"step": step[0], "label": step[1]})
    except Exception:
        logger.exception("챗봇 스트리밍 실패")
        yield sse("error", {"message": STREAM_ERROR})
        return
    yield sse(
        "final",
        AssistantAnswer(text=final["answer"], sources=final["sources"]).model_dump(exclude_none=True),
    )


@router.post("/ask/stream")
async def ask_stream(body: AskRequest, current_user: CurrentUser, db: SessionDep):
    """/ask와 같은 답을 SSE로 보낸다. 스트림이 시작되면 상태 코드를 바꿀 수 없어 멤버 확인을 먼저 한다."""
    if (
        await project_repo.get_project_member(db, body.project_id, current_user.user_id)
        is None
    ):
        raise ForbiddenError("프로젝트 멤버만 챗봇을 사용할 수 있습니다.")
    state, options = _run(body, current_user, "stream")
    return StreamingResponse(
        stream_events(state, options),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
