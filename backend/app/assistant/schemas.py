from pydantic import BaseModel, Field, field_validator

HISTORY_TURNS = 3  # 분류 LLM에 넣는 최근 대화 턴 수
HISTORY_QUESTION_CHARS = 1000
HISTORY_ANSWER_CHARS = 2000
HISTORY_PROMPT_ANSWER_CHARS = 500  # 분류 LLM에 넣을 때 답은 더 짧게 자른다
HISTORY_SOURCES = 5


class HistoryTurn(BaseModel):
    """화면이 보내는 앞 대화 한 턴. 후속 질문을 독립 질문으로 바꾸는 데만 쓴다 (답변 근거·검증에는 쓰지 않는다)."""

    question: str
    answer: str
    sources: list[str] = Field(
        default_factory=list
    )  # 그 답의 출처 문서 ("요구사항정의서 v2"). "그 문서"를 찾는 데 쓴다

    @field_validator("sources")
    @classmethod
    def _clip_sources(cls, value: list[str]) -> list[str]:
        return [source.strip()[:200] for source in value[:HISTORY_SOURCES]]

    @field_validator("question")
    @classmethod
    def _clip_question(cls, value: str) -> str:
        return value.strip()[:HISTORY_QUESTION_CHARS]

    @field_validator("answer")
    @classmethod
    def _clip_answer(cls, value: str) -> str:
        return value.strip()[:HISTORY_ANSWER_CHARS]


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    project_id: int = Field(gt=0)
    history: list[HistoryTurn] = Field(default_factory=list, max_length=20)

    @field_validator("history")
    @classmethod
    def _recent_turns(cls, value: list[HistoryTurn]) -> list[HistoryTurn]:
        return value[-HISTORY_TURNS:]


class AnswerSource(BaseModel):
    doc: str
    version: str
    section: str
    # 최신본 조회 출처에만 있다. 화면이 문서 화면(/documents/{document_id}) 링크를 띄울 때 쓴다 (없으면 링크 없음)
    document_id: int | None = None


class AssistantAnswer(BaseModel):
    """프론트 계약 (frontend/src/api/assistant.ts AssistantAnswer)."""

    text: str
    sources: list[AnswerSource]
