from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, NotRequired, TypedDict

Intent = Literal[
    "doc_qa",
    "change_history",
    "impact",
    "my_todo",
    "find_head",
    "out_of_scope",
    "greeting",
]
# 분류 LLM은 위에서만 고른다. 아래는 표현이 분명해 route_intent의 규칙이 고른다
RuleIntent = Literal["reflection", "sql", "team_lead"]


class Source(TypedDict):
    """프론트 계약 AnswerSource와 같은 모양."""

    doc: str
    version: str
    section: str
    document_id: NotRequired[int]  # 문서 화면 링크용
    version_id: NotRequired[int]  # 인용한 버전 화면 링크용


class ChatState(TypedDict, total=False):
    question: str  # 사용자가 입력한 질문 그대로. 값 검증(verify_answer)은 이것만 근거로 인정한다
    history: list[
        dict
    ]  # 앞 대화 최근 턴 {question, answer, sources} (화면이 보낸다). 분류 LLM에만 넣는다
    standalone_question: (
        str  # 앞 대화를 채워 넣은 독립 질문. 검색·도구·답변은 이것을 쓴다
    )
    team_id: (
        int | None
    )  # load_context가 채운다. 이 프로젝트에서 사용자의 팀 (PM은 없을 수 있음)
    intent: Intent | RuleIntent
    intent_source: Literal[
        "decision", "llm", "rule"
    ]  # route_intent가 Decisions API·LLM(구조화 출력)으로 골랐는지, 키워드 규칙으로 대신했는지
    tool_args: dict  # db_tools 인자 (tools.base.ToolArgs). route_intent가 채운다
    head_documents: list[
        str
    ]  # 사용자가 볼 수 있는 HEAD 문서 핵심 이름 (route_intent가 채운다. 분류·재작성 LLM 입력)
    hypothetical: bool  # route_intent: 아직 일어나지 않은 변경의 영향(impact)을 묻는다 → 승인 기록 대신 문서에서 찾는다
    topic_passages: bool  # db_tools: 변경 이력·영향 질문에 주제어가 있어 문서 문단(고칠 위치 근거)도 검색한다
    clarify: bool  # route_intent: "이 변경"처럼 가리키는 대상을 알 수 없어 되묻는다
    project_teams: list[dict]  # 가정형: 프로젝트 팀 이름·담당 업무 (답변 근거)
    unmatched_team: str | None  # 가정형: 질문한 팀인데 그 팀 문서에서 항목을 찾지 못했으면 팀 이름
    hidden_documents: int  # 가정형: 사용자가 볼 수 없는 HEAD 문서 수 (팀 내부)
    doc_query: str | None  # route_intent: 문서 내용을 묻는 부분만 떼어 낸 질문. 도구 의도여도 있으면 문서도 검색한다
    search_query: str
    previous_results: list[
        dict
    ]  # 직전 검색 결과의 문서·구간 (재작성 LLM이 무엇이 빗나갔는지 본다)
    rewrite_failed: bool  # 재작성 LLM 실패·같은 검색어 → 재검색하지 않고 거절
    hits: list[dict]  # retrieve 결과 (ChunkHit를 dict로)
    tool_result: dict | None  # db_tools 결과 (tools.base.ToolResult)
    retrieve_attempts: int
    generate_attempts: int
    grounded: bool  # grade_docs: 검색 결과로 답할 수 있는가
    answer_body: str  # 답 중 LLM이 쓴 부분 (코드가 붙인 판정·안내 문장 제외). 근거 의미 대조에 쓴다
    verified: bool  # verify_answer: 출처 번호·값이 유효하고 인용이 주장을 뒷받침하는가
    feedback: list[str]  # verify_answer 실패 이유. 재생성 때 LLM에 넘긴다
    evidence: list[str]  # 인용한 출처의 근거 글 (sources와 같은 순서). 값 대조용
    common_evidence: str  # 출처와 별개로 대조에 쓰는 글 (도구 문장의 건수·기간)
    llm_failed: bool  # 답변 LLM 호출 실패·키 없음 → rule_answer
    restricted: str | None  # 볼 수 없는 문서를 이름으로 물었을 때의 안내 문구
    asker_team: str | None  # 문서 내용 질문이 "우리 팀"을 말할 때 질문한 사람의 팀 이름
    insufficient: bool  # 답변 LLM이 근거로 답할 수 없다고 함 → out_of_scope
    answer_source: Literal["llm", "rule"]  # 답을 LLM이 썼는지, 원문·도구 문장인지
    answer: str
    sources: list[Source]


@dataclass(frozen=True)
class ChatContext:
    user_id: int
    project_id: int
