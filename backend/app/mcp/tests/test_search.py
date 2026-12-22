"""실제 MCP·문서 권한·챗봇 그래프를 연결한다. 검색 모델과 외부 LLM만 대체한다."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import update

from app.assistant import nodes, retrieval_extra
from app.assistant.llm import AnswerOutput
from app.core.enums import YN, DocumentGrade
from app.documents.models import Document, DocumentVersion
from app.mcp.tests.test_documents import call
from app.mcp.tests.test_documents import files as files  # noqa: PLC0414
from app.mcp_auth.models import MCPAuth
from app.projects.models import ProjectMember


@pytest.fixture
def qa(files, monkeypatch):
    database = files.connection.database
    version = database.session.get(DocumentVersion, files.version_id)
    hits = [
        {
            "chunk_id": 501,
            "document_id": version.document_id,
            "version_id": version.version_id,
            "document_name": version.name,
            "version_number": 1,
            "heading": "세션 정책",
            "text": "세션 만료는 30분입니다. 활동이 있으면 연장됩니다.",
            "metadata": [],
            "rerank_score": 4.0,
        }
    ]
    search = AsyncMock(return_value=hits)
    answer = AsyncMock(
        return_value=AnswerOutput(
            insufficient=False,
            answer="세션 만료는 30분이며 활동이 있으면 연장됩니다. [1]",
        )
    )
    grounding = AsyncMock(return_value=True)
    monkeypatch.setattr(nodes, "SessionLocal", database.sessions)
    monkeypatch.setattr(retrieval_extra, "SessionLocal", database.sessions)  # 보조 검색도 같은 시험 DB
    monkeypatch.setattr(nodes, "search_documents", search)
    monkeypatch.setattr(nodes.llm, "answer", answer)
    monkeypatch.setattr(nodes.llm, "check_grounding", grounding)
    monkeypatch.setattr(nodes.llm, "rewrite", AsyncMock(return_value=None))
    monkeypatch.setattr(nodes.llm, "decide_route", AsyncMock(return_value=None))
    monkeypatch.setattr(nodes.llm, "classify", AsyncMock(return_value=None))
    connection = files.connection
    connection.token, connection.token_id = database.issue_token(
        scopes=["mcp:connect", "documents:read", "search:read"],
    )
    return SimpleNamespace(
        files=files,
        db=database.session,
        search=search,
        answer=answer,
        grounding=grounding,
        hits=hits,
    )


def ask(qa, **kwargs):
    return call(
        qa.files.connection,
        "ask_head_documents",
        project_id=kwargs.pop("project_id", 10),
        question=kwargs.pop("question", "세션 만료 규칙은?"),
        **kwargs,
    )


def test_qa_returns_shared_graph_answer_and_citation_evidence(qa):
    result = ask(qa)
    assert not result.get("isError"), result
    data = result["structuredContent"]
    assert data["status"] == "answered" and data["verified"] is True
    assert data["text"] == qa.answer.return_value.answer
    assert data["scope"] == "head"
    source = data["sources"][0]
    assert source["citation"] == 1
    assert qa.hits[0]["text"] in source["excerpt"]
    assert source["doc"] == qa.hits[0]["document_name"]
    assert source["version"] == "HEAD v1"
    assert "chunk_id" not in source and "version_id" not in source
    assert data["intent"] == "doc_qa"
    qa.search.assert_awaited_once()
    assert qa.search.call_args.args[0].user_id == 7
    qa.grounding.assert_awaited_once()
    assert "s3_path" not in str(data) and "metadata" not in str(data)


@pytest.mark.parametrize("failure", ["number", "meaning", "citations", "unavailable"])
def test_qa_does_not_return_unverified_generated_answer(qa, failure):
    if failure == "number":
        qa.answer.return_value = AnswerOutput(
            insufficient=False, answer="999분입니다. [1]"
        )
    elif failure == "meaning":
        qa.answer.return_value = AnswerOutput(
            insufficient=False, answer="활동이 있어도 연장되지 않습니다. [1]"
        )
        qa.grounding.return_value = False
    elif failure == "citations":
        qa.answer.return_value = AnswerOutput(
            insufficient=False, answer="30분입니다. [99]"
        )
    else:
        qa.answer.return_value = None
    result = ask(qa)
    assert not result.get("isError"), result
    data = result["structuredContent"]
    assert data["status"] == "excerpts" and data["verified"] is False
    assert "999" not in data["text"] and "[99]" not in data["text"]
    assert qa.hits[0]["text"] in data["text"]
    assert data["sources"][0]["doc"] == qa.hits[0]["document_name"]
    assert "excerpt" not in data["sources"][0]
    assert qa.answer.await_count <= 2


def test_question_values_still_require_shared_graph_semantic_validation(qa):
    qa.answer.return_value = AnswerOutput(insufficient=False, answer="999분입니다. [1]")
    qa.grounding.return_value = False
    result = ask(qa, question="세션 만료가 999분인가요?")
    assert result["structuredContent"]["status"] == "excerpts"
    assert "999분" not in result["structuredContent"]["text"]
    qa.grounding.assert_awaited()


@pytest.mark.parametrize("kind", ["empty", "weak", "insufficient"])
def test_qa_abstains_when_no_supporting_evidence(qa, kind):
    if kind == "empty":
        qa.search.return_value = []
    elif kind == "weak":
        qa.search.return_value = [{**qa.hits[0], "rerank_score": -3.0}]
    else:
        qa.answer.return_value = AnswerOutput(insufficient=True, answer="")
    result = ask(qa)
    data = result["structuredContent"]
    assert not result.get("isError"), result
    assert data["status"] == "insufficient_evidence" and data["sources"] == []
    assert data["verified"] is False


@pytest.mark.parametrize(
    "scopes",
    [
        ["mcp:connect", "documents:read"],
        ["mcp:connect", "search:read"],
    ],
)
def test_qa_requires_both_search_and_document_read_scopes(qa, scopes):
    connection = qa.files.connection
    connection.token, connection.token_id = connection.database.issue_token(
        scopes=scopes
    )
    result = ask(qa)
    assert result.get("isError") and result["structuredContent"]["status_code"] == 403
    qa.search.assert_not_awaited()


@pytest.mark.parametrize("change", ["foreign_project", "membership"])
def test_qa_checks_project_before_search(qa, change):
    if change == "membership":
        qa.db.execute(
            update(ProjectMember)
            .where(ProjectMember.project_member_id == 71)
            .values(is_deleted=YN.Y)
        )
        qa.db.commit()
    result = ask(qa, project_id=20 if change == "foreign_project" else 10)
    assert result.get("isError") and result["structuredContent"]["status_code"] == 404
    qa.search.assert_not_awaited()


@pytest.mark.parametrize("change", ["head", "visibility", "revoked", "membership"])
def test_qa_rechecks_head_permissions_and_token_before_return(qa, change):
    async def answer(*args, **kwargs):
        if change == "head":
            qa.db.execute(
                update(Document)
                .where(Document.document_id == qa.hits[0]["document_id"])
                .values(head_version_id=None)
            )
        elif change == "visibility":
            qa.db.execute(
                update(DocumentVersion)
                .where(DocumentVersion.version_id == qa.files.version_id)
                .values(document_grade=DocumentGrade.TEAM_PRIVATE)
            )
        elif change == "membership":
            qa.db.execute(
                update(ProjectMember)
                .where(ProjectMember.project_member_id == 71)
                .values(is_deleted=YN.Y)
            )
        else:
            from datetime import UTC, datetime

            qa.db.execute(
                update(MCPAuth)
                .where(MCPAuth.token_id == qa.files.connection.token_id)
                .values(revoked_at=datetime.now(UTC))
            )
        qa.db.commit()
        return AnswerOutput(insufficient=False, answer="30분입니다. [1]")

    qa.answer.side_effect = answer
    result = ask(qa)
    assert result.get("isError"), result
    assert (
        "text" not in result["structuredContent"]
        and "sources" not in result["structuredContent"]
    )


def test_qa_rejects_blank_question(qa):
    result = ask(qa, question="   ")
    assert result.get("isError") and result["structuredContent"]["status_code"] == 400
    qa.search.assert_not_awaited()


def test_qa_renumbers_citations_with_their_original_chunks(qa):
    second = {
        **qa.hits[0],
        "chunk_id": 502,
        "heading": "예외 규칙",
        "text": "관리자 세션은 60분입니다.",
    }
    qa.search.return_value = [*qa.hits, second]
    qa.answer.return_value = AnswerOutput(
        insufficient=False, answer="관리자는 60분 [2], 일반 세션은 30분입니다. [1]"
    )
    result = ask(qa)
    data = result["structuredContent"]
    assert not result.get("isError"), result
    assert data["text"] == "관리자는 60분 [1], 일반 세션은 30분입니다. [2]"
    assert [s["section"] for s in data["sources"]] == ["예외 규칙", "세션 정책"]
    assert [s["citation"] for s in data["sources"]] == [1, 2]
    assert second["text"] in data["sources"][0]["excerpt"]
    assert all("chunk_id" not in material for material in qa.answer.call_args.args[1])


def test_qa_reuses_bounded_search_rewrite(qa, monkeypatch):
    qa.answer.side_effect = [
        AnswerOutput(insufficient=True, answer=""),
        qa.answer.return_value,
    ]
    monkeypatch.setattr(
        nodes.llm, "rewrite", AsyncMock(return_value="세션 유효 시간 연장 규칙")
    )
    result = ask(qa)
    assert not result.get("isError"), result
    assert result["structuredContent"]["status"] == "answered"
    assert qa.search.await_count == 2
    assert qa.search.call_args.kwargs["rewritten"] is True


def test_mcp_uses_the_web_graph_instance():
    from app.assistant.graph import graph as web_graph
    from app.mcp.tools.search import graph as mcp_graph

    assert mcp_graph is web_graph


def test_shared_graph_routes_head_lookup_to_existing_db_tool(qa):
    qa.answer.return_value = None
    result = ask(qa, question="최신본 목록 보여줘")
    assert not result.get("isError"), result
    data = result["structuredContent"]
    assert data["intent"] == "find_head" and data["status"] == "reference"
    assert data["scope"] == "project"
    assert data["sources"][0]["document_id"] == qa.hits[0]["document_id"]
    qa.search.assert_not_awaited()


def test_shared_graph_keeps_out_of_scope_response(qa):
    result = ask(qa, question="날씨 어때?")
    assert not result.get("isError"), result
    data = result["structuredContent"]
    assert data["intent"] == "out_of_scope" and data["status"] == "out_of_scope"
    assert data["sources"] == []
    qa.search.assert_not_awaited()


def test_personal_information_in_question_is_masked_before_graph(qa):
    result = ask(qa, question="세션 만료 문의는 010-1234-5678이야?")
    assert not result.get("isError"), result
    sent = str((qa.search.call_args, qa.answer.call_args, nodes.llm.classify.call_args, nodes.llm.decide_route.call_args))
    assert "[PHONE_" in sent and "1234-5678" not in sent
