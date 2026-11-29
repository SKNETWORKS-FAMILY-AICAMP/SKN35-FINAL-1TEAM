from pydantic import BaseModel, Field
from typing import Text
from fastapi import File, Form, UploadFile
from app.core.enums import ApprovalStatus, DocumentGrade


# Request
class NewDocumentUploadRequest(BaseModel):
    file: UploadFile
    project_id: int = Field(gt=0)
    project_team_id: int = Field(gt=0)
    to_user_id: int = Field(gt=0, description="승인자의 project_member_id")
    name: str | None = Field(default=None, min_length=1, max_length=255)
    change_note: str | None = None
    document_grade: DocumentGrade = DocumentGrade.PROJECT_PRIVATE

    @classmethod
    def as_form(
        cls,
        file: UploadFile = File(...),
        project_id: int = Form(..., gt=0),
        project_team_id: int = Form(..., gt=0),
        to_user_id: int = Form(..., gt=0),
        name: str | None = Form(None, min_length=1, max_length=255),
        change_note: str | None = Form(None),
        document_grade: DocumentGrade = Form(DocumentGrade.PROJECT_PRIVATE),
    ) -> "NewDocumentUploadRequest":
        return cls(
            file=file,
            project_id=project_id,
            project_team_id=project_team_id,
            to_user_id=to_user_id,
            name=name,
            change_note=change_note,
            document_grade=document_grade,
        )


class UpdateDocumentUploadRequest(NewDocumentUploadRequest):
    document_id: int = Field(gt=0)
    base_version_id: int = Field(gt=0)

    @classmethod
    def as_form(
        cls,
        file: UploadFile = File(...),
        project_id: int = Form(..., gt=0),
        project_team_id: int = Form(..., gt=0),
        to_user_id: int = Form(..., gt=0),
        document_id: int = Form(..., gt=0),
        base_version_id: int = Form(..., gt=0),
        name: str | None = Form(None, min_length=1, max_length=255),
        change_note: str | None = Form(None),
        document_grade: DocumentGrade = Form(DocumentGrade.PROJECT_PRIVATE),
    ) -> "UpdateDocumentUploadRequest":
        return cls(
            file=file, project_id=project_id, project_team_id=project_team_id,
            to_user_id=to_user_id, document_id=document_id,
            base_version_id=base_version_id, name=name,
            change_note=change_note, document_grade=document_grade,
        )

class NewDocumentApproveRequest(BaseModel):
    wait_id: int
    project_id: int
    name: str

class UpdateDocumentApproveRequest(BaseModel):
    wait_id: int
    document_id: int
    created_user: int
    version_number: int
    base_version: int
    s3_path: str
    file_hash: str
    change_note: Text
    document_grade: DocumentGrade


# Response
class DocumentUploadResponse(BaseModel):
    document_id: int
    version_id: int
    approval_id: int
    version_number: int | None
    status: ApprovalStatus
    original_filename: str
    stored_filename: str
    file_path: str
    file_size: int
    user_id: int
    project_id: int

class DocumentApproveResponse(BaseModel):
    document_id: int
    name: str
