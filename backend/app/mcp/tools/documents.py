"""기존 문서 서비스를 호출하는 MCP 도구. 파일 본문은 HTTP 전송권으로 주고받는다."""

import json
import logging
from contextlib import asynccontextmanager
from functools import wraps
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, ResourceLink, TextContent, ToolAnnotations
from pydantic import Field

from app.core.exceptions import AppError, UnauthorizedError
from app.documents import service
from app.mcp.middleware import get_mcp_user, require_mcp_scopes
from app.mcp.transfers import get_upload_status, issue_transfer
from app.mcp_tokens.schemas import MCPScope

logger = logging.getLogger(__name__)
PositiveId = Annotated[int, Field(gt=0)]


def _result(data: dict, *, link: ResourceLink | None = None) -> CallToolResult:
    content = [TextContent(type="text", text=json.dumps(data, ensure_ascii=False))]
    if link is not None:
        content.append(link)
    return CallToolResult(content=content, structured_content=data)


def _errors(function):
    @wraps(function)
    async def invoke(*args, **kwargs):
        try:
            return await function(*args, **kwargs)
        except AppError as exc:
            code, message = exc.status_code, exc.detail
        except Exception:
            logger.exception("MCP 문서 도구 실행 실패: %s", function.__name__)
            code, message = (
                503,
                "문서 작업을 처리할 수 없습니다. 잠시 후 다시 시도해주세요.",
            )
        data = {"status_code": code, "message": message}
        return CallToolResult(
            content=[
                TextContent(type="text", text=json.dumps(data, ensure_ascii=False))
            ],
            structured_content=data,
            is_error=True,
        )

    return invoke


@asynccontextmanager
async def _document_context(ctx: Context, scope: MCPScope):
    request = ctx.request_context.request
    if request is None:
        raise UnauthorizedError("인증된 MCP HTTP 요청이 필요합니다.")
    require_mcp_scopes(request, scope)
    user = get_mcp_user(request)
    async with request.state.mcp_session_factory() as db:
        try:
            yield request, db, user
            await db.commit()
        except Exception:
            await db.rollback()
            raise


@_errors
async def list_documents(ctx: Context, project_id: PositiveId) -> CallToolResult:
    """프로젝트에서 열람 가능한 승인된 HEAD 문서와 다운로드용 headVersionId를 조회한다."""
    async with _document_context(ctx, MCPScope.DOCUMENTS_READ) as (_, db, user):
        documents = await service.list_documents(db, user, project_id)
        return _result(
            {"documents": [item.model_dump(mode="json") for item in documents]}
        )


@_errors
async def prepare_document_upload(
    ctx: Context, project_id: PositiveId
) -> CallToolResult:
    """파일 업로드용 5분·1회 HTTP URL을 발급한다. 아직 업로드된 상태가 아니다.

    클라이언트가 upload_url로 multipart/form-data의 file 필드에 실제 파일을 POST해야
    업로드가 완료된다. PAT를 추가 전송하지 않는다. HTTP 응답의 upload_id를 보관한다.
    파일 전송 기능이 없는 Claude/ChatGPT 클라이언트에서는 upload_page_url을 사용자에게
    제공해 파일을 선택하게 하고 get_document_upload_status로 실제 완료를 확인한다.
    파일명·내용·50MB 제한은 기존 문서 서비스에서 검증한다. 문서 분석·제출은 별도다.
    로컬 경로만 전달하거나 URL 발급만으로 업로드 성공이라고 안내하지 않는다.
    """
    async with _document_context(ctx, MCPScope.DOCUMENTS_UPLOAD) as (request, db, user):
        await service.validate_document_upload(db, project_id, user)
        ticket, expires_at = await issue_transfer(
            "upload", request.state.mcp_identity, project_id
        )
        return _result(
            {
                "status": "awaiting_upload",
                "project_id": project_id,
                "upload_url": str(request.url_for("mcp_file_upload", ticket=ticket)),
                "upload_page_url": str(
                    request.url_for("mcp_file_upload_page", ticket=ticket)
                ),
                "transfer_id": ticket,
                "method": "POST",
                "content_type": "multipart/form-data",
                "file_field": "file",
                "max_file_size": service.MAX_FILE_SIZE,
                "expires_at": expires_at.isoformat(),
                "authorization_required": False,
                "message": "파일을 전송한 뒤 HTTP 201 응답을 확인해야 업로드가 완료됩니다.",
            }
        )


@_errors
async def get_document_upload_status(ctx: Context, transfer_id: str) -> CallToolResult:
    """prepare_document_upload의 transfer_id로 실제 업로드 완료와 upload_id를 확인한다.

    사용자가 업로드 페이지에서 파일을 보낸 뒤 호출한다. status가 uploaded인 경우에만
    업로드 완료라고 안내한다. 아직 임시 저장 단계이며 문서 분석·제출 완료가 아니다.
    """
    async with _document_context(ctx, MCPScope.DOCUMENTS_UPLOAD) as (request, db, user):
        result = await get_upload_status(transfer_id, request.state.mcp_identity)
        await service.validate_document_upload(db, result["project_id"], user)
        return _result(result)


@_errors
async def download_document(ctx: Context, version_id: PositiveId) -> CallToolResult:
    """열람 가능한 문서 버전의 5분 다운로드 링크를 반환한다.

    version_id는 list_documents 결과의 headVersionId 등을 사용한다.
    클라이언트가 download_url을 GET하거나 사용자에게 링크를 제공한다. PAT는 보내지
    않는다. GET 시에도 원래 PAT와 문서 권한을 재검증한다. PC에 자동 저장되지는 않는다.
    """
    async with _document_context(ctx, MCPScope.DOCUMENTS_READ) as (request, db, user):
        version, _ = await service.resolve_document_download(
            db, user, version_id=version_id
        )
        ticket, expires_at = await issue_transfer(
            "download", request.state.mcp_identity, version_id
        )
        url = str(request.url_for("mcp_file_download", ticket=ticket))
        return _result(
            {
                "version_id": version_id,
                "filename": version.name,
                "download_url": url,
                "method": "GET",
                "expires_at": expires_at.isoformat(),
                "authorization_required": False,
            },
            link=ResourceLink(
                name=version.name,
                uri=url,
                mime_type="application/octet-stream",
                description="5분간 유효한 문서 다운로드 링크",
            ),
        )


def register_tools(server: MCPServer) -> None:
    for function, read_only in (
        (list_documents, True),
        (prepare_document_upload, False),
        (get_document_upload_status, True),
        (download_document, True),
    ):
        server.add_tool(
            function,
            annotations=ToolAnnotations(
                read_only_hint=read_only,
                destructive_hint=False,
                idempotent_hint=read_only,
                open_world_hint=False,
            ),
        )
