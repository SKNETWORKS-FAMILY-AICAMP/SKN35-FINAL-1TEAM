"""MCP OAuth 엔드포인트와 기존 계정으로 로그인하는 연결 승인 화면."""

import json
import secrets
from html import escape
from urllib.parse import parse_qsl, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import AppError
from app.db.session import SessionDep
from app.mcp_auth import service
from app.mcp_auth.schemas import ClientRegistration, MCPScope
from app.mcp_auth.settings import base_url, issuer_url, resource_url

HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
}
COOKIE_NAME = "mcp_oauth_browser"


class OAuthRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                response = await handler(request)
            except service.OAuthError as exc:
                response = JSONResponse(
                    {"error": exc.error, "error_description": exc.description},
                    status_code=exc.status,
                )
                if exc.status == 401 and exc.error == "invalid_client":
                    response.headers["WWW-Authenticate"] = 'Basic realm="mcp-oauth"'
            except (SQLAlchemyError, RedisError):
                response = JSONResponse(
                    {
                        "error": "temporarily_unavailable",
                        "error_description": "인증 서비스를 사용할 수 없습니다. 잠시 후 다시 시도해주세요.",
                    },
                    status_code=503,
                )
            except AppError:
                response = JSONResponse(
                    {
                        "error": "access_denied",
                        "error_description": "MCP 연결을 승인할 수 없습니다.",
                    },
                    status_code=403,
                )
            response.headers.update(HEADERS)
            return response

        return handle


router = APIRouter(prefix="/oauth", tags=["mcp-oauth"], route_class=OAuthRoute)
discovery_router = APIRouter(tags=["mcp-oauth"], route_class=OAuthRoute)


def policy():
    from app.mcp.server import mcp_app

    return mcp_app.policy


def fields(pairs) -> dict:
    result = {}
    for key, value in pairs:
        if key in result or len(key) > 100 or len(value) > 4000:
            raise service.OAuthError(
                "invalid_request", "중복되거나 너무 긴 OAuth 매개변수입니다."
            )
        result[key] = value
    return result


async def body_bytes(request: Request) -> bytes:
    result = bytearray()
    async for chunk in request.stream():
        result.extend(chunk)
        if len(result) > 16384:
            raise service.OAuthError(
                "invalid_request", "OAuth 요청 크기를 초과했습니다.", 413
            )
    return bytes(result)


async def form_fields(request: Request) -> dict:
    if (
        request.headers.get("content-type", "").split(";")[0].strip()
        != "application/x-www-form-urlencoded"
    ):
        raise service.OAuthError(
            "invalid_request", "application/x-www-form-urlencoded 요청이 필요합니다."
        )
    try:
        return fields(
            parse_qsl(
                (await body_bytes(request)).decode("utf-8"),
                keep_blank_values=True,
                max_num_fields=20,
            )
        )
    except (ValueError, UnicodeError):
        raise service.OAuthError(
            "invalid_request", "잘못된 OAuth 요청입니다."
        ) from None


def address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@discovery_router.get("/.well-known/oauth-protected-resource")
@discovery_router.get("/.well-known/oauth-protected-resource/mcp/protocol")
@discovery_router.get("/.well-known/oauth-protected-resource/mcp/protocol/")
async def resource_metadata():
    return JSONResponse(
        {
            "resource": resource_url(),
            "authorization_servers": [issuer_url()],
            "scopes_supported": [scope.value for scope in MCPScope],
            "bearer_methods_supported": ["header"],
        },
        headers={"Access-Control-Allow-Origin": "*"},
    )


@discovery_router.get("/.well-known/oauth-authorization-server")
@discovery_router.get("/.well-known/oauth-authorization-server/mcp/oauth")
async def authorization_metadata():
    issuer = issuer_url()
    return JSONResponse(
        {
            "issuer": issuer,
            "authorization_endpoint": issuer + "/authorize",
            "token_endpoint": issuer + "/token",
            "registration_endpoint": issuer + "/register",
            "revocation_endpoint": issuer + "/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": [
                "none",
                "client_secret_post",
                "client_secret_basic",
            ],
            "revocation_endpoint_auth_methods_supported": [
                "none",
                "client_secret_post",
                "client_secret_basic",
            ],
            "scopes_supported": [scope.value for scope in MCPScope],
            "authorization_response_iss_parameter_supported": True,
        },
        headers={"Access-Control-Allow-Origin": "*"},
    )


@router.post("/register", status_code=201)
async def register(request: Request, db: SessionDep):
    await service.rate_limit("register", address(request), 20, 3600)
    try:
        body = ClientRegistration.model_validate(json.loads(await body_bytes(request)))
    except (ValidationError, ValueError, UnicodeError):
        raise service.OAuthError(
            "invalid_client_metadata", "OAuth 클라이언트 등록 정보가 올바르지 않습니다."
        ) from None
    return await service.register_client(db, body)


@router.get("/authorize", response_class=HTMLResponse)
async def authorize_page(request: Request, db: SessionDep):
    params = fields(request.query_params.multi_items())
    browser = request.cookies.get(COOKIE_NAME, "")
    if service.RANDOM_PATTERN.fullmatch(browser) is None:
        browser = secrets.token_urlsafe(32)
    flow, csrf, record = await service.prepare_authorization(db, params, browser)
    service.validate_redirect(record["redirect_uri"])
    redirect = urlsplit(record["redirect_uri"])
    callback_origin = f"{redirect.scheme}://{redirect.netloc}"
    scopes = "".join(f"<li>{escape(scope)}</li>" for scope in record["scopes"])
    html = (
        '<!doctype html><html lang="ko"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>헤디 MCP 연결 승인</title><body><main><h1>헤디 MCP 연결 승인</h1>"
        f"<p><strong>{escape(record['client_name'])}</strong> 앱에 아래 권한을 허용합니다.</p>"
        f"<p>연결 대상: {escape(urlsplit(record['redirect_uri']).netloc)}</p><ul>{scopes}</ul>"
        "<p>헤디 계정으로 로그인하고 연결을 승인해주세요.</p>"
        f'<form method="post" action="{escape(issuer_url() + "/authorize", quote=True)}">'
        f'<input type="hidden" name="flow_id" value="{flow}">'
        f'<input type="hidden" name="csrf_token" value="{csrf}">'
        '<label>이메일 <input type="email" name="email" autocomplete="username" required></label>'
        '<label>비밀번호 <input type="password" name="password" autocomplete="current-password" required></label>'
        '<button name="decision" value="approve">로그인 및 연결 승인</button>'
        '<button name="decision" value="deny" formnovalidate>취소</button></form></main></body></html>'
    )
    response = HTMLResponse(
        html,
        headers={
            # Chromium checks form-action on the 303 redirect to the OAuth client too.
            "Content-Security-Policy": (
                f"default-src 'none'; form-action 'self' {callback_origin}; "
                "frame-ancestors 'none'; base-uri 'none'"
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )
    response.set_cookie(
        COOKIE_NAME,
        browser,
        max_age=service.FLOW_TTL,
        httponly=True,
        secure=base_url().startswith("https://"),
        samesite="lax",
        path="/mcp/oauth",
    )
    return response


@router.post("/authorize")
async def authorize_submit(request: Request, db: SessionDep):
    await service.rate_limit("login", address(request), 15, 300)
    form = await form_fields(request)
    callback = await service.approve_authorization(
        db, form, request.cookies.get(COOKIE_NAME, ""), policy()
    )
    return RedirectResponse(callback, status_code=303)


@router.post("/token")
async def token(request: Request, db: SessionDep):
    form = await form_fields(request)
    if len(request.headers.getlist("authorization")) > 1:
        raise service.OAuthError(
            "invalid_client", "클라이언트 인증 헤더는 하나만 허용합니다.", 401
        )
    client = await service.authenticate_client(
        db, form, request.headers.get("authorization")
    )
    if form.get("grant_type") not in client.grant_types:
        raise service.OAuthError(
            "unsupported_grant_type", "클라이언트에 허용되지 않은 토큰 발급 방식입니다."
        )
    if form.get("grant_type") == "authorization_code":
        return await service.exchange_code(db, client, form, policy())
    if form.get("grant_type") == "refresh_token":
        return await service.refresh_tokens(db, client, form, policy())
    raise service.OAuthError(
        "unsupported_grant_type", "지원하지 않는 토큰 발급 방식입니다."
    )


@router.post("/revoke")
async def revoke(request: Request, db: SessionDep):
    form = await form_fields(request)
    if len(request.headers.getlist("authorization")) > 1:
        raise service.OAuthError(
            "invalid_client", "클라이언트 인증 헤더는 하나만 허용합니다.", 401
        )
    client = await service.authenticate_client(
        db, form, request.headers.get("authorization")
    )
    await service.revoke_token(db, client, form.get("token", ""))
    return JSONResponse({})
