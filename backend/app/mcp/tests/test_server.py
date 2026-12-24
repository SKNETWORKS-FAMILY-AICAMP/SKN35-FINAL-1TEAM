from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from app.core import security
from app.core.enums import YN
from app.mcp.middleware import MCPAuthMiddleware
from app.mcp.server import mcp_app
from app.mcp_auth.models import MCPAuth
from app.organizations.models import User, UserStatus
from sqlalchemy import update
from sqlalchemy.exc import OperationalError


def rpc(connection, method="tools/list", params=None, *, token=True, headers=None):
    request_headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-11-25",
    }
    if token:
        request_headers["Authorization"] = f"Bearer {connection.token}"
    request_headers.update(headers or {})
    return connection.client.post(
        "/mcp/protocol/",
        headers=request_headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params or {},
        },
    )


def test_initialize_reaches_actual_sdk_with_oauth(connection):
    response = rpc(
        connection,
        "initialize",
        {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "test-client", "version": "1.0"},
        },
    )
    assert response.status_code == 200
    assert response.json()["result"]["serverInfo"]["name"] == "Heady"
    assert "Mcp-Session-Id" not in response.headers


def test_tools_list_exposes_identity_and_document_tools(connection):
    response = rpc(connection)
    assert response.status_code == 200
    tools = response.json()["result"]["tools"]
    assert [tool["name"] for tool in tools] == [
        "whoami",
        "list_my_projects",
        "list_upload_projects",
        "get_document_upload_options",
        "list_documents",
        "list_pending_approval_requests",
        "list_my_approval_requests",
        "get_document_version_detail",
        "upload_document",
        "upload_document_from_claude",
        "analyze_uploaded_document",
        "get_document_analysis",
        "request_document_approval",
        "approve_document",
        "reject_document",
        "download_document",
        "ask_head_documents",
    ]
    assert tools[0]["inputSchema"].get("properties", {}) == {}
    assert tools[0]["annotations"]["readOnlyHint"] is True
    by_name = {tool["name"]: tool for tool in tools}
    own = by_name["list_my_approval_requests"]
    assert own["annotations"]["readOnlyHint"] is True
    assert own["annotations"]["idempotentHint"] is True
    assert own["inputSchema"].get("required", []) == []
    assert "user_id" not in own["inputSchema"]["properties"]
    qa = by_name["ask_head_documents"]
    assert qa["annotations"]["readOnlyHint"] is True
    assert qa["annotations"]["destructiveHint"] is False
    assert set(qa["inputSchema"]["required"]) == {"project_id", "question"}
    assert qa["inputSchema"]["properties"]["question"]["maxLength"] == 1000
    assert by_name["list_upload_projects"]["annotations"]["readOnlyHint"] is True
    assert by_name["get_document_upload_options"]["annotations"]["readOnlyHint"] is True
    for name in ("list_pending_approval_requests", "get_document_version_detail"):
        assert by_name[name]["annotations"]["readOnlyHint"] is True
        assert by_name[name]["annotations"]["idempotentHint"] is True
        assert by_name[name]["annotations"]["openWorldHint"] is False
    assert (
        by_name["list_pending_approval_requests"]["inputSchema"].get("required", [])
        == []
    )
    assert by_name["get_document_version_detail"]["inputSchema"]["required"] == [
        "version_id"
    ]
    submission = by_name["request_document_approval"]
    assert submission["annotations"]["readOnlyHint"] is False
    assert submission["annotations"]["idempotentHint"] is True
    assert set(submission["inputSchema"]["required"]) == {"analysis_id", "teams"}
    for name in ("approve_document", "reject_document"):
        assert by_name[name]["annotations"]["readOnlyHint"] is False
        assert by_name[name]["annotations"]["destructiveHint"] is True
        assert by_name[name]["annotations"]["idempotentHint"] is False
    assert by_name["approve_document"]["inputSchema"]["required"] == ["approval_id"]
    assert set(by_name["reject_document"]["inputSchema"]["required"]) == {
        "approval_id",
        "reject_reason",
    }
    claude = by_name["upload_document_from_claude"]
    assert "openai/fileParams" not in claude.get("_meta", {})
    assert set(claude["inputSchema"]["required"]) == {"project_id", "file"}
    claude_schema = claude["inputSchema"]
    inline = claude_schema["$defs"][
        claude_schema["properties"]["file"]["$ref"].rsplit("/", 1)[1]
    ]
    assert set(inline["required"]) == {"content_base64", "file_name"}
    upload = by_name["upload_document"]
    assert upload["annotations"]["readOnlyHint"] is False
    assert upload["_meta"]["openai/fileParams"] == ["file"]
    schema = upload["inputSchema"]
    file_schema = schema["$defs"][
        schema["properties"]["file"]["$ref"].rsplit("/", 1)[1]
    ]
    assert set(file_schema["required"]) == {"download_url", "file_id"}
    assert set(file_schema["properties"]) == {
        "download_url",
        "file_id",
        "mime_type",
        "file_name",
    }
    assert all(item["type"] == "string" for item in file_schema["properties"].values())


def test_whoami_returns_only_authenticated_identity(connection):
    response = rpc(connection, "tools/call", {"name": "whoami", "arguments": {}})
    assert response.status_code == 200
    result = response.json()["result"]
    assert result.get("isError", False) is False
    assert result["structuredContent"] == {
        "user_id": 7,
        "company_id": 3,
        "user_type": "LIMITED",
    }
    assert connection.token not in response.text
    assert "test-password-hash" not in response.text
    assert "@example.test" not in response.text


@pytest.mark.parametrize("method", ["initialize", "tools/list", "tools/call"])
def test_all_rpc_methods_require_oauth(connection, method):
    response = rpc(connection, method, token=False)
    assert response.status_code == 401
    assert (
        'resource_metadata="http://127.0.0.1:8000/.well-known/oauth-protected-resource/mcp/protocol"'
        in response.headers["WWW-Authenticate"]
    )


@pytest.mark.parametrize("method", ["get", "delete", "options"])
def test_other_http_methods_require_oauth(connection, method):
    assert getattr(connection.client, method)("/mcp/protocol/").status_code == 401


def test_tokens_in_query_cookie_and_rpc_arguments_are_not_accepted(connection):
    response = connection.client.post(
        f"/mcp/protocol/?access_token={connection.token}",
        headers={"Cookie": f"access_token={connection.token}"},
        json={"token": connection.token, "user_id": 7},
    )
    assert response.status_code == 401


@pytest.mark.parametrize("kind", ["access", "refresh"])
def test_web_jwts_cannot_be_used_as_mcp_credentials(connection, kind):
    connection.token = (
        connection.web_token if kind == "access" else security.create_refresh_token(7)
    )
    assert rpc(connection).status_code == 401


@pytest.mark.parametrize("state", ["expired", "revoked", "deleted-user", "invited"])
def test_state_changes_take_effect_on_next_request(connection, state):
    assert rpc(connection).status_code == 200
    database = connection.database
    if state in {"expired", "revoked"}:
        values = (
            {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
            if state == "expired"
            else {"revoked_at": datetime.now(UTC)}
        )
        database.session.execute(
            update(MCPAuth)
            .where(MCPAuth.token_id == connection.token_id)
            .values(**values)
        )
    else:
        values = (
            {"is_deleted": YN.Y}
            if state == "deleted-user"
            else {"status": UserStatus.INVITED}
        )
        database.session.execute(update(User).where(User.user_id == 7).values(**values))
    database.session.commit()
    assert rpc(connection).status_code == (403 if state == "invited" else 401)


def test_separate_oauth_token_resolves_its_own_user(connection):
    first = rpc(connection, "tools/call", {"name": "whoami"})
    connection.token, _ = connection.database.issue_token(user_id=9, company_id=4)
    second = rpc(connection, "tools/call", {"name": "whoami"})
    assert first.json()["result"]["structuredContent"]["user_id"] == 7
    assert second.json()["result"]["structuredContent"] == {
        "user_id": 9,
        "company_id": 4,
        "user_type": "LIMITED",
    }


def test_missing_scope_is_forbidden(connection):
    connection.token, _ = connection.database.issue_token(scopes=["documents:read"])
    assert rpc(connection).status_code == 403


@pytest.mark.parametrize("phase", ["lookup", "commit"])
def test_database_failure_fails_closed(connection, monkeypatch, phase):
    error = OperationalError("private-statement", {}, Exception("private-db-error"))
    if phase == "lookup":
        monkeypatch.setattr(
            "app.mcp.auth.token_repo.get_token_by_hash", AsyncMock(side_effect=error)
        )
    else:
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def failed_commit():
            async with connection.database.sessions() as db:
                db.commit = AsyncMock(side_effect=error)
                yield db

        monkeypatch.setattr(mcp_app, "session_factory", failed_commit)
    response = rpc(connection)
    assert response.status_code == 503
    assert "private" not in response.text


def test_host_and_origin_protection_remain_enabled(connection):
    assert rpc(connection, headers={"Host": "untrusted.example"}).status_code == 421
    assert (
        rpc(connection, headers={"Origin": "https://untrusted.example"}).status_code
        == 403
    )


def test_existing_swagger_and_cors_still_work(connection):
    assert connection.client.get("/docs").status_code == 200
    if security.settings.CORS_ORIGINS:
        response = connection.client.options(
            "/mcp/protocol/",
            headers={
                "Origin": security.settings.CORS_ORIGINS[0],
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization,Content-Type,MCP-Protocol-Version",
            },
        )
        assert response.status_code == 200


@pytest.mark.asyncio
async def test_non_http_lifespan_and_websocket_handling():
    child, receive, send = AsyncMock(), AsyncMock(), AsyncMock()
    middleware = MCPAuthMiddleware(child)
    scope = {"type": "lifespan"}
    await middleware(scope, receive, send)
    child.assert_awaited_once_with(scope, receive, send)
    child.reset_mock()
    await middleware({"type": "websocket"}, receive, send)
    child.assert_not_awaited()
    send.assert_awaited_once_with({"type": "websocket.close", "code": 1008})
