from functools import partial
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Path,
    Query,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse

from app.audit.decorators import audited
from app.audit.documents import (
    record_approve,
    record_approver_change,
    record_delete,
    record_download,
    record_reject,
    record_upload,
    record_view,
)
from app.auth.dependencies import CurrentUser
from app.db.session import SessionDep
from app.documents import service
from app.documents.schemas import (
    ApprovalApproverUpdateRequest,
    ApprovalApproverUpdateResponse,
    ApprovalRequest,
    ApprovalRequestResponse,
    DocumentAnalysisRequest,
    DocumentAnalysisResult,
    DocumentAnalysisStartResponse,
    DocumentApprovalPolicyRequest,
    DocumentApproveRequest,
    DocumentApproveResponse,
    DocumentImpactResult,
    DocumentRejectRequest,
    DocumentRejectResponse,
    DocumentSummary,
    DocumentUploadResponse,
    DocumentVersionAnalysisResult,
    ImpactTeamsUpdateRequest,
    ImpactTeamsUpdateResponse,
    PendingApprovalRequest,
)

router = APIRouter(prefix="/documents", tags=["documents"])
AnalysisId = Annotated[int, Path(gt=0, le=2**52 - 1)]


# 프로젝트 멤버가 열람할 수 있는 승인된 HEAD 문서 목록 조회 api
@router.get("", response_model=list[DocumentSummary])
async def list_documents(
    project_id: Annotated[int, Query(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.list_documents(db, current_user, project_id)


# 사용자 문서 업로드 api
@router.post("/upload-document", response_model=DocumentUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_document_file(
    db: SessionDep,
    current_user: CurrentUser,
    file: Annotated[UploadFile, File()],
    project_id: Annotated[int, Form(gt=0)],
):
    return await service.upload_document_file(db, file, project_id, current_user)


# 문서 승인 필수/생략 선택 api
@router.patch("/approval-policy/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def update_document_approval_policy(
    document_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
    body: DocumentApprovalPolicyRequest,
):
    await service.update_document_approval_policy(db, document_id, body, current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# 승인된 HEAD 문서 논리 삭제 (PM 또는 문서 소유 팀 PL)
@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
@audited(record_delete)
async def delete_document(
    document_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
):
    await service.delete_document(db, document_id, current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# 문서 분석 실행 api
@router.post(
    "/document-analysis",
    response_model=DocumentAnalysisStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_document_analysis(
    db: SessionDep,
    current_user: CurrentUser,
    body: Annotated[DocumentAnalysisRequest, Depends(DocumentAnalysisRequest.as_form)],
):
    return await service.start_document_analysis(db, body, current_user)


# 실시간 분석 상태 결과 조회 api (DB + redis)
@router.get(
    "/document-analysis/result/{version_id}", response_model=DocumentAnalysisResult
)
async def get_document_analysis_result(
    version_id: AnalysisId, db: SessionDep, current_user: CurrentUser
):
    return await service.get_document_analysis_result(db, version_id, current_user)


# 특정 문서 버전의 상세 정보 및 저장된 분석 결과 조회 API
@router.get("/document-version/{version_id}", response_model=DocumentVersionAnalysisResult)
@audited(record_view)
async def get_version_analysis(
    version_id: Annotated[int, Path(gt=0)], db: SessionDep, current_user: CurrentUser
):
    return await service.get_version_analysis(db, version_id, current_user)


# 영향 팀 판정 조회 api
@router.get(
    "/document-analysis/impact/{version_id}", response_model=DocumentImpactResult
)
async def get_document_impact_result(
    version_id: AnalysisId, db: SessionDep, current_user: CurrentUser
):
    return await service.get_document_impact_result(db, version_id, current_user)


# 실패한 영향 팀 판정 다시 시도 api (제출자 본인, 승인 요청 전, 2번까지)
@router.post(
    "/document-analysis/impact/{version_id}/retry", response_model=DocumentImpactResult
)
async def retry_document_impact(
    version_id: AnalysisId, db: SessionDep, current_user: CurrentUser
):
    return await service.retry_document_impact(db, version_id, current_user)


# 문서 승인 요청 전송 api
@router.post("/approval-request/{version_id}", response_model=ApprovalRequestResponse)
async def request_document_approval(
    version_id: AnalysisId,
    db: SessionDep,
    current_user: CurrentUser,
    body: ApprovalRequest,
):
    return await service.request_document_approval(
        db, version_id, body, current_user,
        before_commit=partial(record_upload, db, current_user, {}),
    )


# 지정된 승인권자의 승인 대기 목록 조회 api
@router.get("/approval-request/{project_id}", response_model=list[PendingApprovalRequest])
async def list_pending_approval_requests(
    project_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.list_pending_approval_requests(db, project_id, current_user)


# 제출자의 승인권자 변경 api
@router.patch("/approval-request/{approval_id}", response_model=ApprovalApproverUpdateResponse)
@audited(record_approver_change)
async def update_approval_request_approver(
    approval_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
    body: ApprovalApproverUpdateRequest,
):
    return await service.update_approval_request_approver(db, approval_id, body, current_user)


# 승인권자의 영향 팀 수정 api (승인 대기 중, 지정 승인권자만)
@router.put(
    "/approval-request/{approval_id}/impact-teams", response_model=ImpactTeamsUpdateResponse
)
async def update_approval_impact_teams(
    approval_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
    body: ImpactTeamsUpdateRequest,
):
    return await service.update_approval_impact_teams(db, approval_id, body, current_user)


# 문서 승인 요청 취소 api (DB approval_id 기준)
@router.delete("/approval-request/{approval_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_approval_request(
    approval_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
):
    await service.cancel_approval_request(db, approval_id, current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# 문서 다운로드 api
@router.get("/download-document", response_class=FileResponse)
@audited(record_download)
async def download_document(
    db: SessionDep,
    current_user: CurrentUser,
    filename: str | None = None,
    version_id: Annotated[int | None, Query(gt=0)] = None,
):
    return await service.download_document(db, current_user, filename, version_id)


# 승인권자의 문서 승인 api
@router.post("/approve-document", response_model=DocumentApproveResponse)
async def approve_document(
    db: SessionDep, current_user: CurrentUser, body: DocumentApproveRequest
):
    return await service.approve_document(
        db, body.approval_id, current_user,
        before_commit=partial(record_approve, db, current_user, {}),
    )


# 승인권자의 문서 반려 api
@router.post("/reject-document", response_model=DocumentRejectResponse)
async def reject_document(
    db: SessionDep, current_user: CurrentUser, body: DocumentRejectRequest
):
    return await service.reject_document(
        db, body.approval_id, body.reject_reason, current_user,
        before_commit=partial(record_reject, db, current_user, {}),
    )
