from fastapi import APIRouter, Depends, status
from fastapi.responses import FileResponse
from app.auth.dependencies import CurrentUser
from app.db.session import SessionDep
from app.documents import service
from app.documents.schemas import (
    NewDocumentUploadRequest,
    UpdateDocumentUploadRequest,
    DocumentUploadResponse,
    NewDocumentApproveRequest,
    UpdateDocumentApproveRequest,
    DocumentApproveResponse
)

router = APIRouter(prefix="/documents", tags=["documents"])


# 신규 문서 업로드
@router.post(
    "/upload-document/new",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED
)
async def upload_new_document(
    db: SessionDep,
    current_user: CurrentUser,
    body: NewDocumentUploadRequest = Depends(NewDocumentUploadRequest.as_form),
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
    body: UpdateDocumentUploadRequest = Depends(UpdateDocumentUploadRequest.as_form),
):
    return await service.upload_updated_document(db, body, current_user)


# 파일 다운로드 : 승인 대기 파일
@router.get(
    "/download-document",
    response_class=FileResponse,
    status_code=status.HTTP_200_OK
)
async def download_document(filename: str):
    return await service.download_document(filename)


# 대기 파일 승인 (새 파일)
@router.post(
    "/approve-document/new",
    response_model=DocumentApproveResponse,
    status_code=status.HTTP_200_OK
)
async def approve_document(db: SessionDep, body: NewDocumentApproveRequest):
    wait_id = body.wait_id
    project_id = body.project_id
    created_user = body.created_user
    name = body.name

    result = await service.approve_document(db, wait_id, project_id, created_user, name)
    return result


# 대기 파일 승인 (업데이트 파일)
@router.post(
    "/approve-document/update",
    response_model=DocumentApproveResponse,
    status_code=status.HTTP_200_OK
)
async def approve_document(db: SessionDep, body: UpdateDocumentApproveRequest):
    wait_id = body.wait_id
    document_id = body.document_id
    created_user = body.created_user
    base_version = body.base_version
    
    
    # result = await service.approve_document(wait_id, approve)
    # return result
    pass


# 대기 파일 반려
@router.post(
    "/reject-document",
    response_class=FileResponse,
    status_code=status.HTTP_200_OK
)
async def approve_document(wait_id: int, approve: str):
    result = await service.approve_document(wait_id, approve)
    return result
