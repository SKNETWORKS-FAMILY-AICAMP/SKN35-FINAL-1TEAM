from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.responses import FileResponse

from app.auth.dependencies import CurrentUser
from app.db.session import SessionDep
from app.documents import service
from app.documents.schemas import (
    ApprovalRequest,
    CreateSubmissionRequest,
    CreateSubmissionResponse,
    DocumentApproveRequest,
    DocumentApproveResponse,
    DocumentRejectRequest,
    DocumentRejectResponse,
    DocumentResubmitRequest,
    DocumentSummary,
    DocumentUploadResponse,
    NewDocumentUploadRequest,
    SubmissionAnalysisResponse,
    UpdateDocumentUploadRequest,
)

router = APIRouter(prefix="/documents", tags=["documents"])


@router.get("", response_model=list[DocumentSummary])
async def list_documents(db: SessionDep, current_user: CurrentUser):
    return await service.list_documents(db, current_user)


# 신규 문서 업로드
@router.post(
    "/upload-document/new",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_new_document(
    db: SessionDep,
    current_user: CurrentUser,
    body: Annotated[
        NewDocumentUploadRequest, Depends(NewDocumentUploadRequest.as_form)
    ],
):
    return await service.upload_new_document(db, body, current_user)


# 기존 문서의 수정본 업로드
@router.post(
    "/upload-document/update",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_updated_document(
    db: SessionDep,
    current_user: CurrentUser,
    body: Annotated[
        UpdateDocumentUploadRequest, Depends(UpdateDocumentUploadRequest.as_form)
    ],
):
    return await service.upload_updated_document(db, body, current_user)


# 반려된 신규 문서 또는 수정본 재제출
@router.post(
    "/resubmit",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def resubmit_document(
    db: SessionDep,
    current_user: CurrentUser,
    body: Annotated[DocumentResubmitRequest, Depends(DocumentResubmitRequest.as_form)],
):
    return await service.resubmit_document(db, body, current_user)


# 파일 다운로드 : 승인 대기 파일
@router.get(
    "/download-document",
    response_class=FileResponse,
    status_code=status.HTTP_200_OK,
)
async def download_document(filename: str):
    return await service.download_document(filename)


# 대기 파일 승인
@router.post(
    "/approve-document",
    response_model=DocumentApproveResponse,
    status_code=status.HTTP_200_OK,
)
async def approve_document(
    db: SessionDep,
    current_user: CurrentUser,
    body: DocumentApproveRequest,
):
    return await service.approve_document(db, body.approval_id, current_user)


# 대기 파일 반려
@router.post(
    "/reject-document",
    response_model=DocumentRejectResponse,
    status_code=status.HTTP_200_OK,
)
async def reject_document(
    db: SessionDep,
    current_user: CurrentUser,
    body: DocumentRejectRequest,
):
    return await service.reject_document(
        db, body.approval_id, body.reject_reason, current_user
    )


@router.post(
    "/submissions",
    response_model=CreateSubmissionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_submission(
    db: SessionDep,
    current_user: CurrentUser,
    body: CreateSubmissionRequest,
):
    return await service.create_submission(db, body, current_user)


@router.get(
    "/submissions/{submission_id}/analysis", response_model=SubmissionAnalysisResponse
)
async def get_submission_analysis(
    submission_id: int,
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.get_submission_analysis(db, submission_id, current_user)


@router.post(
    "/submissions/{submission_id}/approval-request",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def request_submission_approval(
    submission_id: int,
    db: SessionDep,
    current_user: CurrentUser,
    body: ApprovalRequest,
):
    await service.request_submission_approval(db, submission_id, body, current_user)
