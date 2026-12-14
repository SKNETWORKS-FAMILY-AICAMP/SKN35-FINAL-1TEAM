from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateTable

from app.core.enums import YN
from app.mcp_tokens.models import MCPPersonalToken
from app.mcp_tokens.schemas import MCPTokenCreate
from app.mcp_tokens.service import hash_personal_token
from app.organizations.models import User, UserLevel, UserStatus

URL = "/api/v1/mcp-tokens"


def web_headers(connection, token=None):
    return {"Authorization": f"Bearer {token or connection.web_token}"}


def create(connection, body=None):
    return connection.client.post(
        URL, headers=web_headers(connection), json=body or {"name": "Cursor"}
    )


def test_issue_returns_secret_once_and_stores_only_its_hash(connection):
    response = create(connection, {"name": "  Cursor 개발용  ", "expires_in_days": 7})
    assert response.status_code == 201
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Pragma"] == "no-cache"
    body = response.json()
    raw = body["token"]
    assert raw.startswith("heady_mcp_")
    assert len(raw) == 53
    assert body["name"] == "Cursor 개발용"
    assert body["scopes"] == ["mcp:connect"]
    assert "token_hash" not in body
    assert "user_id" not in body
    record = connection.database.session.get(MCPPersonalToken, body["token_id"])
    assert record.token_hash == hash_personal_token(raw)
    assert record.token_prefix == raw[:18]
    assert record.user_id == 7 and record.company_id == 3
    assert raw not in str(record.__dict__)
    created_at = datetime.fromisoformat(body["created_at"])
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert expires_at - created_at == timedelta(days=7)
    listing = connection.client.get(URL, headers=web_headers(connection))
    assert listing.status_code == 200
    assert listing.headers["Cache-Control"] == "no-store"
    assert raw not in listing.text
    assert record.token_hash not in listing.text
    assert all(
        "token" not in item and "token_hash" not in item for item in listing.json()
    )


def test_default_expiration_and_random_tokens(connection):
    first, second = create(connection).json(), create(connection).json()
    assert first["token"] != second["token"]
    assert first["token_id"] != second["token_id"]
    created_at = datetime.fromisoformat(first["created_at"])
    expires_at = datetime.fromisoformat(first["expires_at"])
    assert expires_at - created_at == timedelta(days=30)


@pytest.mark.parametrize(
    "body",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "a" * 101},
        {"name": "test", "expires_in_days": 0},
        {"name": "test", "expires_in_days": 366},
        {"name": "test", "expires_in_days": True},
        {"name": "test", "expires_in_days": "30"},
        {"name": "test", "expires_in_days": 1.5},
        {"name": "test", "scopes": []},
        {"name": "test", "scopes": ["unknown:scope"]},
        {"name": "test", "scopes": ["documents:read"]},
        {"name": "test", "user_id": 8},
        {"name": "test", "company_id": 4},
        {"name": "test", "token": "caller-selected-secret"},
    ],
)
def test_invalid_create_requests_are_rejected(connection, body):
    response = create(connection, body)
    assert response.status_code == 422
    records = list(connection.database.session.scalars(select(MCPPersonalToken)))
    assert len(records) == 1  # fixture의 접속용 토큰만 존재한다.


def test_scopes_are_validated_and_deduplicated(connection):
    body = create(
        connection,
        {
            "name": "read only",
            "scopes": ["mcp:connect", "documents:read", "mcp:connect"],
        },
    ).json()
    assert body["scopes"] == ["documents:read", "mcp:connect"]


@pytest.mark.parametrize("method", ["get", "post", "delete"])
def test_management_requires_web_login_jwt(connection, method):
    url = f"{URL}/{connection.token_id}" if method == "delete" else URL
    request = getattr(connection.client, method)
    kwargs = {"json": {"name": "test"}} if method == "post" else {}
    assert request(url, **kwargs).status_code == 401
    # MCP 토큰으로 자신의 토큰을 추가 발급하거나 관리할 수 없다.
    assert (
        request(
            url, headers=web_headers(connection, connection.token), **kwargs
        ).status_code
        == 401
    )


@pytest.mark.parametrize("state", ["invited", "deleted"])
def test_management_rejects_inactive_accounts(connection, state):
    user = connection.database.user
    if state == "invited":
        user.status = UserStatus.INVITED
    else:
        user.is_deleted = YN.Y
    connection.database.session.commit()
    expected = 403 if state == "invited" else 401
    assert create(connection).status_code == expected
    assert (
        connection.client.get(URL, headers=web_headers(connection)).status_code
        == expected
    )
    assert (
        connection.client.delete(
            f"{URL}/{connection.token_id}", headers=web_headers(connection)
        ).status_code
        == expected
    )


def test_lists_only_current_user_and_company_tokens(connection):
    other_raw, other_id = connection.database.issue_token(user_id=8)
    foreign_raw, foreign_id = connection.database.issue_token(user_id=9, company_id=4)
    response = connection.client.get(URL, headers=web_headers(connection))
    assert [item["token_id"] for item in response.json()] == [connection.token_id]
    assert other_raw not in response.text and foreign_raw not in response.text
    for token_id in (other_id, foreign_id, 999999):
        assert (
            connection.client.delete(
                f"{URL}/{token_id}", headers=web_headers(connection)
            ).status_code
            == 404
        )
    connection.database.session.expire_all()
    assert (
        connection.database.session.get(MCPPersonalToken, other_id).revoked_at is None
    )
    assert (
        connection.database.session.get(MCPPersonalToken, foreign_id).revoked_at is None
    )


def test_admin_cannot_manage_another_users_tokens(connection):
    connection.database.user.user_type = UserLevel.ADMIN
    connection.database.session.commit()
    _, other_id = connection.database.issue_token(user_id=8)
    assert (
        connection.client.delete(
            f"{URL}/{other_id}", headers=web_headers(connection)
        ).status_code
        == 404
    )


def test_tokens_remain_bound_to_issuing_company(connection):
    connection.database.user.company_id = 4
    connection.database.session.commit()
    assert connection.client.get(URL, headers=web_headers(connection)).json() == []
    assert (
        connection.client.delete(
            f"{URL}/{connection.token_id}", headers=web_headers(connection)
        ).status_code
        == 404
    )


def test_revoke_is_idempotent_and_preserves_first_revocation_time(connection):
    url = f"{URL}/{connection.token_id}"
    first = connection.client.delete(url, headers=web_headers(connection))
    assert first.status_code == 204 and first.content == b""
    connection.database.session.expire_all()
    first_time = connection.database.session.get(
        MCPPersonalToken, connection.token_id
    ).revoked_at
    assert first_time is not None
    assert (
        connection.client.delete(url, headers=web_headers(connection)).status_code
        == 204
    )
    connection.database.session.expire_all()
    assert (
        connection.database.session.get(
            MCPPersonalToken, connection.token_id
        ).revoked_at
        == first_time
    )


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1"])
def test_pagination_limits_are_validated(connection, query):
    assert (
        connection.client.get(
            f"{URL}?{query}", headers=web_headers(connection)
        ).status_code
        == 422
    )


def test_pagination_and_status_metadata(connection):
    connection.database.issue_token(revoked_at=datetime.now(UTC))
    connection.database.issue_token(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    response = connection.client.get(
        f"{URL}?limit=1&offset=1", headers=web_headers(connection)
    )
    assert len(response.json()) == 1
    listing = connection.client.get(URL, headers=web_headers(connection)).json()
    assert len(listing) == 3
    assert any(item["revoked_at"] is not None for item in listing)


def test_issue_mcp_call_list_and_revoke_end_to_end(connection):
    created = create(connection).json()
    headers = {
        "Authorization": f"Bearer {created['token']}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-11-25",
    }
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "whoami"},
    }
    response = connection.client.post("/mcp/protocol/", headers=headers, json=request)
    assert response.status_code == 200
    assert response.json()["result"]["structuredContent"]["user_id"] == 7
    metadata = connection.client.get(URL, headers=web_headers(connection)).json()
    used = next(item for item in metadata if item["token_id"] == created["token_id"])
    assert used["last_used_at"] is not None
    assert (
        connection.client.delete(
            f"{URL}/{created['token_id']}", headers=web_headers(connection)
        ).status_code
        == 204
    )
    assert (
        connection.client.post("/mcp/protocol/", headers=headers, json=request).status_code
        == 401
    )


def test_schema_is_registered_in_main_openapi(connection):
    paths = connection.client.get("/openapi.json").json()["paths"]
    assert {"get", "post"}.issubset(paths[URL])
    assert "delete" in paths[URL + "/{token_id}"]
    assert "/api/v1/mcp/tokens" not in paths
    assert "/api/v1/mcp/tokens/{token_id}" not in paths
    assert "/mcp/whoami" not in paths


def test_postgres_model_uses_jsonb_timezone_and_unique_token_hash():
    ddl = str(
        CreateTable(MCPPersonalToken.__table__).compile(dialect=postgresql.dialect())
    )
    assert "scopes JSONB NOT NULL" in ddl
    assert "TIMESTAMP WITH TIME ZONE" in ddl
    assert "CONSTRAINT uq_mcp_personal_token_hash UNIQUE (token_hash)" in ddl


def test_user_hard_delete_cascades_to_tokens(database):
    _, token_id = database.issue_token()
    database.session.execute(delete(User).where(User.user_id == 7))
    database.session.commit()
    assert (
        database.session.scalar(
            select(MCPPersonalToken).where(MCPPersonalToken.token_id == token_id)
        )
        is None
    )


def test_database_enforces_token_hash_uniqueness(database):
    _, token_id = database.issue_token()
    original = database.session.get(MCPPersonalToken, token_id)
    duplicate = MCPPersonalToken(
        user_id=7,
        company_id=3,
        name="duplicate",
        token_hash=original.token_hash,
        token_prefix=original.token_prefix,
        scopes=original.scopes,
        created_at=original.created_at,
        expires_at=original.expires_at,
    )
    database.session.add(duplicate)
    with pytest.raises(IntegrityError):
        database.session.flush()
    database.session.rollback()


def test_created_response_repr_does_not_include_raw_secret():
    from app.mcp_tokens.schemas import MCPTokenCreated

    now = datetime.now(UTC)
    response = MCPTokenCreated(
        token_id=1,
        name="test",
        token_prefix="heady_mcp_prefixxx",
        scopes=["mcp:connect"],
        created_at=now,
        expires_at=now + timedelta(days=1),
        revoked_at=None,
        last_used_at=None,
        token="must-not-appear-in-repr",
    )
    assert response.token not in repr(response)


def test_request_scope_defaults_are_independent():
    first = MCPTokenCreate(name="first")
    first.scopes.clear()
    assert MCPTokenCreate(name="second").scopes == ["mcp:connect"]
