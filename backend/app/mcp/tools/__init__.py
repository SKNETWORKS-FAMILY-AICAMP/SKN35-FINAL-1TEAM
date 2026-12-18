"""AI 도구에서 /mcp/protocol/로 호출할 MCP 도구를 한곳에 등록한다."""

from mcp.server import MCPServer

from app.mcp.tools.documents import register_tools as register_document_tools
from app.mcp.tools.identity import register_tools as register_identity_tools
from app.mcp.tools.projects import register_tools as register_project_tools
from app.mcp.tools.search import register_tools as register_search_tools


def register_tools(server: MCPServer) -> None:
    """도구 그룹을 추가할 때 이 등록부에만 연결한다. REST api.py와는 별개다."""
    register_identity_tools(server)
    register_project_tools(server)
    register_document_tools(server)
    register_search_tools(server)
