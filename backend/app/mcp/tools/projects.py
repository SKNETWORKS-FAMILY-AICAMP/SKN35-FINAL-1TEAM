"""OAuth 사용자 본인의 프로젝트 조회 도구."""

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp_types import ToolAnnotations

from app.core.exceptions import UnauthorizedError
from app.mcp.middleware import get_mcp_user, require_mcp_scopes
from app.mcp_auth.schemas import MCPScope
from app.projects.schemas import ProjectListResponse
from app.projects.service import get_my_projects


async def list_my_projects(ctx: Context) -> ProjectListResponse:
    """현재 로그인한 사용자가 속한 프로젝트의 ID·이름·진행 상태·생성일·역할을 조회한다.

    '내 프로젝트 목록', '내가 참여한 프로젝트'를 물을 때 사용한다. 사용자 ID를 입력받지
    않고 OAuth 사용자와 같은 회사의 현재 소속 프로젝트만 반환한다. 탈퇴한 프로젝트는
    제외하며 소속 프로젝트가 없으면 빈 목록을 반환한다. 업로드 권한은 필요하지 않다.
    """
    request = ctx.request_context.request
    if request is None:
        raise UnauthorizedError("인증된 MCP HTTP 요청이 필요합니다.")
    require_mcp_scopes(request, MCPScope.CONNECT)
    user = get_mcp_user(request)
    async with request.state.mcp_session_factory() as db:
        return ProjectListResponse(projects=await get_my_projects(db, user))


def register_tools(server: MCPServer) -> None:
    server.add_tool(
        list_my_projects,
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
