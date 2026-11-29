from datetime import datetime
from pydantic import BaseModel, Field, field_validator, ConfigDict
from typing import Literal, Text
from fastapi import File, Form, UploadFile
from app.core.enums import DocumentGrade, YN


# Request
class DocumentUploadRequest(BaseModel):
    file: UploadFile
    user_id: int = Field(gt=0)
    project_id: int = Field(gt=0)

    @classmethod
    def as_form(
        cls,
        file: UploadFile = File(...),
        user_id: int = Form(...),
        project_id: int = Form(...),
    ) -> "DocumentUploadRequest":
        return cls(
            file=file,
            user_id=user_id,
            project_id=project_id,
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
    original_filename: str
    stored_filename: str
    file_path: str
    file_size: int
    user_id: int
    project_id: int

class DocumentApproveResponse(BaseModel):
    document_id: int
    name: str
