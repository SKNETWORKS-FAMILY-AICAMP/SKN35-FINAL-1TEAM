from datetime import datetime
from typing import Annotated, Literal

from fastapi import File, Form, UploadFile
from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.enums import ApprovalStatus, DocumentGrade


class DocumentAnalysisRequest(BaseModel):
    file: UploadFile
    project_id: int = Field(gt=0)
    project_team_id: int = Field(gt=0)
    to_user_id: int = Field(gt=0, description="승인자의 project_member_id")
    document_id: int | None = Field(default=None, gt=0)
    base_version_id: int | None = Field(default=None, gt=0)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    change_note: str | None = None
    document_grade: DocumentGrade = DocumentGrade.PROJECT_PRIVATE

    @model_validator(mode="after")
    def validate_base(self):
        if (self.document_id is None) != (self.base_version_id is None):
            raise ValueError("document_id와 base_version_id를 함께 지정해주세요.")
        return self

    @classmethod
    def as_form(
        cls,
        file: Annotated[UploadFile, File()],
        project_id: Annotated[int, Form(gt=0)],
        project_team_id: Annotated[int, Form(gt=0)],
        to_user_id: Annotated[int, Form(gt=0)],
        document_id: Annotated[int | None, Form(gt=0)] = None,
        base_version_id: Annotated[int | None, Form(gt=0)] = None,
        name: Annotated[str | None, Form(min_length=1, max_length=255)] = None,
        change_note: Annotated[str | None, Form()] = None,
        document_grade: Annotated[
            DocumentGrade, Form()
        ] = DocumentGrade.PROJECT_PRIVATE,
    ) -> "DocumentAnalysisRequest":
        # multipart의 필드 조합 검증도 일반 요청 검증 오류(422)로 반환한다.
        from fastapi.exceptions import RequestValidationError
        from pydantic import ValidationError

        try:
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
        except ValidationError as exc:
            raise RequestValidationError(exc.errors()) from exc


AnalysisStatus = Literal["PENDING", "RUNNING", "COMPLETED", "FAILED"]


class DocumentAnalysisStartResponse(BaseModel):
    version_id: int = Field(
        description="Redis 분석 조회용 임시 ID. DB version_id와 다름"
    )
    document_id: int | None = None
    approval_id: int | None = None
    version_number: int | None = None
    status: AnalysisStatus
    original_filename: str
    stored_filename: str
    file_path: str
    file_size: int
    user_id: int
    project_id: int
    placeholder: bool = True


class ParserInfo(BaseModel):
    name: str
    version: str


class ChangeRow(BaseModel):
    # frontend ChangeRow 및 diff.to_rows의 JSON 키와 일치한다.
    change_type: str = Field(alias="유형")
    location: str = Field(alias="위치")
    item: str = Field(alias="항목")
    before: str = Field(alias="이전 값")
    after: str = Field(alias="이후 값")


class OverwriteInfo(BaseModel):
    count: int
    message: str


class DocumentAnalysisResult(BaseModel):
    version_id: int
    status: AnalysisStatus
    error: str | None = None
    parser: ParserInfo | None = None
    changes: list[ChangeRow] = Field(default_factory=list)
    overwrite: OverwriteInfo | None = None
    placeholder: bool = True


class ImpactCandidate(BaseModel):
    name: str
    checked: bool
    confidence: Literal["높음", "보통", "낮음"]
    reason: str


class DocumentImpactResult(BaseModel):
    summary: list[str] = Field(default_factory=list)
    impactTeams: list[ImpactCandidate] = Field(default_factory=list)
    placeholder: bool = True


class ApprovalRequest(BaseModel):
    teams: list[str]
    excludeReason: str
    summaryOverride: str = Field(max_length=500)


class ApprovalRequestResponse(BaseModel):
    analysis_version_id: int = Field(description="요청에 사용한 Redis 임시 ID")
    document_id: int
    version_id: int = Field(description="승인 요청 시 생성된 실제 DB version_id")
    approval_id: int
    version_number: int | None = None
    status: ApprovalStatus


ApprovalPolicy = Literal["REQUIRED", "SKIP"]


class DocumentApprovalPolicyRequest(BaseModel):
    policy: ApprovalPolicy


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
    approvalPolicy: ApprovalPolicy = "REQUIRED"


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
