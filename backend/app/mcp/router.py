"""MCP에서 사용하는 HTTP API를 /mcp 아래에 모아 등록한다."""

from fastapi import APIRouter

from app.mcp.routers.files import router as files_router
from app.mcp.routers.oauth import router as oauth_router

router = APIRouter(prefix="/mcp")
router.include_router(files_router)
router.include_router(oauth_router)
