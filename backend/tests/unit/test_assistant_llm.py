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


def test_validate_route_trims_doc_query():
    assert validate_route(route(doc_query="  리드타임 며칠 "), []).doc_query == "리드타임 며칠"
    assert validate_route(route(doc_query="  "), []).doc_query is None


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



# ── 의도 분류 (Decisions API) ──


def choice(name, value, confidence=0.95):
    return SimpleNamespace(type="choice", name=name, choice=value, confidence=confidence)


class FakeDecisions:
    def __init__(self, answers=None, error=None):
        self.calls = []
        self.answers = answers or []
        self.error = error
        self.decisions = SimpleNamespace(create=self.create)

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(answers=self.answers)


@pytest.fixture
def decisions_on(monkeypatch):
    monkeypatch.setattr(llm.settings, "LLM_ASSISTANT_DECISIONS", True)
    monkeypatch.setattr(llm.settings, "LLM_ASSISTANT_DECISIONS_MIN_CONFIDENCE", 0.7)


@pytest.mark.asyncio
async def test_decide_route_maps_choices(decisions_on):
    client = FakeDecisions([choice("intent", "my_todo"), choice("period", "last_week"), choice("team", "mine")])
    output = await llm.decide_route("지난주 내 할 일 뭐 있어?", ["요구사항정의서"], client=client)
    assert output == route(standalone_question="지난주 내 할 일 뭐 있어?", intent="my_todo", period="last_week", team="mine")
    call = client.calls[0]
    assert call["model"] == llm.DECISION_MODEL and call["questions"] == llm.DECISION_QUESTIONS
    assert json.loads(call["input"][1]["content"]) == {"question": "지난주 내 할 일 뭐 있어?", "documents": ["요구사항정의서"]}
    assert [q["name"] for q in call["questions"]] == ["intent", "period", "team", "compound", "topic", "list_all"]  # 문서 이름은 묻지 않는다


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [
    [choice("intent", "doc_qa", confidence=0.69)],  # 기준 미만
    [choice("intent", "out_of_scope", confidence=0.99)],  # 거절은 기존 분류가 정한다
    [SimpleNamespace(type="refusal", name="intent")],
    [choice("intent", "doc_qa"), SimpleNamespace(type="predicate", name="compound", probability=0.6)],  # 복합 질문
    # 특정 대상의 변경 이력·영향: 주제어는 기존 분류만 만든다
    [choice("intent", "change_history"), SimpleNamespace(type="predicate", name="topic", probability=0.8)],
    [choice("intent", "impact"), SimpleNamespace(type="predicate", name="topic", probability=0.5)],
    [choice("intent", "find_head"), SimpleNamespace(type="predicate", name="topic", probability=0.7)],
    # 변경 이력·영향은 주제가 없어도 기존 분류로 넘긴다 (주제어·가정형은 기존 분류만 만든다)
    [choice("intent", "change_history"), SimpleNamespace(type="predicate", name="topic", probability=0.1)],
    [choice("intent", "impact")],
    # 최신본 조회 + 기간: "최근 승인된 문서 보여 줘"는 변경 이력일 수 있다
    [choice("intent", "find_head"), choice("period", "recent")],
    [],
])
async def test_decide_route_defers(decisions_on, answers):
    assert await llm.decide_route("질문", [], client=FakeDecisions(answers)) is None


@pytest.mark.asyncio
async def test_decide_route_keeps_topic_free_or_doc_questions(decisions_on):
    topic = SimpleNamespace(type="predicate", name="topic", probability=0.9)
    assert (await llm.decide_route("배송비 얼마야?", [], client=FakeDecisions([choice("intent", "doc_qa"), topic]))).intent == "doc_qa"
    low = SimpleNamespace(type="predicate", name="topic", probability=0.1)
    output = await llm.decide_route("최신본 목록", [], client=FakeDecisions([choice("intent", "find_head"), low]))
    assert output.intent == "find_head" and output.topic_terms is None


@pytest.mark.asyncio
async def test_decide_route_marks_head_list_request(decisions_on):
    def predicate(probability):
        return SimpleNamespace(type="predicate", name="list_all", probability=probability)
    listed = await llm.decide_route("지금 올라와있는 문서들 알려줘", [],
                                    client=FakeDecisions([choice("intent", "find_head"), predicate(0.9)]))
    assert listed.intent == "find_head" and listed.list_all is True
    one = await llm.decide_route("화면설계서 최신본 줘", [], client=FakeDecisions([choice("intent", "find_head"), predicate(0.1)]))
    assert one.list_all is None
    # 목록 요청은 최신본 조회에서만 쓴다
    other = await llm.decide_route("배송비 얼마야?", [], client=FakeDecisions([choice("intent", "doc_qa"), predicate(0.9)]))
    assert other.list_all is None


def test_validate_route_keeps_list_all_only_for_find_head():
    assert validate_route(route(intent="find_head", list_all=True), []).list_all is True
    assert validate_route(route(intent="find_head", list_all=False), []).list_all is None
    assert validate_route(route(intent="doc_qa", list_all=True), []).list_all is None


def test_validate_route_cleans_topic_terms():
    output = validate_route(route(topic_terms=[" 배송비 ", "", "배송비", "무료배송", "a", "b", "c"]), [])
    assert output.topic_terms == ["배송비", "무료배송", "a", "b"]
    assert validate_route(route(topic_terms=["  "]), []).topic_terms is None
    # 문서 이름의 일부는 주제어에서 뺀다 (그 문서의 모든 변경이 걸리므로)
    assert validate_route(route(topic_terms=["리뷰", "요구사항"]), ["요구사항정의서"]).topic_terms == ["리뷰"]
    assert validate_route(route(topic_terms=["화면설계서"]), ["화면설계서"]).topic_terms is None


@pytest.mark.asyncio
async def test_decide_route_returns_none_on_error_or_disabled(decisions_on, monkeypatch):
    error = openai.APITimeoutError(request=httpx.Request("POST", "https://api.openai.com/v1/decisions"))
    assert await llm.decide_route("질문", [], client=FakeDecisions(error=error)) is None
    monkeypatch.setattr(llm.settings, "LLM_ASSISTANT_DECISIONS", False)
    client = FakeDecisions([choice("intent", "doc_qa")])
    assert await llm.decide_route("질문", [], client=client) is None and client.calls == []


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


def test_validate_route_drops_version_labels_from_topic_terms():
    output = validate_route(route(topic_terms=["v1", "V2", "v2→v3", "HEAD v3", "비밀번호"]), [])
    assert output.topic_terms == ["비밀번호"]
    assert validate_route(route(topic_terms=["v1", "v2"]), []).topic_terms is None
    # 버전처럼 보여도 문서에 적힌 값·ID는 남긴다
    assert validate_route(route(topic_terms=["TLS v1.2", "IF-012", "/api/v1"]), []).topic_terms == ["TLS v1.2", "IF-012", "/api/v1"]


@pytest.mark.parametrize(("terms", "expected"), [
    (["결제"], ["결제"]),
    (["결제", "기획"], ["결제"]),
    (["구매 기획"], ["구매 기획"]),  # 낱말로 나눠 찾는 일은 filter_by_topic이 한다
    (["구매"], ["구매"]),
    (["결제", "쿠폰"], ["쿠폰"]),  # 더 구체적인 주제어가 있으면 업무 이름으로 넓히지 않는다
    (["요구사항"], None),
    (["ERD"], None),
    (["인터페이스정의서"], None),
    (["정책"], None),
])
def test_validate_route_keeps_business_area_in_document_names(terms, expected):
    names = ["인터페이스정의서_주문결제", "구매정책기준서", "요구사항정의서", "ERD"]
    assert validate_route(route(intent="change_history", topic_terms=terms), names).topic_terms == expected
    if terms == ["결제"]:  # 최신본 조회는 질문 전체로 검색하던 방식 그대로
        assert validate_route(route(intent="find_head", topic_terms=terms), names).topic_terms is None


def test_validate_route_keeps_hypothetical_only_for_impact():
    assert validate_route(route(intent="impact", hypothetical=True), []).hypothetical is True
    assert validate_route(route(intent="doc_qa", hypothetical=True), []).hypothetical is False


def test_validate_route_keeps_todo_kind_only_for_my_todo():
    assert validate_route(route(intent="my_todo", todo_kind="approvals"), []).todo_kind == "approvals"
    assert validate_route(route(intent="doc_qa", todo_kind="approvals"), []).todo_kind is None


def test_term_in_text_ignores_spaces_and_matches_all_words():
    from app.assistant.tools.base import term_in_text
    assert term_in_text("전결 한도", "전결한도 2,000만원으로 상향")
    assert term_in_text("ERP 재고 주기", "IF-033 ERP 재고 동기화 주기 10분 → 5분")
    assert not term_in_text("ERP 재고 주기", "ERP 단가 동기화")


@pytest.mark.asyncio
async def test_decide_route_skips_change_and_impact_wording(decisions_on):
    client = FakeDecisions([choice("intent", "doc_qa")])
    assert await llm.decide_route("배송비 바뀐 거 우리 팀 영향 있어?", [], client=client) is None
    assert client.calls == []  # 호출하지 않는다
    assert (await llm.decide_route("배송비 얼마야?", [], client=client)).intent == "doc_qa"


@pytest.mark.asyncio
async def test_impact_rules_are_added_only_to_impact_answers():
    """영향 질문 규칙을 공통 지침에 넣으면 문서 내용 질문의 답이 나빠진다."""
    from app.assistant.prompts import IMPACT_ANSWER_RULES
    for extra in ({}, {"mode": "hypothetical_impact"}, {"lead": "우리 팀은 대상입니다."}):
        client = FakeClient(llm.AnswerOutput(answer="a [1]", insufficient=False))
        await llm.answer("q", [], feedback=[], effort="none", client=client, **extra)
        assert client.calls[0]["instructions"] == ANSWER_PROMPT + (IMPACT_ANSWER_RULES if extra else "")


@pytest.mark.asyncio
async def test_doc_answer_lists_conditions_before_answer():
    """조건을 먼저 쓰게 하려면 필드 순서가 conditions → answer여야 한다."""
    assert list(llm.ConditionedAnswerOutput.model_fields) == ["conditions", "answer_sentence", "alongside", "insufficient", "answer"]
    client = FakeClient(llm.ConditionedAnswerOutput(conditions=["1회만"], answer_sentence="", alongside=[], insufficient=False, answer="30분, 1회만 [1]"))
    output = await llm.answer("q", [], feedback=[], effort="low", with_conditions=True, client=client)
    assert client.calls[0]["text_format"] is llm.ConditionedAnswerOutput and output.answer == "30분, 1회만 [1]"


@pytest.mark.asyncio
async def test_asker_team_rules_are_added_only_when_given():
    client = FakeClient(llm.AnswerOutput(insufficient=False, answer="아니요 [1]"))
    await llm.answer("우리 팀 거야?", [], feedback=[], effort="low", asker_team="QA", client=client)
    await llm.answer("몇 분이야?", [], feedback=[], effort="low", client=client)
    assert "asker_team" in client.calls[0]["instructions"] and '"asker_team": "QA"' in client.calls[0]["input"]
    assert "asker_team" not in client.calls[1]["instructions"] and "asker_team" not in client.calls[1]["input"]
