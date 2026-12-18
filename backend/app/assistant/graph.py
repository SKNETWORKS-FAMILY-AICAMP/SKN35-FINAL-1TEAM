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
    if state.get("clarify"):
        return "out_of_scope"  # "이 변경"처럼 무엇인지 알 수 없으면 되묻는다 (고정 문구)
    if intent == "doc_qa" or state.get("hypothetical"):
        return "rewrite_query"  # 가정형 영향 질문은 승인 기록(도구) 대신 지금 문서에서 찾는다
    if intent in (
        "out_of_scope",
        "greeting",
    ):  # 인사도 같은 노드: 의도에 따라 문구만 다르다
        return "out_of_scope"
    return "db_tools"


TOOL_INTENTS = ("find_head", "change_history", "impact", "my_todo")


def after_tools(state: ChatState) -> str:
    """도구 질문에 문서 내용 질문이 섞였거나(doc_query) 변경 이력·영향의 주제어가 있으면(topic_passages) 문서도 검색한다."""
    return "rewrite_query" if state.get("doc_query") or state.get("topic_passages") else "generate"


def after_grade(state: ChatState) -> str:
    if state.get("grounded") or state.get("intent") in TOOL_INTENTS:
        return "generate"  # 도구 질문은 문서 근거가 없어도 도구 결과로 답한다
    if state.get("retrieve_attempts", 0) < MAX_RETRIEVE:
        return "rewrite_query"
    return "out_of_scope"


def after_rewrite(state: ChatState) -> str:
    if not state.get("rewrite_failed"):
        return "retrieve"
    return "generate" if state.get("intent") in TOOL_INTENTS else "out_of_scope"


def can_retry_search(state: ChatState) -> bool:
    return (
        state.get("intent") == "doc_qa"
        and state.get("retrieve_attempts", 0) < MAX_RETRIEVE
    )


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
    builder.add_conditional_edges(
        "rewrite_query", after_rewrite, ["retrieve", "out_of_scope", "generate"]
    )
    builder.add_edge("retrieve", "grade_docs")
    builder.add_conditional_edges(
        "grade_docs", after_grade, ["generate", "rewrite_query", "out_of_scope"]
    )
    builder.add_conditional_edges("db_tools", after_tools, ["rewrite_query", "generate"])
    builder.add_edge("generate", "verify_answer")
    builder.add_conditional_edges(
        "verify_answer",
        after_verify,
        [END, "generate", "rule_answer", "rewrite_query", "out_of_scope"],
    )
    builder.add_edge("rule_answer", END)
    builder.add_edge("out_of_scope", END)

    return builder.compile()


# langgraph.json과 라우터가 쓰는 그래프
graph = build_graph()
