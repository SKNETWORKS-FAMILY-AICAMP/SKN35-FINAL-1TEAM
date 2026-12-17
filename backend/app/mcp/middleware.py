"""MCP ASGI 앱 전체에 적용하는 HTTP 인증 경계. MCP SDK 의존성은 없다."""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.db.session import SessionLocal
from app.mcp.auth import MCPAccessPolicy, MCPIdentity, authenticate_mcp_user
from app.mcp_auth.schemas import MCPScope
from app.mcp_auth.settings import metadata_url
from app.organizations.models import User

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class MCPAuthMiddleware:
    """조회·도구 목록·도구 실행 등 감싼 앱의 모든 HTTP 요청을 인증한다.

    MCP 앱만 감싼 뒤 마운트해야 한다. 인증용 DB 세션은 하위 앱 실행 전에
    닫으므로 SSE 응답이 길어져도 연결을 점유하지 않는다. 도구의 서비스 호출은
    별도 DB 세션을 사용한다. 인증한 User는 scope['state']['mcp_user']에 둔다.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        policy: MCPAccessPolicy | None = None,
        session_factory: SessionFactory = SessionLocal,
    ) -> None:
        self.app = app
        self.policy = policy or MCPAccessPolicy()
        self.session_factory = session_factory

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            # 이 인증 경계는 HTTP MCP용이다. 지원하지 않는 전송은 열어두지 않는다.
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # 상위 lifespan state가 공유되더라도 사용자 정보는 요청별로 격리한다.
        scope["state"] = dict(scope.get("state", {}))
        scope["state"].pop("mcp_user", None)
        scope["state"].pop("mcp_identity", None)
        try:
            values = Headers(scope=scope).getlist("authorization")
            if len(values) > 1:
                raise UnauthorizedError("Authorization 헤더는 하나만 지정해주세요.")
            async with self.session_factory() as db:
                identity = await authenticate_mcp_user(
                    db, values[0] if values else None, policy=self.policy
                )
                # 사용 시각 기록을 확정한 뒤 인증 세션을 닫는다. commit 실패 시에도
                # 하위 MCP 앱은 실행하지 않는다.
                await db.commit()
        except (UnauthorizedError, ForbiddenError) as exc:
            headers = {"Cache-Control": "no-store"}
            if exc.status_code == 401:
                headers["WWW-Authenticate"] = (
                    f'Bearer resource_metadata="{metadata_url()}", error="invalid_token"'
                )
            response = JSONResponse(
                {"detail": exc.detail}, status_code=exc.status_code, headers=headers
            )
            await response(scope, receive, send)
            return
        except SQLAlchemyError:
            # DB 장애를 접근 허용으로 처리하거나 상세 DB 오류를 노출하지 않는다.
            response = JSONResponse(
                {
                    "detail": "MCP 인증 정보를 확인할 수 없습니다. 잠시 후 다시 시도해주세요."
                },
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )
            await response(scope, receive, send)
            return

        scope["state"]["mcp_user"] = identity.user
        scope["state"]["mcp_identity"] = identity
        scope["state"]["mcp_session_factory"] = self.session_factory
        await self.app(scope, receive, send)


def get_mcp_user(connection: HTTPConnection) -> User:
    """MCP 요청의 인증 사용자를 반환한다. 클라이언트가 보낸 user_id는 쓰지 않는다.

    반환 객체는 인증 세션에서 분리된 읽기용 User다. 서비스에 current_user로
    전달할 수 있지만, 수정/저장이 필요하면 도구의 DB 세션에서 다시 조회한다.
    """
    user = getattr(connection.state, "mcp_user", None)
    if not isinstance(user, User):
        raise UnauthorizedError("MCP 인증이 필요합니다.")
    return user


def require_mcp_scopes(connection: HTTPConnection, *required: MCPScope) -> None:
    """각 MCP 도구에서 필요한 scope를 검사한다. 문서 권한 검사를 대신하지 않는다."""
    identity = getattr(connection.state, "mcp_identity", None)
    if not isinstance(identity, MCPIdentity):
        raise UnauthorizedError("MCP 인증이 필요합니다.")
    if not set(required).issubset(identity.scopes):
        raise ForbiddenError("이 작업에 필요한 MCP 토큰 권한이 없습니다.")
