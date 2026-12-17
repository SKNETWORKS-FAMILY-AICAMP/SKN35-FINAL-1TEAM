"""MCP 다운로드 전송권으로 기존 문서 서비스의 원본 파일을 반환한다."""

from fastapi import APIRouter
from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import ServiceUnavailableError
from app.db.session import SessionDep
from app.documents import service
from app.mcp.transfers import authorize_transfer

router = APIRouter(prefix="/files", tags=["mcp-files"])


@router.get("/downloads/{ticket}", name="mcp_file_download")
async def download_file(ticket: str, db: SessionDep):
    from app.mcp.server import mcp_app

    try:
        identity, transfer = await authorize_transfer(
            db, "download", ticket, policy=mcp_app.policy
        )
    except SQLAlchemyError as exc:
        raise ServiceUnavailableError("파일 전송 인증을 확인할 수 없습니다.") from exc
    response = await service.download_document(
        db, identity.user, version_id=transfer["target_id"]
    )
    response.headers.update(
        {
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        }
    )
    return response
