"""OAuth로 인증한 문서 도구. 채팅 첨부파일을 직접 받아 기존 문서 서비스로 저장한다."""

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
from app.mcp.attachments import AttachedFile, attached_upload
from app.mcp.auth import authenticate_mcp_transfer
from app.mcp.middleware import get_mcp_user, require_mcp_scopes
from app.mcp.transfers import issue_transfer
from app.mcp_auth.schemas import MCPScope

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
async def upload_document(
    ctx: Context,
    project_id: PositiveId,
    file: AttachedFile,
    filename: Annotated[str, Field(max_length=255)] = "",
) -> CallToolResult:
    """사용자가 채팅에 첨부한 원본 파일을 프로젝트에 직접 업로드한다.

    file은 AI 클라이언트가 제공하는 첨부파일 참조다. 임의 URL·서버 로컬 경로·추출한
    텍스트를 원본 대신 전달하지 않는다. filename은 file_name이 생략된 경우의 원본 파일명이다.
    한 번의 호출에서 파일 수신·검증·저장 후 upload_id와 status=uploaded를 반환한다.
    최대 50MB이며 문서 분석·제출은 별도다. 업로드 페이지나 추가 파일 선택은 필요하지 않다.
    """
    # 외부 파일을 받는 동안 DB 연결을 점유하지 않는다.
    async with _document_context(ctx, MCPScope.DOCUMENTS_UPLOAD) as (_, db, user):
        await service.validate_document_upload(db, project_id, user)
    async with (
        attached_upload(file, filename) as uploaded_file,
        _document_context(ctx, MCPScope.DOCUMENTS_UPLOAD) as (request, db, _),
    ):
        from app.mcp.server import mcp_app

        # 수신 도중 토큰 폐기·만료·scope 변경·회사 이동이 발생했는지 다시 확인한다.
        identity = await authenticate_mcp_transfer(
            db,
            request.state.mcp_identity.token_id,
            required_scope=MCPScope.DOCUMENTS_UPLOAD,
            policy=mcp_app.policy,
        )
        await db.commit()
        result = await service.upload_document_file(
            db, uploaded_file, project_id, identity.user
        )
        return _result(
            {
                "status": "uploaded",
                "project_id": project_id,
                **result.model_dump(),
                "message": "첨부파일을 임시 저장했습니다. 문서 분석·제출은 별도입니다.",
            }
        )


@_errors
async def download_document(ctx: Context, version_id: PositiveId) -> CallToolResult:
    """열람 가능한 문서 버전의 5분 다운로드 링크를 반환한다.

    version_id는 list_documents 결과의 headVersionId 등을 사용한다.
    클라이언트가 download_url을 GET하거나 사용자에게 링크를 제공한다. OAuth 토큰을
    링크에 추가하지 않는다. GET 시에도 토큰과 문서 권한을 재검증한다.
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
        (upload_document, False),
        (download_document, True),
    ):
        server.add_tool(
            function,
            annotations=ToolAnnotations(
                read_only_hint=read_only,
                destructive_hint=False,
                idempotent_hint=read_only,
                open_world_hint=function is upload_document,
            ),
            meta={"openai/fileParams": ["file"]}
            if function is upload_document
            else None,
        )
