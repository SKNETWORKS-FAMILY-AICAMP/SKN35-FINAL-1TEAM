"""기존 FastAPI에 마운트하는 인증된 Streamable HTTP MCP 서버."""

import os

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from app.core.config import settings
from app.mcp.middleware import MCPAuthMiddleware
from app.mcp.tools import register_tools


def _allowed_values(name: str, defaults: list[str]) -> list[str]:
    """MCP 전용 환경변수가 없으면 로컬 개발용 허용 목록을 사용한다."""
    value = os.environ.get(name)
    if value is None:
        return list(defaults)
    return [item.strip() for item in value.split(",") if item.strip()]


mcp_server = MCPServer(
    name="Heady",
    version="0.1.0",
    instructions=(
        "헤디의 인증된 사용자만 사용하는 서버입니다. whoami로 현재 사용자를 확인합니다. "
        "문서 업로드는 prepare_document_upload로 링크를 발급하고 사용자에게 "
        "upload_page_url을 제공합니다. 사용자가 파일을 보낸 뒤 get_document_upload_status로 "
        "status=uploaded를 확인해야 완료입니다. 업로드는 임시 저장이며 분석·제출은 별도입니다. "
        "다운로드는 list_documents의 headVersionId로 download_document를 호출하고 "
        "반환된 링크를 제공합니다. 파일 전송 링크는 5분간 유효합니다. "
        "사용자의 로컬 파일 경로나 채팅 첨부파일이 서버에 자동 전달된다고 가정하지 않습니다."
    ),
)


register_tools(mcp_server)


# 여러 사용자가 같은 MCP 세션을 공유하지 않도록 요청마다 독립적으로 처리한다.
# SDK 내부 경로를 /로 지정해 최종 주소를 /mcp/protocol/로 만든다.
mcp_http_app = mcp_server.streamable_http_app(
    streamable_http_path="/",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(
        allowed_hosts=_allowed_values(
            "MCP_ALLOWED_HOSTS", ["127.0.0.1:*", "localhost:*", "[::1]:*"]
        ),
        allowed_origins=_allowed_values(
            "MCP_ALLOWED_ORIGINS",
            [
                "http://127.0.0.1:*",
                "http://localhost:*",
                "http://[::1]:*",
                *settings.CORS_ORIGINS,
            ],
        ),
    ),
)

# HTTP 앱을 그대로 내보내거나 추가 경로에 마운트하지 않는다. 모든 MCP 호출은
# initialize·tools/list를 포함해 기존 사용자 인증을 먼저 거친다.
mcp_app = MCPAuthMiddleware(mcp_http_app)
