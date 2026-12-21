"""실제 HTTP로 DCR → 로그인·승인 → PKCE 교환 → MCP → 갱신·폐기를 검증한다."""

import base64
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from fakeredis.aioredis import FakeRedis
from sqlalchemy import delete, select, update
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app.core import security
from app.core.enums import YN
from app.mcp.tests.test_documents import files as files  # noqa: PLC0414 - 공통 pytest fixture 등록
from app.mcp.tests.test_documents import source as source  # noqa: PLC0414 - 첨부파일 HTTP 모의 전송 fixture
from app.mcp.tests.test_server import rpc
from app.mcp_auth import service
from app.mcp_auth.models import MCPAuth, MCPOAuthClient
from app.mcp_auth.settings import resource_url
from app.mcp_auth.tokens import hash_oauth_token
from app.organizations.models import User, UserStatus

OAUTH = "/mcp/oauth"
CONNECTIONS = "/api/v1/mcp-auth"
CALLBACK = "https://chatgpt.com/connector/oauth/test"


@pytest.fixture
def oauth(connection, monkeypatch):
    redis = FakeRedis(decode_responses=True)
    monkeypatch.setattr(service, "redis_client", redis)
    # 기존 계정 검증 함수를 그대로 사용하되 테스트 계정에 실제 Argon2 해시를 준다.
    connection.database.user.password_hash = security.hash_password("test-password")
    connection.database.session.commit()
    connection.client.cookies.clear()
    yield connection
    connection.client.cookies.clear()
    connection.client.portal.call(redis.aclose)


def register(connection, **overrides):
    response = connection.client.post(
        OAUTH + "/register",
        json={
            "client_name": "ChatGPT test",
            "redirect_uris": [CALLBACK],
            "token_endpoint_auth_method": "none",
            **overrides,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def begin(connection, client, **overrides):
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    params = {
        "client_id": client["client_id"],
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "test-state",
        "scope": "mcp:connect documents:read documents:upload offline_access",
        "resource": resource_url(),
        **overrides,
    }
    response = connection.client.get(OAUTH + "/authorize", params=params, follow_redirects=False)
    if response.status_code == 303:
        location = urlsplit(response.headers["location"])
        assert location.path == "/oauth/mcp"
        cookie = response.headers["set-cookie"]
        response = connection.client.get(OAUTH + "/consent?" + location.query)
        response.headers["set-cookie"] = cookie
    return response, verifier, params


def consent(connection, page, **overrides):
    fields = {key: page.json()[key] for key in ("flow_id", "csrf_token")}
    return connection.client.post(
        OAUTH + "/authorize",
        data={
            **fields,
            "email": connection.database.user.email,
            "password": "test-password",
            "decision": "approve",
            **overrides,
        },
        follow_redirects=False,
    )


def auth_code(connection, client):
    page, verifier, params = begin(connection, client)
    assert page.status_code == 200, page.text
    approved = consent(connection, page)
    assert approved.status_code == 303, approved.text
    query = parse_qs(urlsplit(approved.headers["location"]).query)
    assert query["state"] == ["test-state"]
    assert query["iss"] == ["http://127.0.0.1:8000/mcp/oauth"]
    return {
        "grant_type": "authorization_code",
        "code": query["code"][0],
        "client_id": client["client_id"],
        "redirect_uri": params["redirect_uri"],
        "resource": params["resource"],
        "code_verifier": verifier,
    }


def token_pair(connection, client=None):
    client = client or register(connection)
    response = connection.client.post(
        OAUTH + "/token", data=auth_code(connection, client)
    )
    assert response.status_code == 200, response.text
    return client, response.json()


def refresh(connection, client, pair, **overrides):
    return connection.client.post(
        OAUTH + "/token",
        data={
            "grant_type": "refresh_token",
            "client_id": client["client_id"],
            "refresh_token": pair["refresh_token"],
            "resource": resource_url(),
            **overrides,
        },
    )


def test_discovery_and_unauthorized_challenge_agree(oauth):
    challenge = rpc(oauth, token=False)
    assert challenge.status_code == 401
    metadata = oauth.client.get(
        "/.well-known/oauth-protected-resource/mcp/protocol"
    ).json()
    assert metadata["resource"] == resource_url()
    assert metadata["authorization_servers"] == ["http://127.0.0.1:8000/mcp/oauth"]
    authorization = oauth.client.get(
        "/.well-known/oauth-authorization-server/mcp/oauth"
    ).json()
    assert authorization["issuer"] == metadata["authorization_servers"][0]
    assert authorization["code_challenge_methods_supported"] == ["S256"]
    assert "refresh_token" in authorization["grant_types_supported"]


def test_full_authorization_uses_existing_login_and_hashes_only(oauth):
    old_web_refresh = oauth.database.user.refresh_token
    client, pair = token_pair(oauth)
    assert pair["access_token"].startswith("heady_mcp_at_")
    assert pair["refresh_token"].startswith("heady_mcp_rt_")
    assert pair["expires_in"] == 3600
    record = oauth.database.session.scalar(
        select(MCPAuth).where(
            MCPAuth.token_hash == hash_oauth_token(pair["access_token"])
        )
    )
    assert (
        record.client_id == client["client_id"]
        and record.user_id == 7
        and record.company_id == 3
    )
    assert record.refresh_token_hash == hash_oauth_token(pair["refresh_token"])
    assert pair["access_token"] not in repr(record.__dict__)
    assert pair["refresh_token"] not in repr(record.__dict__)
    assert oauth.database.user.refresh_token == old_web_refresh
    oauth.token = pair["access_token"]
    result = rpc(oauth, "tools/call", {"name": "whoami"})
    assert result.json()["result"]["structuredContent"]["user_id"] == 7


@pytest.mark.parametrize(
    "overrides",
    [
        {"redirect_uris": ["https://evil.example/callback"]},
        {"redirect_uris": ["http://chatgpt.com/callback"]},
        {"redirect_uris": ["https://chatgpt.com/callback#bad"]},
        {"grant_types": ["client_credentials"]},
        {"response_types": ["token"]},
        {"token_endpoint_auth_method": "private_key_jwt"},
    ],
)
def test_registration_rejects_unsafe_or_unsupported_clients(oauth, overrides):
    response = oauth.client.post(
        OAUTH + "/register", json={"redirect_uris": [CALLBACK], **overrides}
    )
    assert response.status_code == 400


@pytest.mark.parametrize(
    "overrides",
    [
        {"redirect_uri": "https://evil.example/callback"},
        {"client_id": "missing"},
        {"code_challenge_method": "plain"},
        {"code_challenge": "short"},
        {"resource": "https://other.example/mcp"},
        {"scope": "admin:all"},
    ],
)
def test_authorize_rejects_invalid_client_redirect_pkce_resource_scope(
    oauth, overrides
):
    page, _, _ = begin(oauth, register(oauth), **overrides)
    assert page.status_code == 400
    assert "location" not in page.headers


def test_login_csrf_cookie_and_consent_replay_are_rejected(oauth):
    client = register(oauth)
    page, _, _ = begin(oauth, client)
    assert consent(oauth, page, csrf_token="x" * 43).status_code == 400
    assert consent(oauth, page, password="wrong").status_code == 401
    cookie = oauth.client.cookies.get("mcp_oauth_browser")
    oauth.client.cookies.clear()
    assert consent(oauth, page).status_code == 400
    oauth.client.cookies.set("mcp_oauth_browser", cookie, path="/mcp/oauth")
    assert consent(oauth, page).status_code == 303
    assert consent(oauth, page).status_code == 400


def test_user_can_deny_without_sending_credentials(oauth):
    page, _, _ = begin(oauth, register(oauth))
    denied = consent(oauth, page, decision="deny", email="", password="")
    assert denied.status_code == 303
    assert parse_qs(urlsplit(denied.headers["location"]).query)["error"] == [
        "access_denied"
    ]
    assert "code=" not in denied.headers["location"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("code_verifier", "x" * 50),
        ("redirect_uri", "https://chatgpt.com/wrong"),
        ("resource", "https://other.example/mcp"),
        ("client_id", "fixture-client"),
    ],
)
def test_code_binding_and_pkce_are_enforced(oauth, field, value):
    form = auth_code(oauth, register(oauth))
    response = oauth.client.post(OAUTH + "/token", data={**form, field: value})
    assert response.status_code == 400
    assert oauth.client.post(OAUTH + "/token", data=form).status_code == 200
    assert oauth.client.post(OAUTH + "/token", data=form).status_code == 400


def test_expired_code_is_rejected(oauth):
    form = auth_code(oauth, register(oauth))
    oauth.client.portal.call(
        service.redis_client.delete, service.redis_key("code", form["code"])
    )
    assert oauth.client.post(OAUTH + "/token", data=form).status_code == 400


def test_refresh_rotates_tokens_and_replay_revokes_entire_connection(oauth):
    client, first = token_pair(oauth)
    rotated = refresh(oauth, client, first)
    assert rotated.status_code == 200, rotated.text
    second = rotated.json()
    assert (
        second["access_token"] != first["access_token"]
        and second["refresh_token"] != first["refresh_token"]
    )
    oauth.token = first["access_token"]
    assert rpc(oauth).status_code == 401
    oauth.token = second["access_token"]
    assert rpc(oauth).status_code == 200
    assert refresh(oauth, client, first).status_code == 400
    assert rpc(oauth).status_code == 401
    assert refresh(oauth, client, second).status_code == 400


def test_refresh_cannot_expand_scopes_or_change_resource(oauth):
    client, pair = token_pair(oauth)
    assert (
        refresh(oauth, client, pair, scope="mcp:connect search:read").status_code == 400
    )
    assert (
        refresh(oauth, client, pair, resource="https://evil.example").status_code == 400
    )
    reduced = refresh(oauth, client, pair, scope="mcp:connect documents:read")
    assert reduced.status_code == 200
    assert reduced.json()["scope"] == "documents:read mcp:connect"


@pytest.mark.parametrize("state", ["deleted", "invited", "moved", "expired"])
def test_refresh_rechecks_live_account_and_grant(oauth, state):
    client, pair = token_pair(oauth)
    if state == "expired":
        oauth.database.session.execute(
            update(MCPAuth).values(
                refresh_expires_at=datetime.now(UTC) - timedelta(seconds=1)
            )
        )
    else:
        values = {
            "deleted": {"is_deleted": YN.Y},
            "invited": {"status": UserStatus.INVITED},
            "moved": {"company_id": 4},
        }[state]
        oauth.database.session.execute(
            update(User).where(User.user_id == 7).values(**values)
        )
    oauth.database.session.commit()
    assert refresh(oauth, client, pair).status_code == 400


@pytest.mark.parametrize("method", ["client_secret_post", "client_secret_basic"])
def test_confidential_client_secret_is_hashed_and_enforced(oauth, method):
    client = register(oauth, token_endpoint_auth_method=method)
    form = auth_code(oauth, client)
    assert oauth.client.post(OAUTH + "/token", data=form).status_code == 401
    stored = oauth.database.session.get(MCPOAuthClient, client["client_id"])
    assert stored.secret_hash == hash_oauth_token(client["client_secret"])
    assert client["client_secret"] not in str(stored.__dict__)
    headers = {}
    if method == "client_secret_post":
        form["client_secret"] = client["client_secret"]
    else:
        headers["Authorization"] = (
            "Basic "
            + base64.b64encode(
                f"{client['client_id']}:{client['client_secret']}".encode()
            ).decode()
        )
    assert (
        oauth.client.post(OAUTH + "/token", data=form, headers=headers).status_code
        == 200
    )


def test_revocation_is_client_bound_and_idempotent(oauth):
    client, pair = token_pair(oauth)
    other = register(oauth)
    oauth.client.post(
        OAUTH + "/revoke",
        data={"client_id": other["client_id"], "token": pair["refresh_token"]},
    )
    oauth.token = pair["access_token"]
    assert rpc(oauth).status_code == 200
    for _ in range(2):
        response = oauth.client.post(
            OAUTH + "/revoke",
            data={"client_id": client["client_id"], "token": pair["refresh_token"]},
        )
        assert (
            response.status_code == 200
            and response.headers["Cache-Control"] == "no-store"
        )
    assert rpc(oauth).status_code == 401


def test_web_can_list_and_disconnect_own_connections_without_secrets(oauth):
    _, pair = token_pair(oauth)
    headers = {"Authorization": f"Bearer {oauth.web_token}"}
    listing = oauth.client.get(CONNECTIONS, headers=headers)
    assert listing.status_code == 200
    assert (
        pair["access_token"] not in listing.text
        and pair["refresh_token"] not in listing.text
    )
    assert "token_hash" not in listing.text
    current = next(
        item for item in listing.json() if item["client_id"] != "fixture-client"
    )
    assert (
        oauth.client.delete(
            f"{CONNECTIONS}/{current['token_id']}", headers=headers
        ).status_code
        == 204
    )
    oauth.token = pair["access_token"]
    assert rpc(oauth).status_code == 401
    assert oauth.client.get(CONNECTIONS).status_code == 401


def test_user_cannot_disconnect_someone_elses_connection(oauth):
    _, token_id = oauth.database.issue_token(user_id=8)
    headers = {"Authorization": f"Bearer {oauth.web_token}"}
    assert (
        oauth.client.delete(f"{CONNECTIONS}/{token_id}", headers=headers).status_code
        == 404
    )


def test_pat_endpoints_and_old_token_format_are_removed(oauth):
    assert (
        oauth.client.post("/api/v1/mcp-tokens", json={"name": "old"}).status_code == 404
    )
    oauth.token = "heady_mcp_" + secrets.token_urlsafe(32)
    assert rpc(oauth).status_code == 401
    paths = oauth.client.get("/openapi.json").json()["paths"]
    assert "post" not in paths[CONNECTIONS]


def test_wrong_audience_and_rotated_tokens_cannot_access_mcp(oauth):
    oauth.database.session.execute(
        update(MCPAuth).values(resource="https://other.example/mcp")
    )
    oauth.database.session.commit()
    assert rpc(oauth).status_code == 401


def test_schema_and_user_delete_cascade(database):
    ddl = str(CreateTable(MCPAuth.__table__).compile(dialect=postgresql.dialect()))
    assert "CREATE TABLE mcp_auth" in ddl and "JSONB NOT NULL" in ddl
    assert "uq_mcp_auth_refresh_hash" in ddl
    _, token_id = database.issue_token()
    database.session.execute(delete(User).where(User.user_id == 7))
    database.session.commit()
    assert database.session.get(MCPAuth, token_id) is None


def test_duplicate_form_parameters_and_large_bodies_are_rejected(oauth):
    response = oauth.client.post(
        OAUTH + "/token",
        content="client_id=a&client_id=b",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 400
    response = oauth.client.post(
        OAUTH + "/token",
        content="x=" + "a" * 17000,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 413


def test_redis_failure_fails_closed_without_details(oauth, monkeypatch):
    from redis.exceptions import ConnectionError

    monkeypatch.setattr(
        service.redis_client,
        "pipeline",
        Mock(side_effect=ConnectionError("private-error")),
    )
    response = oauth.client.post(
        OAUTH + "/register", json={"redirect_uris": [CALLBACK]}
    )
    assert response.status_code == 503
    assert "private-error" not in response.text


def test_oauth_uploads_chat_attachment_and_rejects_revoked_grant(
    oauth,
    files,
    source,
):
    from app.mcp.tests.test_documents import call, source_ref

    client, pair = token_pair(oauth)
    oauth.token = pair["access_token"]
    uploaded = call(
        oauth, "upload_document", project_id=10, file=source_ref("oauth.txt")
    )
    assert uploaded["structuredContent"]["status"] == "uploaded"
    assert uploaded["structuredContent"]["upload_id"]
    assert len(source.requests) == 1
    oauth.client.post(
        OAUTH + "/revoke",
        data={"client_id": client["client_id"], "token": pair["refresh_token"]},
    )
    denied = rpc(
        oauth,
        "tools/call",
        {
            "name": "upload_document",
            "arguments": {"project_id": 10, "file": source_ref()},
        },
    )
    assert denied.status_code == 401
    assert len(source.requests) == 1


def test_expired_access_can_refresh_without_extending_connection_lifetime(oauth):
    client, pair = token_pair(oauth)
    record = oauth.database.session.scalar(
        select(MCPAuth).where(
            MCPAuth.token_hash == hash_oauth_token(pair["access_token"])
        )
    )
    original_expiry = record.refresh_expires_at
    oauth.database.session.execute(
        update(MCPAuth)
        .where(MCPAuth.token_id == record.token_id)
        .values(
            created_at=datetime.now(UTC) - timedelta(days=1),
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
    )
    oauth.database.session.commit()
    oauth.token = pair["access_token"]
    assert rpc(oauth).status_code == 401
    response = refresh(oauth, client, pair)
    assert response.status_code == 200
    new_record = oauth.database.session.scalar(
        select(MCPAuth).where(
            MCPAuth.token_hash == hash_oauth_token(response.json()["access_token"])
        )
    )
    assert new_record.refresh_expires_at == original_expiry


def test_code_only_client_and_public_oauth_cors(oauth):
    client = register(oauth, grant_types=["authorization_code"])
    response = oauth.client.post(OAUTH + "/token", data=auth_code(oauth, client))
    assert response.status_code == 200
    assert "refresh_token" not in response.json()
    preflight = oauth.client.options(
        OAUTH + "/token",
        headers={
            "Origin": "http://localhost:6274",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,authorization",
        },
    )
    assert preflight.status_code == 204
    assert preflight.headers["Access-Control-Allow-Origin"] == "*"
    assert "Access-Control-Allow-Credentials" not in preflight.headers
    metadata = oauth.client.get(
        "/.well-known/oauth-authorization-server",
        headers={"Origin": "http://localhost:6274"},
    )
    assert metadata.headers["Access-Control-Allow-Origin"] == "*"


def test_consent_context_is_json_and_does_not_enable_public_cors(oauth):
    client = register(oauth, client_name="<script>alert(1)</script>")
    page, _, _ = begin(oauth, client)
    assert page.json()["client_name"] == "<script>alert(1)</script>"
    assert page.headers["content-type"].startswith("application/json")
    assert "Access-Control-Allow-Origin" not in page.headers
    assert "httponly" in page.headers["set-cookie"].lower()
    assert "password" not in page.headers["set-cookie"].lower()
    assert page.headers["cache-control"] == "no-store"


def test_frontend_consent_returns_callback_and_preserves_failed_login_flow(oauth):
    page, _, _ = begin(oauth, register(oauth, client_name="Claude"))
    body = page.json()
    assert body["client_name"] == "Claude"
    assert body["scopes"] == ["documents:read", "documents:upload", "mcp:connect", "offline_access"]
    form = {key: body[key] for key in ("flow_id", "csrf_token")}
    form.update(email=oauth.database.user.email, password="wrong", decision="approve")
    assert oauth.client.post(OAUTH + "/consent", data=form).status_code == 401
    form["password"] = "test-password"
    response = oauth.client.post(OAUTH + "/consent", data=form)
    assert response.status_code == 200
    callback = response.json()["redirect_uri"]
    assert callback.startswith(CALLBACK + "?")
    assert "code" in parse_qs(urlsplit(callback).query)
    assert oauth.client.get(OAUTH + "/consent", params={key: body[key] for key in ("flow_id", "csrf_token")}).status_code == 400


def test_consent_context_requires_browser_cookie_and_csrf(oauth):
    page, _, _ = begin(oauth, register(oauth))
    body = page.json()
    params = {key: body[key] for key in ("flow_id", "csrf_token")}
    assert oauth.client.get(OAUTH + "/consent", params={**params, "csrf_token": "x" * 43}).status_code == 400
    oauth.client.cookies.clear()
    assert oauth.client.get(OAUTH + "/consent", params=params).status_code == 400


def test_frontend_cancel_returns_oauth_denial_without_credentials(oauth):
    page, _, _ = begin(oauth, register(oauth))
    body = page.json()
    form = {key: body[key] for key in ("flow_id", "csrf_token")}
    response = oauth.client.post(OAUTH + "/consent", data={**form, "decision": "deny"})
    assert response.status_code == 200
    callback = urlsplit(response.json()["redirect_uri"])
    assert callback.hostname == "chatgpt.com"
    assert parse_qs(callback.query)["error"] == ["access_denied"]
    assert "code" not in parse_qs(callback.query)


@pytest.mark.parametrize(
    "redirect_uri, origin",
    [
        (CALLBACK + "?provider=heady", "https://chatgpt.com"),
        ("http://localhost:6274/callback", "http://localhost:6274"),
        ("http://[::1]:6274/callback", "http://[::1]:6274"),
    ],
)
@pytest.mark.parametrize("decision", ["approve", "deny"])
def test_consent_policy_allows_only_its_registered_callback_origin(
    oauth, redirect_uri, origin, decision
):
    client = register(oauth, redirect_uris=[redirect_uri])
    page, _, _ = begin(oauth, client, redirect_uri=redirect_uri)
    assert page.status_code == 200
    response = consent(oauth, page, decision=decision)
    assert response.status_code == 303
    callback = urlsplit(response.headers["location"])
    assert f"{callback.scheme}://{callback.netloc}" == origin
    query = parse_qs(callback.query)
    assert query["state"] == ["test-state"]
    if decision == "approve":
        assert "code" in query
    else:
        assert query["error"] == ["access_denied"]


def test_registration_rate_limit_is_enforced(oauth):
    for _ in range(20):
        register(oauth)
    response = oauth.client.post(
        OAUTH + "/register", json={"redirect_uris": [CALLBACK]}
    )
    assert response.status_code == 429
