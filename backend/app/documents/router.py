from fastapi import APIRouter, status
from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from app.db.session import SessionDep
from app.documents import service
from app.documents.schemas import (
    DocumentUploadRequest,
    DocumentUploadResponse,
    NewDocumentApproveRequest,
    UpdateDocumentApproveRequest,
    DocumentApproveResponse
)

router = APIRouter(prefix="/documents", tags=["documents"])


# 파일 업로드
@router.post(
    "/upload-document",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED
)
async def upload_document(db: SessionDep, body: DocumentUploadRequest = Depends(DocumentUploadRequest.as_form)):
    file = body.file
    user_id = body.user_id
    project_id = body.project_id

    result = await service.upload_document(db, file, user_id, project_id)
    return result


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
