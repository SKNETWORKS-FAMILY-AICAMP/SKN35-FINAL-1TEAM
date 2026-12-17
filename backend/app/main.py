import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import api_router
from app.assistant.search import warm_up as warm_up_assistant_search
from app.assistant.tracing import configure_tracing
from app.core.config import settings
from app.core.exceptions import AppError, app_error_handler
from app.db.redis import redis_client
from app.mcp.router import router as mcp_http_router
from app.mcp.routers.oauth import discovery_router
from app.mcp.server import mcp_app, mcp_server
from app.mcp_auth.cors import OAuthPublicCORSMiddleware
from app.mcp_auth.settings import base_url as mcp_public_base_url
from app.notifications.relay import run_relay


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 잘못된 OAuth issuer/resource 설정은 요청을 받기 전에 확인한다.
    mcp_public_base_url()
    # 워커(리마인드 등)가 Redis로 보낸 알림 이벤트를 이 프로세스의 웹소켓 연결로 전달한다.
    relay = asyncio.create_task(run_relay(redis_client))
    # 챗봇 검색 모델(임베딩·재랭커)을 미리 올린다. 수십 초 걸려 기다리지 않고 스레드에서 돌린다 (실패하면 기록만)
    configure_tracing()  # LANGSMITH_TRACING=true면 챗봇 그래프·LLM·검색을 LangSmith에 기록한다
    warm_up = asyncio.create_task(asyncio.to_thread(warm_up_assistant_search))
    try:
        # 마운트된 하위 ASGI 앱의 lifespan은 자동 실행되지 않는다.
        async with mcp_server.session_manager.run():
            yield
    finally:
        warm_up.cancel()  # 스레드는 멈추지 않지만 종료를 기다리지 않게 한다
        relay.cancel()
        with suppress(asyncio.CancelledError):
            await relay
        await redis_client.aclose()


app = FastAPI(title="Company Brain API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,  # refresh 쿠키
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_exception_handler(AppError, app_error_handler)
app.add_middleware(OAuthPublicCORSMiddleware)

app.include_router(api_router)
app.include_router(discovery_router)
app.include_router(mcp_http_router) # MCP용 HTTP API와 AI 클라이언트의 프로토콜 통신을 서로 다른 경로로 등록

app.mount("/mcp/protocol", mcp_app)
