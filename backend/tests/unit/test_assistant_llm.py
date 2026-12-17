"""챗봇 의도 분류 LLM 호출: 입력·출력 검증과 실패 시 None (키워드 규칙으로 대신)."""

import json
from types import SimpleNamespace

import httpx
import openai
import pytest

from app.assistant import llm
from app.assistant.llm import RouteOutput, validate_route
from app.assistant.prompts import ANSWER_PROMPT, REWRITE_PROMPT, ROUTE_PROMPT


class FakeClient:
    def __init__(self, output=None, error=None):
        self.calls = []
        self.output = output
        self.error = error
        self.responses = SimpleNamespace(parse=self.parse)

    async def parse(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(output_parsed=self.output)


def route(**kwargs):
    defaults = {"standalone_question": "질문", "intent": "doc_qa", "document_name": None, "period": None, "team": None}
    return RouteOutput(**{**defaults, **kwargs})


@pytest.mark.asyncio
async def test_classify_sends_question_and_documents():
    client = FakeClient(route(intent="find_head", document_name="화면설계서"))
    output = await llm.classify("화면설계서 최신본 줘", ["요구사항정의서", "화면설계서"], client=client)
    assert output == route(intent="find_head", document_name="화면설계서")
    call = client.calls[0]
    assert call["instructions"] == ROUTE_PROMPT and call["text_format"] is RouteOutput
    assert json.loads(call["input"]) == {"question": "화면설계서 최신본 줘", "documents": ["요구사항정의서", "화면설계서"]}
    assert call["model"] == llm.assistant_model()


@pytest.mark.asyncio
async def test_classify_drops_document_not_in_list():
    client = FakeClient(route(intent="change_history", document_name="없는문서"))
    output = await llm.classify("없는문서 바뀌었어?", ["요구사항정의서"], client=client)
    assert output.intent == "change_history" and output.document_name is None


@pytest.mark.asyncio
async def test_classify_sends_history_only_when_present():
    client = FakeClient(route(standalone_question=" 요구사항정의서 v2 변경이 화면설계서에 반영됐어? "))
    history = [{"question": "요구사항정의서 v1이랑 v2 뭐가 달라?", "answer": "전결 기준이 바뀌었어요 [1]"}]
    output = await llm.classify("그럼 화면설계서에도 반영됐어?", [], history, client=client)
    assert json.loads(client.calls[0]["input"])["history"] == history
    assert output.standalone_question == "요구사항정의서 v2 변경이 화면설계서에 반영됐어?"
    await llm.classify("질문", [], [], client=client)
    assert "history" not in json.loads(client.calls[1]["input"])


def test_validate_route_trims_and_keeps_known_document():
    assert validate_route(route(document_name=" 요구사항정의서 "), ["요구사항정의서"]).document_name == "요구사항정의서"


@pytest.mark.asyncio
async def test_classify_returns_none_on_api_error():
    error = openai.APITimeoutError(request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    assert await llm.classify("질문", [], client=FakeClient(error=error)) is None


@pytest.mark.asyncio
async def test_classify_returns_none_when_answer_unparsed():
    assert await llm.classify("질문", [], client=FakeClient(output=None)) is None


@pytest.mark.asyncio
async def test_classify_returns_none_without_key(monkeypatch):
    monkeypatch.setattr(llm, "get_client", lambda: None)
    assert await llm.classify("질문", []) is None


def test_route_output_rejects_unknown_values():
    with pytest.raises(ValueError):
        route(intent="delete_all")
    with pytest.raises(ValueError):
        route(period="next_year")


def test_assistant_model_falls_back_to_summary_model(monkeypatch):
    monkeypatch.setattr(llm.settings, "LLM_ASSISTANT_MODEL", "")
    monkeypatch.setattr(llm.settings, "LLM_SUMMARY_MODEL", "small-model")
    assert llm.assistant_model() == "small-model"
    monkeypatch.setattr(llm.settings, "LLM_ASSISTANT_MODEL", "router-model")
    assert llm.assistant_model() == "router-model"


# ── 답변 생성 ──


@pytest.mark.asyncio
async def test_answer_sends_materials_feedback_and_effort(monkeypatch):
    monkeypatch.setattr(llm.settings, "LLM_ASSISTANT_MODEL", "gpt-6-luna")
    client = FakeClient(llm.AnswerOutput(answer="3,000원이에요 [1]", insufficient=False))
    materials = [{"n": 1, "doc": "규칙서", "version": "HEAD v1", "section": "", "content": "배송비 3,000원"}]
    output = await llm.answer("배송비?", materials, feedback=["근거에 없는 값: 5,000"], effort="low", client=client)
    assert output.answer == "3,000원이에요 [1]"
    call = client.calls[0]
    assert call["instructions"] == ANSWER_PROMPT and call["text_format"] is llm.AnswerOutput
    assert call["reasoning"] == {"effort": "low"}  # 추론 모델에만 붙는다
    assert json.loads(call["input"]) == {"question": "배송비?", "materials": materials,
                                         "feedback": ["근거에 없는 값: 5,000"]}


@pytest.mark.asyncio
async def test_answer_omits_empty_feedback_and_returns_none_on_error():
    client = FakeClient(llm.AnswerOutput(answer="a [1]", insufficient=False))
    await llm.answer("q", [], feedback=[], effort="none", client=client)
    assert "feedback" not in json.loads(client.calls[0]["input"])
    error = openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    assert await llm.answer("q", [], feedback=[], effort="none", client=FakeClient(error=error)) is None


@pytest.mark.asyncio
async def test_grounding_checks_the_numbered_evidence():
    client = FakeClient(llm.GroundingOutput(supported=False))

    result = await llm.check_grounding(
        "환불은 불가능합니다. [1]", ["환불 가능합니다."], "", client=client
    )

    assert result is False
    assert client.calls[0]["text_format"] is llm.GroundingOutput
    assert json.loads(client.calls[0]["input"]) == {
        "answer": "환불은 불가능합니다. [1]",
        "citations": {"1": "환불 가능합니다."},
        "common_evidence": "",
    }


@pytest.mark.asyncio
async def test_grounding_returns_none_on_api_error():
    error = openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    assert await llm.check_grounding("a [1]", ["a"], "", client=FakeClient(error=error)) is None


# ── 답변 스트리밍 ──


@pytest.mark.parametrize("size", [1, 2, 3, 5, 8, 1000])
def test_answer_text_stream_any_chunking(size):
    answer = '첫 줄\n"인용" \\ 😀 끝 [1]'
    source = json.dumps({"insufficient": False, "answer": answer})  # 한글·이모지는 \uXXXX(서로게이트 쌍)로 온다
    text = llm.AnswerTextStream()
    out = "".join(text.feed(source[i:i + size]) for i in range(0, len(source), size))
    assert out == answer and text.done


def test_answer_text_stream_ignores_text_after_answer():
    text = llm.AnswerTextStream()
    assert text.feed('{"insufficient": false, "answer": "a"') == "a"
    assert text.feed(', "extra": "b"}') == ""


class FakeStream:
    def __init__(self, chunks, output):
        self.chunks, self.output = chunks, output

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self._events()

    async def _events(self):
        yield SimpleNamespace(type="response.created")
        for chunk in self.chunks:
            yield SimpleNamespace(type="response.output_text.delta", delta=chunk)

    async def get_final_response(self):
        return SimpleNamespace(output_parsed=self.output)


@pytest.mark.asyncio
async def test_answer_streams_text_to_callback():
    output = llm.AnswerOutput(insufficient=False, answer="3,000원이에요 [1]")
    source = output.model_dump_json()
    calls = []
    client = SimpleNamespace(responses=SimpleNamespace(
        stream=lambda **kwargs: calls.append(kwargs) or FakeStream([source[:10], source[10:25], source[25:]], output)))
    pieces = []
    result = await llm.answer("q", [], feedback=[], effort="none", on_delta=pieces.append, client=client)
    assert result == output
    assert "".join(pieces) == "3,000원이에요 [1]"
    assert calls[0]["text_format"] is llm.AnswerOutput


@pytest.mark.asyncio
async def test_answer_stream_error_returns_none():
    def broken(**kwargs):
        raise openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com/v1/responses"))

    client = SimpleNamespace(responses=SimpleNamespace(stream=broken))
    assert await llm.answer("q", [], feedback=[], effort="none", on_delta=lambda _: None, client=client) is None


# ── 검색어 재작성 ──


@pytest.mark.asyncio
async def test_rewrite_sends_previous_query_and_results():
    client = FakeClient(llm.RewriteOutput(search_query="  수입검사 허용 오차 기준 "))
    results = [{"doc": "업무프로세스정의서", "section": "P-05 입고·검수"}]
    query = await llm.rewrite("허용 오차 뭐가 맞아?", "허용 오차 뭐가 맞아?", results, ["ERD"], client=client)
    assert query == "수입검사 허용 오차 기준"
    call = client.calls[0]
    assert call["instructions"] == REWRITE_PROMPT and call["text_format"] is llm.RewriteOutput
    assert json.loads(call["input"]) == {"question": "허용 오차 뭐가 맞아?", "previous_query": "허용 오차 뭐가 맞아?",
                                         "previous_results": results, "documents": ["ERD"]}


@pytest.mark.asyncio
async def test_rewrite_returns_none_on_blank_or_error():
    assert await llm.rewrite("q", "q", [], [], client=FakeClient(llm.RewriteOutput(search_query=" "))) is None
    error = openai.APITimeoutError(request=httpx.Request("POST", "https://api.openai.com/v1/responses"))
    assert await llm.rewrite("q", "q", [], [], client=FakeClient(error=error)) is None
