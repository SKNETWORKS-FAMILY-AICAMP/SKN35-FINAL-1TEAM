"""OAuth로 인증한 문서 도구. 채팅 첨부파일을 직접 받아 기존 문서 서비스로 저장한다."""

import json
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import partial, wraps
from typing import Annotated

import anyio
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, ResourceLink, TextContent, ToolAnnotations
from pydantic import Field

from app.assistant.tools import queries as assistant_queries
from app.audit.documents import (
    record_approve,
    record_reject,
    record_upload,
    record_view,
)
from app.core.enums import (
    ApprovalStatus,
    AuditChannel,
    DocumentGrade,
    ProjectMemberRole,
)
from app.core.exceptions import AppError, UnauthorizedError
from app.documents import service, upload_service
from app.documents.schemas import ApprovalRequest
from app.mcp import analysis as document_analysis
from app.mcp.analysis import AnalysisParameters
from app.mcp.attachments import (
    AttachedFile,
    AttachmentURLRejected,
    InlineAttachedFile,
    attached_upload,
    inline_upload,
)
from app.mcp.auth import authenticate_mcp_transfer
from app.mcp.middleware import get_mcp_user, require_mcp_scopes
from app.mcp.transfers import issue_transfer
from app.mcp_auth.schemas import MCPScope
from app.projects import service as project_service
from app.safety.guardrails.doc_guard.exceptions import FileRejectedError
from app.safety.guardrails.doc_guard.file_guard import ALLOWED_EXTENSIONS

logger = logging.getLogger(__name__)
PositiveId = Annotated[int, Field(gt=0)]


def _result(
    data: dict, *, link: ResourceLink | None = None, is_error: bool = False
) -> CallToolResult:
    content = [TextContent(type="text", text=json.dumps(data, ensure_ascii=False))]
    if link is not None:
        content.append(link)
    return CallToolResult(content=content, structured_content=data, is_error=is_error)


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
        data = {
            "status": "failed",
            "stage": function.__name__,
            "status_code": code,
            "message": message,
        }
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
async def list_upload_projects(ctx: Context) -> CallToolResult:
    """사용자가 업로드할 수 있는 소속 프로젝트의 실제 ID·이름·역할을 조회한다.

    업로드 요청에서 project_id를 모르면 먼저 호출한다. 프로젝트 이름을 결과와 대조하고,
    여러 후보이거나 대상이 불명확하면 사용자에게 선택을 요청한다. ID를 만들어내지 않는다.
    """
    async with _document_context(ctx, MCPScope.DOCUMENTS_UPLOAD) as (_, db, user):
        projects = await project_service.get_my_projects(db, user)
        return _result(
            {"projects": [item.model_dump(mode="json") for item in projects]}
        )


@_errors
async def get_document_upload_options(
    ctx: Context, project_id: PositiveId
) -> CallToolResult:
    """선택한 프로젝트의 파일 업로드·문서 분석에 필요한 인자와 선택지를 조회한다.

    upload_document의 analysis에 팀·승인자·신규/기존 문서 선택을 전달하면 분석도 시작한다. 여러 선택지가
    있으면 사용자 의도를 확인하고, 파일 참조가 없으면 파일 첨부를 요청한다.
    """
    async with _document_context(ctx, MCPScope.DOCUMENTS_UPLOAD) as (request, db, user):
        project, member = await project_service.get_my_project(db, user, project_id)
        teams = await project_service.get_project_teams(db, user, project_id)
        approvers = await project_service.get_approver_candidates(db, user, project_id)
        team_options = [
            {"project_team_id": team.project_team_id, "name": team.name}
            for team in teams
            if project_service.can_upload(project, member, team.project_team_id)
        ]
        if member.role == ProjectMemberRole.PM:
            team_options.insert(0, {"project_team_id": None, "name": "PM 문서"})
        readable = MCPScope.DOCUMENTS_READ in request.state.mcp_identity.scopes
        documents = (
            await service.list_documents(db, user, project_id) if readable else []
        )
        return _result(
            {
                "project": {"project_id": project_id, "name": project.name},
                "upload": {
                    "tool": "upload_document",
                    "required_fields": ["project_id", "file"],
                    "optional_fields": ["filename", "analysis"],
                    "arguments": {"project_id": project_id},
                    "file_source": "host_attachment",
                    "max_file_size_bytes": upload_service.MAX_FILE_SIZE,
                    "allowed_extensions": sorted(ALLOWED_EXTENSIONS),
                    "result": "analysis_workflow",
                    "expires_in_seconds": upload_service.UPLOAD_TTL,
                },
                "web_analysis": {
                    "available_via_mcp": True,
                    "upload_parameter": "analysis",
                    "resume_tool": "analyze_uploaded_document",
                    "result_tool": "get_document_analysis",
                    "document_mode_options": ["new", "existing"],
                    "input_schema": AnalysisParameters.model_json_schema(),
                    "required_fields": ["upload_id", "project_id", "to_user_id"],
                    "conditionally_required_fields": {
                        "project_team_id": "PM 외에는 소속 팀 ID가 필요합니다.",
                        "document_id": "기존 문서의 새 버전이면 base_version_id와 함께 필요합니다.",
                        "base_version_id": "기존 문서의 현재 승인된 HEAD 버전 ID입니다.",
                    },
                    "team_rule": "PM만 팀 없이 제출 가능하며, 다른 역할은 소속 팀을 지정합니다.",
                    "project_team_options": team_options,
                    "self_approval": approvers.self_approval,
                    "self_project_member_id": member.project_member_id,
                    "approver_options": [
                        {"to_user_id": item.project_member_id, "name": item.name}
                        for item in approvers.approvers
                    ],
                    "to_user_id_type": "project_member_id (user_id가 아님)",
                    "document_grade_options": [grade.value for grade in DocumentGrade],
                    "default_document_grade": DocumentGrade.PROJECT_PRIVATE.value,
                    "new_document": {"document_id": None, "base_version_id": None},
                    "existing_document_options": [
                        {
                            "document_id": item.documentId,
                            "base_version_id": item.headVersionId,
                            "project_team_id": item.projectTeamId,
                            "name": item.name,
                            "approval_policy": item.approvalPolicy,
                            "self_approval_allowed": approvers.self_approval
                            or item.approvalPolicy == "SKIP",
                        }
                        for item in documents
                        if not item.pending
                        and project_service.can_upload(
                            project, member, item.projectTeamId
                        )
                    ],
                    "existing_documents_require_scope": None
                    if readable
                    else "documents:read",
                    "optional_fields": ["name", "document_grade"],
                },
                "approval_submission": {
                    "tool": "request_document_approval",
                    "required_scope": MCPScope.DOCUMENTS_SUBMIT.value,
                    "required_fields": ["analysis_id", "teams"],
                    "optional_fields": ["exclude_reason", "summary_override"],
                    "approver_source": "분석 시 선택한 to_user_id (project_member_id)",
                    "policy": "사용자가 승인 요청을 지시한 경우 호출합니다. 자기 승인·승인 생략·경미한 변경은 기존 정책에 따라 즉시 반영됩니다.",
                },
                "selection_policy": "ID를 추측하지 않습니다. missing_fields의 질문을 사용자에게 전달하고 같은 upload_id로 재개합니다. processing이면 get_document_analysis로 이어서 조회하고 completed일 때만 전체 분석 완료를 안내합니다. 승인 요청 지시가 있으면 결과를 확인하고 request_document_approval로 이어갑니다.",
            }
        )


@_errors
async def list_documents(ctx: Context, project_id: PositiveId) -> CallToolResult:
    """프로젝트에서 열람 가능한 승인된 HEAD 문서와 다운로드용 headVersionId를 조회한다."""
    async with _document_context(ctx, MCPScope.DOCUMENTS_READ) as (_, db, user):
        documents = await service.list_documents(db, user, project_id)
        return _result(
            {"documents": [item.model_dump(mode="json") for item in documents]}
        )


@_errors
async def list_pending_approval_requests(
    ctx: Context, project_id: PositiveId | None = None
) -> CallToolResult:
    """현재 로그인한 승인권자에게 지정된 승인 대기 문서 목록을 조회한다.

    '내가 승인할 문서', '내 승인 대기 목록'에 사용한다. project_id를 생략하면 소속 프로젝트
    전체를 조회한다. 특정 프로젝트를 지정할 때는 list_my_projects의 실제 ID를 사용한다.
    승인권자 ID는 OAuth 사용자로 결정하며 다른 사람의 대기 목록은 조회하지 않는다.
    각 요청의 version_id로 get_document_version_detail을 호출해 제출본과 변경 내용을 조회한다.
    approval_id는 승인 요청 ID다. 목록이 비어 있으면 현재 승인 대기 건이 없다고 안내한다.
    조회만 수행하며 승인·반려·읽음 처리나 알림 발송은 하지 않는다.
    """
    async with _document_context(ctx, MCPScope.DOCUMENTS_READ) as (request, db, _):
        identity = await _live_identity(request, db, MCPScope.DOCUMENTS_READ)
        user = identity.user
        if project_id is None:
            projects = await project_service.get_my_projects(db, user)
        else:
            project, _ = await project_service.get_my_project(db, user, project_id)
            projects = [project]
        requests = []
        for project in projects:
            pending = await service.list_pending_approval_requests(
                db, project.project_id, user
            )
            requests.extend(
                {
                    **item.model_dump(mode="json"),
                    "project_id": project.project_id,
                    "project_name": project.name,
                }
                for item in pending
            )
        # 여러 프로젝트를 모은 경우에도 최신 요청부터 일관되게 보여준다.
        requests.sort(
            key=lambda item: (item["requested_at"], item["approval_id"]), reverse=True
        )
        return _result(
            {
                "requests": requests,
                "total": len(requests),
                "detail_tool": "get_document_version_detail",
                "detail_id_field": "version_id",
            }
        )


@_errors
async def list_my_approval_requests(
    ctx: Context,
    project_id: PositiveId | None = None,
    document_name: Annotated[str | None, Field(max_length=255)] = None,
    status: ApprovalStatus | None = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
) -> CallToolResult:
    """본인이 제출한 문서 승인 요청의 현재 상태를 DB에서 직접 조회한다.

    '내가 승인 요청한 문서 승인됐어?', '내 제출본 상태', '내 문서 반려 사유'에는
    ask_head_documents보다 이 도구를 우선 사용한다. documents:read 권한만 필요하다.
    project_id를 생략하면 현재 소속 프로젝트 전체를 조회한다. document_name은 문서명
    부분 일치이며 status는 APPROVED/PENDING/REJECTED/CANCELED로 필터링한다.
    제출자 ID는 OAuth 사용자로 결정한다. 다른 사람의 요청이나 분석만 한 파일은 조회하지 않는다.
    요청한 version_id의 approval_status를 안내한다. APPROVED는 그 제출본이 승인됐다는 뜻이며
    현재 HEAD인지 여부를 뜻하지 않는다. version_number가 null이면 확정 버전 번호가 없다.
    최신 요청부터 최대 limit건을 반환한다. count는 반환 건수이며 전체 건수가 아니다.
    has_more=true면 일부 결과만 반환됐다고 안내하고 프로젝트·문서명·상태로 범위를 좁힌다.
    빈 목록은 조건에 맞는 본인 요청이 없다는 뜻이며 반려·미승인이라고 추측하지 않는다.
    LLM·RAG를 사용하지 않으며 승인·반려·알림 읽음 상태를 변경하지 않는다.
    """
    if document_name is not None:
        document_name = document_name.strip()
        if not document_name:
            raise AppError("검색할 문서명을 입력해주세요.")

    def timestamp(value: datetime | None) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat()

    labels = {
        ApprovalStatus.APPROVED: "승인",
        ApprovalStatus.PENDING: "승인 대기",
        ApprovalStatus.REJECTED: "반려",
        ApprovalStatus.CANCELED: "취소",
    }
    async with _document_context(ctx, MCPScope.DOCUMENTS_READ) as (request, db, _):
        identity = await _live_identity(request, db, MCPScope.DOCUMENTS_READ)
        user = identity.user
        if project_id is None:
            projects = await project_service.get_my_projects(db, user)
        else:
            project, _ = await project_service.get_my_project(db, user, project_id)
            projects = [project]
        requests = []
        for project in projects:
            rows = await assistant_queries.list_my_submissions(
                db,
                user,
                project.project_id,
                document_name=document_name,
                status=status,
                limit=limit + 1,
            )
            for approval, version, approver_name in rows:
                requests.append(
                    {
                        "project_id": project.project_id,
                        "project_name": project.name,
                        "document_id": version.document_id,
                        "document_name": version.name,
                        "version_id": version.version_id,
                        "version_number": version.version_number,
                        "approval_id": approval.approval_id,
                        "approval_status": approval.status.value,
                        "approval_status_label": labels[approval.status],
                        "is_approved": approval.status == ApprovalStatus.APPROVED,
                        "approver": approver_name,
                        "reject_reason": approval.reject_reason,
                        "requested_at": timestamp(approval.created_at),
                        "decided_at": timestamp(approval.decided_at),
                    }
                )
        requests.sort(
            key=lambda item: (item["requested_at"], item["approval_id"]), reverse=True
        )
        return _result(
            {
                "requests": requests[:limit],
                "count": min(len(requests), limit),
                "limit": limit,
                "has_more": len(requests) > limit,
            }
        )


@_errors
async def get_document_version_detail(
    ctx: Context, version_id: PositiveId
) -> CallToolResult:
    """열람 가능한 제출본의 상세 정보와 DB에 저장된 변경 분석을 조회한다.

    승인권자는 list_pending_approval_requests의 version_id를 사용한다. list_documents의
    headVersionId로 승인된 HEAD도 조회할 수 있다. Redis 임시 analysis_id나 approval_id를
    version_id로 전달하지 않는다. 본인의 업로드 분석 진행 조회는 get_document_analysis다.
    문서명·제출자·승인권자·승인 상태·요약·변경 전후·변경 보기·덮어쓰기 경고·영향 팀을 반환한다.
    status=COMPLETED는 저장된 분석 상태이며 승인 여부는 approval_status로 판단한다.
    version_number가 null이면 아직 확정 버전 번호가 없는 제출본이다. 새 문서는 비교할 이전
    버전이 없어 changes가 비어 있을 수 있다. 없는 결과나 전체 본문을 추측하지 않는다.
    저장 분석이 없는 예전 버전은 오류를 안내한다. 재분석·승인·반려·알림 발송은 하지 않는다.
    """
    async with _document_context(ctx, MCPScope.DOCUMENTS_READ) as (request, db, _):
        identity = await _live_identity(request, db, MCPScope.DOCUMENTS_READ)
        result = await service.get_version_analysis(db, version_id, identity.user)
        await record_view(db, identity.user, {}, result, channel=AuditChannel.MCP)
        return _result(result.model_dump(mode="json", by_alias=True))


@_errors
async def upload_document(
    ctx: Context,
    project_id: PositiveId,
    file: AttachedFile,
    filename: Annotated[str, Field(max_length=255)] = "",
    analysis: AnalysisParameters | None = None,
) -> CallToolResult:
    """첨부 원본의 가드레일 검사·저장부터 문서 분석·영향 팀 판정·3줄 요약까지 시작한다.

    file은 download_url/file_id를 포함한 첨부파일 객체다. openai/fileParams를 지원하는
    클라이언트에서만 첨부파일 경로가 전송 계층을 통해 객체로 변환된다.
    Claude 등 이 전송 계층을 지원하지 않는 클라이언트는 이 도구에 경로를 전달하지 않는다.
    원본 바이트를 읽고 전송할 수 있다면 upload_document_from_claude를 사용한다.
    파일 참조나 Base64를 추측하거나 추출 텍스트로 대체하지 않는다.
    filename은 file_name이 생략된 경우의 원본 파일명이다.
    analysis는 get_document_upload_options로 확인한 웹 분석 API의 선택값이다. document_mode는
    new 또는 existing이며 의도가 모호하면 묻는다. 필요한 선택이 없으면 workflow_status=needs_input과
    missing_fields를 반환한다. 사용자 답변 후 analyze_uploaded_document로 재개하고 파일을 다시 올리지 않는다.
    status=processing이면 get_document_analysis를 반복 호출해 실제 결과와 실패 사유를 안내한다.
    최대 50MB다. completed는 분석 결과 준비 상태이며 승인 요청·자동 반영은 하지 않는다.
    프로젝트 ID가 불명확하면 list_upload_projects와 get_document_upload_options로 조회하고
    대상이 모호하면 사용자에게 물어본다. file 참조를 추측하거나 만들어내지 않는다.
    """
    return await _upload_document(ctx, project_id, file, filename, analysis)


@_errors
async def upload_document_from_claude(
    ctx: Context,
    project_id: PositiveId,
    file: InlineAttachedFile,
    analysis: AnalysisParameters | None = None,
) -> CallToolResult:
    """Claude 등 파일 전송 메타데이터 미지원 클라이언트의 원본 Base64 업로드.

    원본 파일을 읽고 그 바이트를 인코딩해 실제 도구 인자로 보낼 수 있는 환경에서만 사용한다.
    file.content_base64에는 원본 전체의 표준 Base64, file.file_name에는 원본 파일명을 넣는다.
    /mnt/user-data/attachments 경로 자체, 추출 텍스트, 추측한 Base64는 받지 않는다.
    원본 최대 2MiB이며 호스트의 도구 인자 크기 한도가 더 작을 수 있다.
    커스텀 커넥터가 원본 바이트를 전달할 수 없으면 업로드 불가를 안내한다.
    analysis는 upload_document와 동일하며 get_document_upload_options로 선택값을 확인한다.
    업로드 후 분석 조회와 승인 요청은 기존 도구를 사용한다. 자동 승인은 하지 않는다.
    """
    return await _upload_document(ctx, project_id, file, "", analysis)


async def _upload_document(
    ctx: Context,
    project_id: int,
    file: AttachedFile | InlineAttachedFile,
    filename: str,
    analysis: AnalysisParameters | None,
) -> CallToolResult:
    # 외부 파일을 받는 동안 DB 연결을 점유하지 않는다.
    async with _document_context(ctx, MCPScope.DOCUMENTS_UPLOAD) as (_, db, user):
        await service.validate_document_upload(db, project_id, user)
    stage = "attachment"
    try:
        async with (
            (
                inline_upload(file)
                if isinstance(file, InlineAttachedFile)
                else attached_upload(file, filename)
            ) as uploaded_file,
            _document_context(ctx, MCPScope.DOCUMENTS_UPLOAD) as (request, db, _),
        ):
            identity = await _live_identity(request, db)
            await db.commit()
            stage = "upload"
            result = await service.upload_document_file(
                db, uploaded_file, project_id, identity.user
            )
    except AppError as exc:
        if isinstance(exc, FileRejectedError):
            stage = "guardrail"
        diagnostics = (
            {"error_code": exc.error_code, "received_host": exc.received_host}
            if isinstance(exc, AttachmentURLRejected)
            else {}
        )
        return _result(
            {
                "status": "failed",
                "stage": stage,
                "status_code": exc.status_code,
                "message": exc.detail,
                "approval_requested": False,
                **diagnostics,
            },
            is_error=True,
        )
    return await _analyze_uploaded(ctx, project_id, result.upload_id, analysis)


async def _live_identity(request, db, scope=MCPScope.DOCUMENTS_UPLOAD):
    from app.mcp.server import mcp_app

    return await authenticate_mcp_transfer(
        db,
        request.state.mcp_identity.token_id,
        required_scope=scope,
        policy=mcp_app.policy,
    )


async def _analyze_uploaded(ctx, project_id, upload_id, analysis):
    try:
        async with _document_context(ctx, MCPScope.DOCUMENTS_UPLOAD) as (
            request,
            db,
            _,
        ):
            identity = await _live_identity(request, db)
            data = await document_analysis.analyze_upload(
                db,
                identity.user,
                project_id,
                upload_id,
                analysis,
                can_read=MCPScope.DOCUMENTS_READ in identity.scopes,
            )
            return _result(
                {"project_id": project_id, **data}, is_error=data["status"] == "failed"
            )
    except AppError as exc:
        return _result(
            {
                "status": "failed",
                "stage": "analysis_parameters",
                "upload_id": upload_id,
                "status_code": exc.status_code,
                "message": exc.detail,
                "approval_requested": False,
            },
            is_error=True,
        )
    except Exception:
        logger.exception("MCP 업로드 후 분석 시작 실패")
        return _result(
            {
                "status": "failed",
                "stage": "analysis_start",
                "upload_id": upload_id,
                "status_code": 503,
                "message": "파일은 저장했지만 분석을 시작하지 못했습니다. 같은 upload_id로 잠시 후 다시 시도해주세요.",
                "approval_requested": False,
            },
            is_error=True,
        )


@_errors
async def analyze_uploaded_document(
    ctx: Context,
    project_id: PositiveId,
    upload_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")],
    analysis: AnalysisParameters | None = None,
) -> CallToolResult:
    """파일 재업로드 없이 누락한 선택을 보완하여 분석을 시작하거나 기존 분석을 조회한다.

    upload_document의 upload_id를 사용한다. analysis에는 new/existing, 팀·승인 후보·문서 ID를
    전달한다. 같은 파일의 같은 조건은 기존 분석을 재사용한다. 승인 요청은 보내지 않는다.
    processing이면 get_document_analysis로 이어가며, 실패·누락 정보를 사용자에게 안내한다.
    """
    return await _analyze_uploaded(ctx, project_id, upload_id, analysis)


@_errors
async def get_document_analysis(
    ctx: Context,
    analysis_id: Annotated[int, Field(gt=0, le=2**52 - 1)],
    wait_seconds: Annotated[int, Field(ge=0, le=20)] = 10,
) -> CallToolResult:
    """본인의 문서 검사·변경 분석·영향 팀·3줄 요약 진행 상태와 결과를 조회한다.

    processing이면 next_action에 따라 다시 호출한다. completed일 때 결과를 보여주고,
    completed_with_errors는 성공한 부분과 issues를 함께 안내한다. failed의 message는
    실제 검사·분석 실패 사유다. 결과를 만들어내지 않는다. 조회 자체는 승인 요청을 보내지 않는다.
    사용자가 승인 요청을 지시했다면 결과 확인 후 request_document_approval로 이어간다.
    조회는 분석을 다시 등록하지 않으며 최대 wait_seconds 동안만 기다린다.
    """
    deadline = anyio.current_time() + wait_seconds
    while True:
        async with _document_context(ctx, MCPScope.DOCUMENTS_UPLOAD) as (
            request,
            db,
            _,
        ):
            identity = await _live_identity(request, db)
            data = await document_analysis.review_progress(
                db,
                identity.user,
                analysis_id,
                can_read=MCPScope.DOCUMENTS_READ in identity.scopes,
            )
        remaining = deadline - anyio.current_time()
        if data["status"] != "processing" or remaining <= 0:
            return _result(data, is_error=data["status"] == "failed")
        # 워커를 기다리는 동안 DB 연결은 보유하지 않는다. 매 조회 때 권한을 다시 검사한다.
        await anyio.sleep(min(2, remaining))


@_errors
async def request_document_approval(
    ctx: Context,
    analysis_id: Annotated[int, Field(gt=0, le=2**52 - 1)],
    teams: list[str],
    exclude_reason: str = "",
    summary_override: Annotated[str, Field(max_length=500)] = "",
    confirm_no_impact: bool = False,
) -> CallToolResult:
    """분석한 제출본을 지정 승인권자에게 보내고 기존 헤디 승인 요청 알림을 생성한다.

    documents:submit 권한과 사용자의 승인 요청 지시가 필요하다. analysis_id는 업로드/분석
    결과의 임시 ID이며 DB version_id가 아니다. 승인권자는 분석 시 선택한 to_user_id를 사용한다.
    먼저 get_document_analysis로 결과를 확인한다. teams에는 사용자가 선택한 프로젝트 영향 팀
    이름을 중복 없이 전달한다 (대상 없음은 []). 제외 사유는 선택이며 summary_override가 비어
    있으면 기존 AI 요약을 사용한다. 부분 실패 시 issues를 안내하고 필요한 요약을 직접 입력한다.
    자기 승인·승인 생략·경미한 변경은 웹과 동일하게 즉시 HEAD에 반영될 수 있다.
    영향 팀 판정이 실패했으면(impact.teamsError) AI 제안이 없으므로 사용자에게 알릴 팀을 물어 teams에
    넣는다. 사용자가 영향 팀이 없다고 직접 확인한 경우에만 teams=[]와 confirm_no_impact=true로 보낸다.
    같은 analysis_id와 같은 인자의 재시도는 기존 승인 요청을 반환하며 알림을 중복 생성하지 않는다.
    """
    async with _document_context(ctx, MCPScope.DOCUMENTS_SUBMIT) as (request, db, _):
        identity = await _live_identity(request, db, MCPScope.DOCUMENTS_SUBMIT)
        # 업로드 권한과 제출 권한은 별개다. 기존 문서 결과의 열람 권한도 유지한다.
        await document_analysis.review_progress(
            db,
            identity.user,
            analysis_id,
            can_read=MCPScope.DOCUMENTS_READ in identity.scopes,
        )
        response = await service.request_document_approval(
            db,
            analysis_id,
            ApprovalRequest(
                teams=teams,
                excludeReason=exclude_reason,
                summaryOverride=summary_override,
                confirmNoImpact=confirm_no_impact,
            ),
            identity.user,
            before_commit=partial(record_upload, db, identity.user, {}, channel=AuditChannel.MCP),
        )
        message = {
            ApprovalStatus.PENDING: "지정 승인권자에게 승인 요청을 보내고 알림을 생성했습니다.",
            ApprovalStatus.APPROVED: "문서가 승인되어 HEAD에 반영되었습니다. approval_mode를 확인해주세요.",
        }.get(response.status, "기존 승인 요청의 현재 상태를 반환합니다.")
        return _result(
            {
                **response.model_dump(mode="json"),
                "approval_requested": True,
                "message": message,
            }
        )


@_errors
async def approve_document(ctx: Context, approval_id: PositiveId) -> CallToolResult:
    """지정 승인권자가 승인 대기 요청을 승인하고 문서를 HEAD에 반영한다.

    documents:approve 권한과 사용자의 명시적인 승인 지시가 필요하다.
    list_pending_approval_requests의 approval_id를 사용한다 (version_id·analysis_id가 아니다).
    먼저 get_document_version_detail로 제출본과 변경점·덮어쓰기 경고를 확인한다.
    현재 지정 승인권자와 역할·소속을 재검사하며 이미 처리된 요청은 충돌 오류를 반환한다.
    기존 웹과 같은 결과·영향 팀 알림을 발송한다.
    """
    async with _document_context(ctx, MCPScope.DOCUMENTS_APPROVE) as (request, db, _):
        identity = await _live_identity(request, db, MCPScope.DOCUMENTS_APPROVE)
        response = await service.approve_document(
            db, approval_id, identity.user,
            before_commit=partial(record_approve, db, identity.user, {}, channel=AuditChannel.MCP),
        )
        return _result(
            {
                **response.model_dump(mode="json"),
                "message": "문서를 승인하여 HEAD에 반영했습니다.",
            }
        )


@_errors
async def reject_document(
    ctx: Context,
    approval_id: PositiveId,
    reject_reason: Annotated[str, Field(min_length=1)],
) -> CallToolResult:
    """지정 승인권자가 승인 대기 요청을 사유와 함께 반려한다.

    documents:approve 권한과 사용자의 명시적인 반려 지시가 필요하다.
    list_pending_approval_requests의 approval_id를 사용하며 먼저 상세·변경점을 확인한다.
    reject_reason은 사용자가 지정한 반려 사유이며 비어 있거나 공백뿐이면 거절한다.
    사유가 없으면 사용자에게 물어보고 임의로 만들지 않는다.
    기존 웹의 권한 검사·파일 정리·결과 알림을 재사용한다. 기존 HEAD는 유지한다.
    이미 처리된 요청은 충돌 오류를 반환한다.
    """
    async with _document_context(ctx, MCPScope.DOCUMENTS_APPROVE) as (request, db, _):
        identity = await _live_identity(request, db, MCPScope.DOCUMENTS_APPROVE)
        response = await service.reject_document(
            db, approval_id, reject_reason, identity.user,
            before_commit=partial(record_reject, db, identity.user, {}, channel=AuditChannel.MCP),
        )
        return _result(
            {
                **response.model_dump(mode="json"),
                "message": "문서를 반려하고 결과 알림을 생성했습니다.",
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
        (list_upload_projects, True),
        (get_document_upload_options, True),
        (list_documents, True),
        (list_pending_approval_requests, True),
        (list_my_approval_requests, True),
        (get_document_version_detail, True),
        (upload_document, False),
        (upload_document_from_claude, False),
        (analyze_uploaded_document, False),
        (get_document_analysis, True),
        (request_document_approval, False),
        (approve_document, False),
        (reject_document, False),
        (download_document, True),
    ):
        server.add_tool(
            function,
            annotations=ToolAnnotations(
                read_only_hint=read_only,
                destructive_hint=function in (approve_document, reject_document),
                idempotent_hint=read_only or function is request_document_approval,
                open_world_hint=function is upload_document,
            ),
            meta={"openai/fileParams": ["file"]}
            if function is upload_document
            else None,
        )
