"""챗봇 추적 (LangSmith) 설정. 실제 전송은 하지 않는다."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from langsmith import utils as langsmith_utils

from app.assistant import tracing
from app.core.config import settings

ENV = ("LANGSMITH_TRACING", "LANGSMITH_API_KEY", "LANGSMITH_PROJECT")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    yield
    langsmith_utils.get_env_var.cache_clear()  # 다른 테스트가 켜진 값을 읽지 않게
    langsmith_utils.get_tracer_project.cache_clear()


def test_off_by_default(monkeypatch):
    monkeypatch.setattr(settings, "LANGSMITH_TRACING", False)
    monkeypatch.setattr(settings, "LANGSMITH_API_KEY", "lsv2-test")
    assert tracing.configure_tracing() is False
    assert all(name not in os.environ for name in ENV)


def test_needs_api_key(monkeypatch):
    monkeypatch.setattr(settings, "LANGSMITH_TRACING", True)
    monkeypatch.setattr(settings, "LANGSMITH_API_KEY", "")
    assert tracing.configure_tracing() is False
    assert "LANGSMITH_TRACING" not in os.environ


def test_exports_settings_and_clears_cache(monkeypatch):
    monkeypatch.setattr(settings, "LANGSMITH_TRACING", True)
    monkeypatch.setattr(settings, "LANGSMITH_API_KEY", "lsv2-test")
    monkeypatch.setattr(settings, "LANGSMITH_PROJECT", "heady-test")
    assert langsmith_utils.tracing_is_enabled() is False  # 캐시에 '꺼짐'이 먼저 들어가도
    assert tracing.configure_tracing() is True
    assert os.environ["LANGSMITH_PROJECT"] == "heady-test"
    assert langsmith_utils.tracing_is_enabled() is True  # 새 값을 읽는다
    for name in ENV:
        monkeypatch.delenv(name)


def test_force_turns_on_for_eval(monkeypatch):
    monkeypatch.setattr(settings, "LANGSMITH_TRACING", False)
    monkeypatch.setattr(settings, "LANGSMITH_API_KEY", "lsv2-test")
    assert tracing.configure_tracing(force=True) is True
    for name in ENV:
        monkeypatch.delenv(name)


def test_run_config_names_and_tags():
    config = tracing.run_config(mode="stream", user_id=5, project_id=1, history_turns=2, recursion_limit=25)
    assert config["run_name"] == "assistant" and config["tags"] == ["assistant", "stream"]
    assert config["recursion_limit"] == 25
    assert config["metadata"]["user_id"] == 5 and config["metadata"]["history_turns"] == 2
    assert set(config["metadata"]["prompt_versions"]) == {"route", "decide", "answer", "rewrite"}


def test_llm_inputs_drop_client_and_callback():
    process = tracing.llm_inputs()
    assert process({"question": "q", "materials": [], "client": object(), "on_delta": print}) == {
        "question": "q", "materials": []}


def test_search_inputs_and_outputs_show_question_and_documents():
    inputs = tracing.search_inputs({"db": object(), "user": SimpleNamespace(user_id=5), "project_id": 1,
                                    "question": "배송비", "limit": 5})
    assert inputs == {"question": "배송비", "project_id": 1, "user_id": 5, "limit": 5}
    hit = {"text": "배송비는 3,000원", "document_name": "업무규칙서", "version_number": 2, "heading": "BR-02",
           "rerank_score": 0.3, "similarity": 0.8}
    documents = tracing.search_outputs({"output": [hit]})["documents"]
    assert documents == [{"type": "Document", "page_content": "배송비는 3,000원",
                          "metadata": {"document": "업무규칙서", "version": 2, "heading": "BR-02",
                                       "rerank_score": 0.3, "similarity": 0.8}}]


def test_search_outputs_accept_word_matched_passage_without_similarity():
    hit = {"text": "본문", "document_name": "정책서", "version_number": 1, "heading": "1", "rerank_score": 0.2}
    metadata = tracing.search_outputs([hit])["documents"][0]["metadata"]
    assert metadata["rerank_score"] == 0.2 and metadata["similarity"] is None


def test_api_passes_run_config(monkeypatch):
    from app.assistant import router

    captured = {}

    async def ainvoke(state, **options):
        captured.update(options)
        return {"answer": "네", "sources": []}

    monkeypatch.setattr(router.graph, "ainvoke", ainvoke)
    body = router.AskRequest(question="안녕", project_id=1, history=[{"question": "a", "answer": "b"}])
    import asyncio

    asyncio.run(router.ask(body, SimpleNamespace(user_id=5)))
    assert captured["config"]["tags"] == ["assistant", "ask"]
    assert captured["config"]["metadata"]["history_turns"] == 1
