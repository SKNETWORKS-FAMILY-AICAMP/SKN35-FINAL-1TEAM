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

from app.auth.dependencies import CurrentUser
from app.db.session import SessionDep
from app.documents import service
from app.documents.schemas import (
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
)

router = APIRouter(prefix="/documents", tags=["documents"])
AnalysisId = Annotated[int, Path(gt=0, le=2**52 - 1)]


@router.post("/upload-document", response_model=DocumentUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_document_file(
    db: SessionDep,
    current_user: CurrentUser,
    file: Annotated[UploadFile, File()],
    project_id: Annotated[int, Form(gt=0)],
):
    return await service.upload_document_file(db, file, project_id, current_user)


@router.patch("/approval_policy/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def update_document_approval_policy(
    document_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
    body: DocumentApprovalPolicyRequest,
):
    await service.update_document_approval_policy(db, document_id, body, current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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


@router.get(
    "/document-analysis/result/{version_id}", response_model=DocumentAnalysisResult
)
async def get_document_analysis_result(
    version_id: AnalysisId, db: SessionDep, current_user: CurrentUser
):
    return await service.get_document_analysis_result(db, version_id, current_user)


@router.get("/versions/{version_id}/analysis", response_model=DocumentVersionAnalysisResult)
async def get_version_analysis(
    version_id: Annotated[int, Path(gt=0)], db: SessionDep, current_user: CurrentUser
):
    return await service.get_version_analysis(db, version_id, current_user)


@router.get(
    "/document-analysis/impact/{version_id}", response_model=DocumentImpactResult
)
async def get_document_impact_result(version_id: AnalysisId, current_user: CurrentUser):
    return await service.get_document_impact_result(version_id, current_user)


@router.post("/approval-request/{version_id}", response_model=ApprovalRequestResponse)
async def request_document_approval(
    version_id: AnalysisId,
    db: SessionDep,
    current_user: CurrentUser,
    body: ApprovalRequest,
):
    return await service.request_document_approval(db, version_id, body, current_user)


@router.delete("/approval-request/{version_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_approval_request(
    version_id: AnalysisId,
    db: SessionDep,
    current_user: CurrentUser,
):
    await service.cancel_approval_request(db, version_id, current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# 프로젝트 멤버가 열람할 수 있는 승인된 HEAD 문서 목록
@router.get("", response_model=list[DocumentSummary])
async def list_documents(
    project_id: Annotated[int, Query(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.list_documents(db, current_user, project_id)


@router.get("/download-document", response_class=FileResponse)
async def download_document(
    db: SessionDep,
    current_user: CurrentUser,
    filename: str | None = None,
    version_id: Annotated[int | None, Query(gt=0)] = None,
):
    return await service.download_document(db, current_user, filename, version_id)


@router.post("/approve-document", response_model=DocumentApproveResponse)
async def approve_document(
    db: SessionDep, current_user: CurrentUser, body: DocumentApproveRequest
):
    return await service.approve_document(db, body.approval_id, current_user)


@router.post("/reject-document", response_model=DocumentRejectResponse)
async def reject_document(
    db: SessionDep, current_user: CurrentUser, body: DocumentRejectRequest
):
    return await service.reject_document(
        db, body.approval_id, body.reject_reason, current_user
    )
