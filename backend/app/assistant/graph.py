"""챗봇 LangGraph 조립.

START → load_context → route_intent ─┬─ doc_qa ──→ rewrite_query → retrieve → grade_docs ─┐
                                     ├─ 그 밖 ──→ db_tools ──────────────────────────────┤
                                     └─ out_of_scope ──────────────────────────→ END     │
                                                                                        ▼
                                         END ← verify_answer ← generate ←──────────────┘
                                                 ├→ rule_answer → END (LLM 실패·검증 실패·도구 질문 근거 부족)
                                                 └→ rewrite_query (문서 질문 근거 부족 → 재검색)
루프 두 개 (상한이 있어 무한 루프가 없다)
- 재검색: grade_docs에 후보가 없거나 답변 LLM이 근거 부족이라 하면 rewrite_query로 (MAX_RETRIEVE번까지),
  넘거나 재작성에 실패하면 out_of_scope. 도구 질문의 근거 부족은 rule_answer(도구 문장)
- 재생성: verify_answer가 실패하면 실패 이유를 넘겨 generate로 (MAX_GENERATE번까지), 넘으면 rule_answer
  (근거는 있는데 LLM 문장만 틀린 경우라 거절 대신 원문 답)
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.assistant import nodes
from app.assistant.state import ChatContext, ChatState

# 검색 횟수. 2면 처음 검색 1번 + LLM이 검색어를 고쳐 쓴 재검색 1번.
# 12/17 B 질문 22개 실측: 재검색 6건 중 살아난 질문 0건, 거절까지 최대 16초 → 1(재검색 안 함)로 둔다.
# 코드는 남겨 둔다. 문서가 늘거나 재작성 프롬프트를 고치면 tests/assistant_eval/eval_answer.py로 다시 재고 2로 올린다
MAX_RETRIEVE = 1
MAX_GENERATE = 2
RECURSION_LIMIT = 25  # 분기 상한이 지켜지지 않을 때를 대비한 예비 상한


def after_intent(state: ChatState) -> str:
    intent = state["intent"]
    if intent == "doc_qa":
        return "rewrite_query"
    if intent in ("out_of_scope", "greeting"):  # 인사도 같은 노드: 의도에 따라 문구만 다르다
        return "out_of_scope"
    return "db_tools"


def after_grade(state: ChatState) -> str:
    if state.get("grounded"):
        return "generate"
    if state.get("retrieve_attempts", 0) < MAX_RETRIEVE:
        return "rewrite_query"
    return "out_of_scope"


def after_rewrite(state: ChatState) -> str:
    return "out_of_scope" if state.get("rewrite_failed") else "retrieve"


def can_retry_search(state: ChatState) -> bool:
    return state.get("intent") == "doc_qa" and state.get("retrieve_attempts", 0) < MAX_RETRIEVE


def after_verify(state: ChatState) -> str:
    if state.get("verified"):
        return END
    if state.get("insufficient"):
        # 답변 LLM이 근거 부족이라 함: 문서 질문은 재검색(1번), 도구 질문은 도구 문장, 그 밖은 거절
        if can_retry_search(state):
            return "rewrite_query"
        return "rule_answer" if state.get("intent") != "doc_qa" else "out_of_scope"
    if state.get("llm_failed"):
        return "rule_answer"
    if state.get("generate_attempts", 0) < MAX_GENERATE:
        return "generate"
    return "rule_answer"


def build_graph():
    builder = StateGraph(ChatState, context_schema=ChatContext)

    builder.add_node("load_context", nodes.load_context)
    builder.add_node("route_intent", nodes.route_intent)
    builder.add_node("rewrite_query", nodes.rewrite_query)
    builder.add_node("retrieve", nodes.retrieve)
    builder.add_node("grade_docs", nodes.grade_docs)
    builder.add_node("db_tools", nodes.db_tools)
    builder.add_node("generate", nodes.generate)
    builder.add_node("verify_answer", nodes.verify_answer)
    builder.add_node("rule_answer", nodes.rule_answer)
    builder.add_node("out_of_scope", nodes.out_of_scope)

    builder.add_edge(START, "load_context")
    builder.add_edge("load_context", "route_intent")
    builder.add_conditional_edges(
        "route_intent", after_intent, ["rewrite_query", "db_tools", "out_of_scope"]
    )
    builder.add_conditional_edges("rewrite_query", after_rewrite, ["retrieve", "out_of_scope"])
    builder.add_edge("retrieve", "grade_docs")
    builder.add_conditional_edges(
        "grade_docs", after_grade, ["generate", "rewrite_query", "out_of_scope"]
    )
    builder.add_edge("db_tools", "generate")
    builder.add_edge("generate", "verify_answer")
    builder.add_conditional_edges(
        "verify_answer", after_verify, [END, "generate", "rule_answer", "rewrite_query", "out_of_scope"]
    )
    builder.add_edge("rule_answer", END)
    builder.add_edge("out_of_scope", END)

    return builder.compile()


# langgraph.json과 라우터가 쓰는 그래프
graph = build_graph()
