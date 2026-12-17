"""OAuth 클라이언트용 공개 교환/discovery 경로에만 credential 없는 CORS를 제공한다."""

from starlette.responses import Response


class OAuthPublicCORSMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        public = path in {
            "/mcp/oauth/register",
            "/mcp/oauth/token",
            "/mcp/oauth/revoke",
        } or path.startswith("/.well-known/oauth-")
        if scope["type"] != "http" or not public:
            await self.app(scope, receive, send)
            return
        if scope["method"] == "OPTIONS":
            await Response(
                status_code=204,
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type, Authorization, MCP-Protocol-Version",
                    "Cache-Control": "no-store",
                },
            )(scope, receive, send)
            return

        async def cors_send(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower()
                    not in {
                        b"access-control-allow-origin",
                        b"access-control-allow-credentials",
                    }
                ] + [(b"access-control-allow-origin", b"*")]
            await send(message)

        await self.app(scope, receive, cors_send)
