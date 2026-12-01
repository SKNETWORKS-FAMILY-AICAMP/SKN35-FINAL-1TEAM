from datetime import datetime
from typing import Annotated, Literal

from fastapi import File, Form, UploadFile
from pydantic import BaseModel, Field, field_validator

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
        file: Annotated[UploadFile, File()],
        project_id: Annotated[int, Form(gt=0)],
        project_team_id: Annotated[int, Form(gt=0)],
        to_user_id: Annotated[int, Form(gt=0)],
        name: Annotated[str | None, Form(min_length=1, max_length=255)] = None,
        change_note: Annotated[str | None, Form()] = None,
        document_grade: Annotated[
            DocumentGrade, Form()
        ] = DocumentGrade.PROJECT_PRIVATE,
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
        file: Annotated[UploadFile, File()],
        project_id: Annotated[int, Form(gt=0)],
        project_team_id: Annotated[int, Form(gt=0)],
        to_user_id: Annotated[int, Form(gt=0)],
        document_id: Annotated[int, Form(gt=0)],
        base_version_id: Annotated[int, Form(gt=0)],
        name: Annotated[str | None, Form(min_length=1, max_length=255)] = None,
        change_note: Annotated[str | None, Form()] = None,
        document_grade: Annotated[
            DocumentGrade, Form()
        ] = DocumentGrade.PROJECT_PRIVATE,
    ) -> "UpdateDocumentUploadRequest":
        return cls(
            file=file,
            project_id=project_id,
            project_team_id=project_team_id,
            to_user_id=to_user_id,
            document_id=document_id,
            base_version_id=base_version_id,
            name=name,
            change_note=change_note,
            document_grade=document_grade,
        )


class DocumentResubmitRequest(BaseModel):
    file: UploadFile
    version_id: int = Field(gt=0, description="반려된 제출 버전 ID")
    to_user_id: int = Field(gt=0, description="승인자의 project_member_id")
    name: str | None = Field(default=None, min_length=1, max_length=255)
    change_note: str | None = None

    @classmethod
    def as_form(
        cls,
        file: Annotated[UploadFile, File()],
        version_id: Annotated[int, Form(gt=0)],
        to_user_id: Annotated[int, Form(gt=0)],
        name: Annotated[str | None, Form(min_length=1, max_length=255)] = None,
        change_note: Annotated[str | None, Form()] = None,
    ) -> "DocumentResubmitRequest":
        return cls(
            file=file,
            version_id=version_id,
            to_user_id=to_user_id,
            name=name,
            change_note=change_note,
        )


class DocumentApproveRequest(BaseModel):
    approval_id: int = Field(gt=0)


class DocumentRejectRequest(BaseModel):
    approval_id: int = Field(gt=0)
    reject_reason: str = Field(min_length=1)

    @field_validator("reject_reason")
    @classmethod
    def validate_reject_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("반려 사유를 입력해주세요.")
        return value


# Response
class DocumentUploadResponse(BaseModel):
    document_id: int
    version_id: int
    approval_id: int | None = None
    version_number: int | None
    status: ApprovalStatus
    original_filename: str
    stored_filename: str
    file_path: str
    file_size: int
    user_id: int
    project_id: int


# frontend/src/api/submissions.ts: JSON 필드 이름을 그대로 사용한다.
class CreateSubmissionRequest(BaseModel):
    fileName: str = Field(min_length=1)
    storedFilename: str = Field(min_length=1)
    mode: Literal["existing", "new"]
    documentId: str | None = None
    baseVersion: str | None = None


class CreateSubmissionResponse(BaseModel):
    id: str


class AnalysisStep(BaseModel):
    label: str
    detail: str


class ParagraphLocation(BaseModel):
    page: int | None = None
    slide: int | None = None
    sheet: str | None = None
    row: int | None = None
    index: int | None = None


class ParagraphDiff(BaseModel):
    id: str
    type: Literal["unchanged", "added", "removed", "modified"]
    before: str | None = None
    after: str | None = None
    author: str | None = None
    version: str | None = None
    location: ParagraphLocation = Field(default_factory=ParagraphLocation)


class ImpactCandidate(BaseModel):
    name: str
    checked: bool
    confidence: Literal["높음", "보통", "낮음"]
    reason: str


class AnalysisResult(BaseModel):
    paragraphs: list[ParagraphDiff] = Field(default_factory=list)
    summary: list[str] = Field(default_factory=list)
    impactTeams: list[ImpactCandidate] = Field(default_factory=list)
    approvers: str


class SubmissionAnalysisResponse(BaseModel):
    id: str
    fileName: str
    status: Literal["analyzing", "completed", "failed"]
    steps: list[AnalysisStep]
    completedSteps: int
    result: AnalysisResult | None = None
    # 실제 분석 완료와 구분하기 위한 추가 필드. 현재 프론트는 무시한다.
    placeholder: bool = True


class ApprovalRequest(BaseModel):
    teams: list[str]
    excludeReason: str
    summaryOverride: str = Field(max_length=500)


class DocumentSummary(BaseModel):
    id: str
    name: str
    team: str
    owner: str
    version: int
    scope: Literal["사내 공개", "프로젝트 내부", "팀 내부", "외부 공유"]
    updatedAt: str
    changes: int = 0
    pending: bool
    summary: str = ""
    ext: str
    size: str
    documentId: int
    headVersionId: int


class DocumentApproveResponse(BaseModel):
    document_id: int
    version_id: int
    version_number: int
    approval_id: int
    status: ApprovalStatus
    name: str


class DocumentRejectResponse(BaseModel):
    document_id: int
    version_id: int
    approval_id: int
    status: ApprovalStatus
    reject_reason: str
    decided_at: datetime
