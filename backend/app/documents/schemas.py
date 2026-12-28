from datetime import datetime
from typing import Annotated, Literal

from fastapi import File, Form, UploadFile
from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.enums import (
    YN,
    AnalysisStatus,
    ApprovalMode,
    ApprovalStatus,
    DocumentGrade,
)
from app.notifications.schemas import MyChangeNotification, SentTeamStatus
from app.pipeline.models import ROW_AFTER, ROW_BEFORE, ROW_ITEM, ROW_LOCATION, ROW_TYPE


class DocumentAnalysisRequest(BaseModel):
    file: UploadFile | None = None
    upload_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    project_id: int = Field(gt=0)
    project_team_id: int | None = Field(default=None, gt=0)
    to_user_id: int = Field(gt=0, description="승인자의 project_member_id")
    document_id: int | None = Field(default=None, gt=0)
    base_version_id: int | None = Field(default=None, gt=0)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    document_grade: DocumentGrade = DocumentGrade.PROJECT_PRIVATE

    @model_validator(mode="after")
    def validate_base(self):
        if (self.file is None) == (self.upload_id is None):
            raise ValueError("file 또는 upload_id 중 하나를 지정해주세요.")
        if (self.document_id is None) != (self.base_version_id is None):
            raise ValueError("document_id와 base_version_id를 함께 지정해주세요.")
        return self

    @classmethod
    def as_form(
        cls,
        project_id: Annotated[int, Form(gt=0)],
        to_user_id: Annotated[int, Form(gt=0)],
        file: Annotated[UploadFile | None, File()] = None,
        upload_id: Annotated[str | None, Form()] = None,
        project_team_id: Annotated[int | None, Form(gt=0)] = None,
        document_id: Annotated[int | None, Form(gt=0)] = None,
        base_version_id: Annotated[int | None, Form(gt=0)] = None,
        name: Annotated[str | None, Form(min_length=1, max_length=255)] = None,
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
                upload_id=upload_id,
                project_id=project_id,
                project_team_id=project_team_id,
                to_user_id=to_user_id,
                document_id=document_id,
                base_version_id=base_version_id,
                name=name,
                document_grade=document_grade,
            )
        except ValidationError as exc:
            raise RequestValidationError(exc.errors()) from exc


class DuplicateDocument(BaseModel):
    """업로드한 파일과 겹치는 기존 문서. 막지 않고 화면이 경고만 한다."""

    document_id: int
    name: str
    team: str  # 팀 없는 문서는 "PM 문서"
    project_team_id: int | None
    version_number: int | None  # 승인된 HEAD 버전. 첫 승인 전의 새 문서면 None
    pending: bool  # 승인 대기 중인 버전이 있음
    # SAME_FILE: HEAD나 승인 대기 버전과 파일 바이트가 같음
    # SAME_NAME: 문서명이 같음 (확장자 제외, NFC·대소문자 무시). 첫 승인 전의 새 문서도 포함
    reasons: list[Literal["SAME_FILE", "SAME_NAME"]]


class DocumentUploadResponse(BaseModel):
    upload_id: str
    original_filename: str
    file_size: int
    duplicates: list[DuplicateDocument] = []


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
    # 비교 단위(문단·표 행·표지 칸) 수. 버전 조회에서만 채운다 (워커가 센 analysis_metadata.content). 예전 기록은 null
    paragraph_count: int | None = None


class ChangeRow(BaseModel):
    # frontend ChangeRow 및 diff.to_rows의 JSON 키와 일치한다 (키는 pipeline/models.py ROW_*).
    change_type: str = Field(alias=ROW_TYPE)
    location: str = Field(alias=ROW_LOCATION)
    item: str = Field(alias=ROW_ITEM)
    before: str = Field(alias=ROW_BEFORE)
    after: str = Field(alias=ROW_AFTER)


class OverwriteInfo(BaseModel):
    count: int
    message: str


class DiffSegment(BaseModel):
    op: Literal["equal", "insert", "delete", "replace"]
    old: str
    new: str


class CellChange(BaseModel):
    column: str
    old: str
    new: str
    row: str = ""   # 묶음 행 안의 실제 행('3.10')·소계 행 이름. 보통 행은 빈 글자 (예전 저장분도 빈 글자)


class ViewParagraph(BaseModel):
    id: str
    type: Literal["unchanged", "added", "removed", "modified", "moved"]
    before: str | None
    after: str | None
    location: str
    moved_from: str | None = None
    trivial: bool = False
    segments: list[DiffSegment] = Field(default_factory=list)
    cells: list[CellChange] = Field(default_factory=list)


class ViewHunk(BaseModel):
    skipped: int = Field(ge=0)
    paragraphs: list[ViewParagraph]


class ChangeView(BaseModel):
    hunks: list[ViewHunk]
    skipped_after: int = Field(ge=0)
    # 표지·개정 이력 변경 (문서 정보). 문맥 없이 바뀐 것만. 예전 저장분에는 없어 빈 목록
    meta: list[ViewParagraph] = Field(default_factory=list)


class PiiSummary(BaseModel):
    total: int = Field(ge=0)
    by_type: dict[str, int] = Field(default_factory=dict)


class MinorInfo(BaseModel):
    """경미한 변경 판단 (규칙, AI 아님). is_minor면 승인·영향 팀 알림 없이 바로 HEAD에 반영된다."""

    is_minor: bool = False
    reason: str = ""
    typos: int = Field(default=0, ge=0)


class DocumentAnalysisResult(BaseModel):
    version_id: int
    status: AnalysisStatus
    error: str | None = None
    parser: ParserInfo | None = None
    changes: list[ChangeRow] = Field(default_factory=list)
    overwrite: OverwriteInfo | None = None
    view: ChangeView | None = None
    warnings: list[str] = Field(default_factory=list)
    pii: PiiSummary | None = None
    minor: MinorInfo | None = Field(default=None, description="경미한 변경 판단. 분석 전·예전 기록은 null")
    placeholder: bool = True


class DocumentVersionAnalysisResult(DocumentAnalysisResult):
    """DB version_id 기준 문서 상세 및 저장된 분석 결과."""

    project_id: int = Field(description="문서가 속한 프로젝트. 알림 링크로 열 때 현재 프로젝트와 비교한다")
    document_id: int
    analysis_version_id: int | None = None
    approval_id: int | None = None
    approval_status: ApprovalStatus | None = None
    embedding_status: Literal["PENDING", "RUNNING", "READY", "EMPTY", "FAILED"] | None = None
    embedding_error: str | None = None
    summary: list[str] = Field(default_factory=list)
    name: str
    team: str = Field(description="문서 소유 팀 이름. 팀 없는 문서는 'PM 문서'")
    submitter: str
    submitter_user_id: int | None = None
    approver: str | None
    approver_user_id: int | None = None
    requested_at: datetime | None = Field(description="승인 요청 생성 시각 (approval.created_at)")
    head_version_number: int | None = Field(description="현재 HEAD의 확정 버전 번호")
    base_version_number: int | None = Field(description="조회한 버전의 기준 버전 번호")
    version_number: int | None = Field(description="조회한 버전의 확정 번호. 승인 전에는 null")
    document_grade: DocumentGrade
    original_filename: str | None = Field(description="원본 파일명. 저장 정보가 없으면 저장 경로의 파일명으로 대체")
    file_ext: str | None = Field(description="점 없는 대문자 확장자. 확장자가 없으면 빈 문자열")
    file_size: int | None = Field(ge=0, description="파일 크기 (바이트). 저장 정보가 없으면 null")
    need_approval: YN
    is_self_approval: YN | None
    approval_mode: ApprovalMode | None
    reject_reason: str | None
    impact_teams: list[SentTeamStatus] = Field(
        default_factory=list,
        description="승인 후 영향 팀별 응답 현황 (GET /notifications/sent와 같은 집계). 승인 전·대상 팀 없음이면 빈 목록",
    )
    my_change_notification: MyChangeNotification | None = Field(
        default=None, description="조회자가 받은 이 버전의 변경 알림. 받지 않았으면 null"
    )
    impact_target_teams: list[str] = Field(
        default_factory=list,
        description="알림 대상으로 확정된 영향 팀 이름. 승인 전에도 채운다 (승인권자 영향 팀 수정 화면)",
    )


class ImpactCandidate(BaseModel):
    name: str
    checked: bool
    confidence: Literal["높음", "보통", "낮음"] | None = Field(
        description="판정 실패(teamsError)로 AI가 판정하지 않은 팀은 null"
    )
    reason: str


class DocumentImpactResult(BaseModel):
    """워커가 3줄 요약(impact.summarize)과 영향 팀 판정(impact.judge)을 따로 채운다. 요약이 보통 먼저 끝난다."""

    summary: list[str] = Field(default_factory=list)
    summaryReady: bool = False
    impactTeams: list[ImpactCandidate] = Field(default_factory=list)
    teamsReady: bool = False
    teamsError: Literal["failed", "not_configured"] | None = Field(
        default=None,
        description="판정 실패 종류. failed: 다시 시도 가능, not_configured: LLM 미설정이라 다시 시도해도 같다. "
        "실패면 impactTeams는 후보 팀을 체크 해제·confidence null로 담는다",
    )
    placeholder: bool = Field(default=True, description="요약·판정 중 하나라도 안 끝났으면 true")

    @model_validator(mode="before")
    @classmethod
    def _ready_from_placeholder(cls, data):
        # 나누기 전 기록(summaryReady·teamsReady 없음): 다 끝났으면 둘 다 끝난 것으로 본다
        if isinstance(data, dict) and data.get("placeholder") is False:
            data = {"summaryReady": True, "teamsReady": True, **data}
        return data


class DocumentReviewIssue(BaseModel):
    stage: Literal["summary", "impact"]
    code: str
    message: str


class DocumentReviewResult(BaseModel):
    """승인 요청 전 분석 결과. 원본 경로·본문·내부 추론 로그를 노출하지 않는다."""

    analysis: DocumentAnalysisResult
    impact: DocumentImpactResult | None = None
    issues: list[DocumentReviewIssue] = Field(default_factory=list)
    approval_requested: bool = False
    requires_document_read: bool = False


class ApprovalRequest(BaseModel):
    teams: list[str]
    excludeReason: str
    summaryOverride: str = Field(max_length=500)
    confirmNoImpact: bool = Field(
        default=False,
        description="영향 팀 판정이 실패했는데 팀 0개로 보낼 때, 제출자가 '영향 팀 없음'을 직접 확인했다는 표시",
    )


class ApprovalRequestResponse(BaseModel):
    analysis_version_id: int = Field(description="요청에 사용한 Redis 임시 ID")
    document_id: int
    version_id: int = Field(description="승인 요청 시 생성된 실제 DB version_id")
    approval_id: int
    version_number: int | None = None
    status: ApprovalStatus
    is_self_approval: YN = YN.N
    approval_mode: ApprovalMode = ApprovalMode.NORMAL


class PendingApprovalRequest(BaseModel):
    approval_id: int
    version_id: int
    name: str
    version_number: int | None = Field(description="승인 시 확정되며 대기 중에는 null")
    submitter: str
    team: str
    requested_at: datetime
    is_self_approval: YN


class ImpactTeamsUpdateRequest(BaseModel):
    """승인권자가 승인 전에 영향 팀(알림 대상)을 바꾼다. teams는 바꾼 뒤의 전체 목록."""

    teams: list[str]
    reason: str = Field(default="", max_length=500, description="AI가 '있음'으로 본 팀을 뺄 때의 이유 (선택)")


class ImpactTeamsUpdateResponse(BaseModel):
    approval_id: int
    version_id: int
    teams: list[str] = Field(description="바꾼 뒤의 영향 팀 이름")
    added: list[str]
    removed: list[str]


class ApprovalApproverUpdateRequest(BaseModel):
    user_id: int = Field(gt=0, description="새 승인권자의 사용자 ID (project_member_id가 아님)")


class ApprovalApproverUpdateResponse(BaseModel):
    approval_id: int
    version_id: int
    user_id: int
    to_user_id: int = Field(description="새 승인권자의 project_member_id")
    status: ApprovalStatus
    is_self_approval: YN
    approval_mode: ApprovalMode
    version_number: int | None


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
    projectTeamId: int | None = None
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
