"""Authorization Code + PKCE, 토큰 회전 및 연결 폐기. 웹 로그인 검증을 재사용한다."""

import base64
import hashlib
import hmac
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import service as login_service
from app.core.config import settings
from app.core.exceptions import AppError
from app.db.redis import redis_client
from app.mcp_auth import repository
from app.mcp_auth.models import MCPOAuthClient
from app.mcp_auth.schemas import ClientRegistration, MCPScope
from app.mcp_auth.settings import issuer_url, resource_url
from app.mcp_auth.tokens import (
    ACCESS_PREFIX,
    REFRESH_PATTERN,
    REFRESH_PREFIX,
    ensure_active_user,
    hash_oauth_token,
    new_token,
)
from app.organizations import repository as user_repo

FLOW_TTL = 600
CODE_TTL = 120
RANDOM_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
VERIFIER_PATTERN = re.compile(r"[A-Za-z0-9._~-]{43,128}\Z")


class OAuthError(Exception):
    def __init__(self, error: str, description: str, status: int = 400):
        self.error, self.description, self.status = error, description, status
        super().__init__(description)


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def redis_key(kind: str, value: str) -> str:
    return f"mcp:oauth:{kind}:{hashlib.sha256(value.encode()).hexdigest()}"


async def rate_limit(kind: str, address: str, maximum: int, seconds: int) -> None:
    key = redis_key("limit:" + kind, address)
    # 카운터 생성과 최초 TTL 설정을 한 트랜잭션으로 묶는다(Redis 7+ EXPIRE NX).
    async with redis_client.pipeline(transaction=True) as pipeline:
        pipeline.incr(key)
        pipeline.expire(key, seconds, nx=True)
        count, _ = await pipeline.execute()
    if count > maximum:
        raise OAuthError(
            "temporarily_unavailable",
            "요청이 너무 많습니다. 잠시 후 다시 시도해주세요.",
            429,
        )


def scopes_from(value: str | None, allowed: list[str] | None = None) -> list[str]:
    scopes = sorted(set(value.split())) if value else [MCPScope.CONNECT.value]
    valid = set(allowed if allowed is not None else [scope.value for scope in MCPScope])
    if MCPScope.CONNECT.value not in scopes or not set(scopes).issubset(valid):
        raise OAuthError("invalid_scope", "mcp:connect와 허용된 scope를 지정해주세요.")
    return scopes


def require_resource(resource: str | None) -> str:
    if resource is None or resource.rstrip("/") != resource_url().rstrip("/"):
        raise OAuthError("invalid_target", "올바른 MCP resource를 지정해주세요.")
    return resource_url()


def validate_redirect(uri: str) -> None:
    try:
        parts = urlsplit(uri)
        _ = parts.port
        valid = (
            len(uri) <= 2000
            and parts.hostname in settings.MCP_OAUTH_REDIRECT_HOSTS
            and not parts.username
            and not parts.password
            and not parts.fragment
            and (
                parts.scheme == "https"
                or (
                    parts.scheme == "http"
                    and parts.hostname in {"localhost", "127.0.0.1", "::1"}
                )
            )
            and not {"code", "state", "iss", "error"}.intersection(
                dict(parse_qsl(parts.query))
            )
        )
    except ValueError:
        valid = False
    if not valid:
        raise OAuthError(
            "invalid_redirect_uri", "허용된 HTTPS 콜백 주소를 등록해주세요."
        )


async def register_client(db: AsyncSession, body: ClientRegistration) -> dict:
    if (
        not body.client_name.strip()
        or "authorization_code" not in body.grant_types
        or not set(body.grant_types).issubset({"authorization_code", "refresh_token"})
        or body.response_types != ["code"]
    ):
        raise OAuthError(
            "invalid_client_metadata",
            "authorization_code와 refresh_token, code 응답만 지원합니다.",
        )
    for uri in body.redirect_uris:
        validate_redirect(uri)
    scopes = (
        scopes_from(body.scope) if body.scope else [scope.value for scope in MCPScope]
    )
    client_id = secrets.token_urlsafe(24)
    secret = (
        None if body.token_endpoint_auth_method == "none" else secrets.token_urlsafe(32)
    )
    client = MCPOAuthClient(
        client_id=client_id,
        name=body.client_name.strip(),
        redirect_uris=body.redirect_uris,
        auth_method=body.token_endpoint_auth_method,
        grant_types=sorted(set(body.grant_types)),
        secret_hash=hash_oauth_token(secret) if secret else None,
        scopes=scopes,
    )
    db.add(client)
    await db.flush()
    return {
        **body.model_dump(exclude_none=True),
        "client_name": client.name,
        "client_id": client_id,
        "scope": " ".join(scopes),
        "client_id_issued_at": int(datetime.now(UTC).timestamp()),
        **({"client_secret": secret, "client_secret_expires_at": 0} if secret else {}),
    }


async def prepare_authorization(
    db: AsyncSession, params: dict, browser: str
) -> tuple[str, str, dict]:
    client = await repository.get_client(db, params.get("client_id", ""))
    if client is None:
        raise OAuthError("invalid_client", "등록되지 않은 OAuth 클라이언트입니다.")
    redirect = params.get("redirect_uri", "")
    if redirect not in client.redirect_uris:
        raise OAuthError("invalid_request", "등록된 redirect_uri와 일치하지 않습니다.")
    if params.get("response_type") != "code":
        raise OAuthError("unsupported_response_type", "code 응답만 지원합니다.")
    if (
        params.get("code_challenge_method") != "S256"
        or RANDOM_PATTERN.fullmatch(params.get("code_challenge", "")) is None
    ):
        raise OAuthError("invalid_request", "PKCE S256 code_challenge가 필요합니다.")
    record = {
        "client_id": client.client_id,
        "client_name": client.name,
        "redirect_uri": redirect,
        "resource": require_resource(params.get("resource")),
        "scopes": scopes_from(params.get("scope"), client.scopes),
        "code_challenge": params["code_challenge"],
        "state": params.get("state"),
        "company_id": None,
    }
    flow, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    record.update(
        browser_hash=hash_oauth_token(browser), csrf_hash=hash_oauth_token(csrf)
    )
    await redis_client.set(redis_key("flow", flow), json.dumps(record), ex=FLOW_TTL)
    return flow, csrf, record


def callback(record: dict, **values) -> str:
    parts = urlsplit(record["redirect_uri"])
    query = parse_qsl(parts.query) + [
        (key, value)
        for key, value in {
            **values,
            "state": record.get("state"),
            "iss": issuer_url(),
        }.items()
        if value is not None
    ]
    return urlunsplit(parts._replace(query=urlencode(query)))


async def authorization_context(params: dict, browser: str) -> dict:
    flow = params.get("flow_id", "")
    csrf = params.get("csrf_token", "")
    if not all(RANDOM_PATTERN.fullmatch(value) for value in (flow, csrf, browser)):
        raise OAuthError("invalid_request", "승인 요청이 없거나 만료되었습니다.")
    key = redis_key("flow", flow)
    raw = await redis_client.get(key)
    record = json.loads(raw) if raw else None
    if record is None or not (
        hmac.compare_digest(record["browser_hash"], hash_oauth_token(browser))
        and hmac.compare_digest(record["csrf_hash"], hash_oauth_token(csrf))
    ):
        raise OAuthError("invalid_request", "승인 요청이 없거나 만료되었습니다.")
    validate_redirect(record["redirect_uri"])
    return record


async def approve_authorization(
    db: AsyncSession, form: dict, browser: str, policy
) -> str:
    record = await authorization_context(form, browser)
    key = redis_key("flow", form["flow_id"])
    if form.get("decision") == "deny":
        if await redis_client.getdel(key) is None:
            raise OAuthError("invalid_request", "이미 처리한 승인 요청입니다.")
        return callback(record, error="access_denied")
    if form.get("decision") != "approve":
        raise OAuthError("invalid_request", "연결 승인 또는 거절을 선택해주세요.")
    try:
        user = await login_service.authenticate(
            db, form.get("email", ""), form.get("password", "")
        )
        ensure_active_user(user)
        policy.check(user)
    except AppError:
        raise OAuthError(
            "access_denied", "계정 정보를 확인하거나 새 승인 요청을 시작해주세요.", 401
        ) from None
    if await redis_client.getdel(key) is None:
        raise OAuthError("invalid_request", "이미 처리한 승인 요청입니다.")
    code = secrets.token_urlsafe(32)
    record.update(user_id=user.user_id, company_id=user.company_id)
    record.pop("browser_hash")
    record.pop("csrf_hash")
    await redis_client.set(redis_key("code", code), json.dumps(record), ex=CODE_TTL)
    return callback(record, code=code)


async def authenticate_client(
    db: AsyncSession, form: dict, authorization: str | None
) -> MCPOAuthClient:
    client_id = form.get("client_id", "")
    secret, method = (
        form.get("client_secret"),
        "client_secret_post" if "client_secret" in form else "none",
    )
    if authorization:
        from urllib.parse import unquote

        if not authorization.startswith("Basic ") or secret is not None:
            raise OAuthError("invalid_client", "잘못된 클라이언트 인증입니다.", 401)
        try:
            supplied_id, secret = (
                base64.b64decode(authorization[6:], validate=True)
                .decode()
                .split(":", 1)
            )
            supplied_id, secret = unquote(supplied_id), unquote(secret)
            if client_id and client_id != supplied_id:
                raise ValueError
            client_id, method = supplied_id, "client_secret_basic"
        except (ValueError, UnicodeError):
            raise OAuthError(
                "invalid_client", "잘못된 클라이언트 인증입니다.", 401
            ) from None
    client = await repository.get_client(db, client_id)
    if client is None or client.auth_method != method:
        raise OAuthError("invalid_client", "클라이언트 인증에 실패했습니다.", 401)
    if client.auth_method != "none":
        try:
            valid = bool(
                client.secret_hash
                and secret
                and hmac.compare_digest(client.secret_hash, hash_oauth_token(secret))
            )
        except UnicodeError:
            valid = False
        if not valid:
            raise OAuthError("invalid_client", "클라이언트 인증에 실패했습니다.", 401)
    return client


async def grant_user(db, record, policy):
    user = await user_repo.get_active_user_by_id(db, record["user_id"])
    if user is None or user.company_id != record["company_id"]:
        raise OAuthError("invalid_grant", "사용할 수 없는 OAuth 연결입니다.")
    try:
        ensure_active_user(user)
        policy.check(user)
    except AppError:
        raise OAuthError("invalid_grant", "사용할 수 없는 OAuth 연결입니다.") from None
    return user


async def issue_tokens(
    db, client, user, scopes, *, grant_id=None, refresh_expires_at=None
) -> dict:
    now = datetime.now(UTC)
    refresh_allowed = "refresh_token" in client.grant_types
    refresh_expiry = refresh_expires_at or now + (
        timedelta(days=settings.MCP_OAUTH_REFRESH_DAYS)
        if refresh_allowed
        else timedelta(seconds=settings.MCP_OAUTH_ACCESS_SECONDS)
    )
    access_expiry = min(
        now + timedelta(seconds=settings.MCP_OAUTH_ACCESS_SECONDS), refresh_expiry
    )
    access = new_token(ACCESS_PREFIX)
    refresh = new_token(REFRESH_PREFIX) if refresh_allowed else None
    await repository.create_token(
        db,
        grant_id=grant_id or uuid4().hex,
        user_id=user.user_id,
        company_id=user.company_id,
        client_id=client.client_id,
        name=client.name,
        resource=resource_url(),
        scopes=scopes,
        token_hash=hash_oauth_token(access),
        refresh_token_hash=hash_oauth_token(refresh) if refresh else None,
        created_at=now,
        expires_at=access_expiry,
        refresh_expires_at=refresh_expiry,
    )
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": max(1, int((access_expiry - now).total_seconds())),
        **({"refresh_token": refresh} if refresh else {}),
        "scope": " ".join(scopes),
    }


async def exchange_code(db, client, form, policy) -> dict:
    resource = require_resource(form.get("resource"))
    code, verifier = form.get("code", ""), form.get("code_verifier", "")
    if (
        RANDOM_PATTERN.fullmatch(code) is None
        or VERIFIER_PATTERN.fullmatch(verifier) is None
    ):
        raise OAuthError("invalid_grant", "올바른 code와 PKCE verifier가 필요합니다.")
    key = redis_key("code", code)
    raw = await redis_client.get(key)
    record = json.loads(raw) if raw else None
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    if record is None or not (
        record["client_id"] == client.client_id
        and record["redirect_uri"] == form.get("redirect_uri")
        and record["resource"] == resource
        and hmac.compare_digest(record["code_challenge"], challenge)
    ):
        raise OAuthError(
            "invalid_grant", "인증 코드 또는 교환 정보가 올바르지 않습니다."
        )
    user = await grant_user(db, record, policy)
    if await redis_client.getdel(key) is None:
        raise OAuthError("invalid_grant", "이미 사용했거나 만료된 인증 코드입니다.")
    return await issue_tokens(db, client, user, record["scopes"])


async def refresh_tokens(db, client, form, policy) -> dict:
    resource = require_resource(form.get("resource"))
    raw = form.get("refresh_token", "")
    if REFRESH_PATTERN.fullmatch(raw) is None:
        raise OAuthError("invalid_grant", "유효한 갱신 토큰이 필요합니다.")
    record = await repository.get_by_refresh(db, hash_oauth_token(raw))
    now = datetime.now(UTC)
    if (
        record is None
        or record.client_id != client.client_id
        or record.resource != resource
    ):
        raise OAuthError("invalid_grant", "유효한 갱신 토큰이 필요합니다.")
    if record.rotated_at is not None:
        await repository.revoke_grant(db, record.grant_id, now)
        # 재사용 감지로 인한 폐기는 오류 응답에서도 확정한다.
        await db.commit()
        raise OAuthError(
            "invalid_grant", "이미 사용한 갱신 토큰입니다. 다시 연결해주세요."
        )
    if record.revoked_at is not None or utc(record.refresh_expires_at) <= now:
        raise OAuthError("invalid_grant", "만료되거나 폐기된 연결입니다.")
    scopes = (
        scopes_from(form.get("scope"), record.scopes)
        if "scope" in form
        else record.scopes
    )
    user = await grant_user(
        db, {"user_id": record.user_id, "company_id": record.company_id}, policy
    )
    if not await repository.claim_rotation(db, record.token_id, now):
        await repository.revoke_grant(db, record.grant_id, now)
        await db.commit()
        raise OAuthError(
            "invalid_grant", "갱신 토큰이 이미 처리되었습니다. 다시 연결해주세요."
        )
    return await issue_tokens(
        db,
        client,
        user,
        scopes,
        grant_id=record.grant_id,
        refresh_expires_at=utc(record.refresh_expires_at),
    )


async def revoke_token(db, client, raw: str) -> None:
    if not raw.isascii() or len(raw) > 200:
        return
    record = await repository.find_for_revocation(
        db, hash_oauth_token(raw), client.client_id
    )
    if record is not None:
        await repository.revoke_grant(db, record.grant_id, datetime.now(UTC))
