from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp_types import ToolAnnotations
from pydantic import BaseModel

from app.core.exceptions import UnauthorizedError
from app.mcp.middleware import get_mcp_user, require_mcp_scopes
from app.mcp_tokens.schemas import MCPScope
from app.organizations.models import UserLevel


class MCPUserInfo(BaseModel):
    """인증 확인에 필요한 식별 정보만 반환한다. 토큰·이메일·비밀번호는 제외한다."""

    user_id: int
    company_id: int
    user_type: UserLevel


async def whoami(ctx: Context) -> MCPUserInfo:
    """현재 MCP HTTP 요청으로 인증된 사용자의 ID, 회사 ID, 시스템 역할을 조회한다."""
    request = ctx.request_context.request
    if request is None:
        raise UnauthorizedError("인증된 MCP HTTP 요청이 필요합니다.")
    require_mcp_scopes(request, MCPScope.CONNECT)
    user = get_mcp_user(request)
    return MCPUserInfo(
        user_id=user.user_id, company_id=user.company_id, user_type=user.user_type
    )


def register_tools(server: MCPServer) -> None:
    server.add_tool(
        whoami,
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
