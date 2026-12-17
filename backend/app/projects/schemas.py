from datetime import datetime
from typing import Literal

from app.core.types import Id
from app.projects.models import InvitationKind, ProjectMemberRole, ProjectStatus
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_MEMBERS_PER_REQUEST = 50
MAX_INVITATIONS_PER_REQUEST = 50
MAX_TEAM_KEYWORDS = 20


# 프로젝트 생성 api request
class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        v = v.strip()

        if not v:
            raise ValueError("프로젝트 이름을 입력해주세요.")

        return v


# 프로젝트 수정 api request: 보낸 항목만 변경 (이름, 진행 상태 START·END)
class ProjectUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    status: ProjectStatus | None = None

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str | None) -> str | None:
        if v is None:
            return None

        v = v.strip()

        if not v:
            raise ValueError("프로젝트 이름을 입력해주세요.")

        return v

    @model_validator(mode="after")
    def not_empty(self):
        if self.name is None and self.status is None:
            raise ValueError("변경할 항목을 입력해주세요.")
        return self


# PM 재지정 api request: 새 PM이 될 같은 회사 직원
class ProjectPMUpdateRequest(BaseModel):
    user_id: Id


# 프로젝트 생성 api response
class ProjectCreateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    project_id: int
    name: str
    status: ProjectStatus
    created_at: datetime


def _clean_team_name(v: str) -> str:
    v = v.strip()

    if not v:
        raise ValueError("팀 이름을 입력해주세요.")

    return v


def _clean_team_description(v: str | None) -> str | None:
    if v is None:
        return None

    return v.strip() or None


# 앞뒤 공백 제거, 빈 값·중복 제거 (입력 순서 유지)
def _clean_team_keywords(v: list[str]) -> list[str]:
    keywords = list(dict.fromkeys(k.strip() for k in v if k.strip()))

    if not keywords:
        raise ValueError("키워드를 하나 이상 입력해주세요.")
    if any(len(k) > 50 for k in keywords):
        raise ValueError("키워드는 50자 이하로 입력해주세요.")

    return keywords


# PL 초대 수락 api request: 팀 생성 폼 (팀명, 설명, 키워드, 초대할 팀원)
class ProjectTeamCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    description: str | None = Field(default=None, max_length=300)
    keywords: list[str] = Field(min_length=1, max_length=MAX_TEAM_KEYWORDS)
    member_user_ids: list[Id] = Field(
        default_factory=list, max_length=MAX_MEMBERS_PER_REQUEST
    )

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        return _clean_team_name(v)

    @field_validator("description")
    @classmethod
    def strip_description(cls, v: str | None) -> str | None:
        return _clean_team_description(v)

    @field_validator("keywords")
    @classmethod
    def clean_keywords(cls, v: list[str]) -> list[str]:
        return _clean_team_keywords(v)

    @field_validator("member_user_ids")
    @classmethod
    def unique_members(cls, v: list[int]) -> list[int]:
        if len(v) != len(set(v)):
            raise ValueError("같은 사용자를 중복으로 초대할 수 없습니다.")
        return v


# 팀 정보 수정 api request: 보낸 항목만 변경
# description은 null을 보내면 설명 삭제, 키워드는 보낸 목록으로 통째로 교체
class ProjectTeamUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    description: str | None = Field(default=None, max_length=300)
    keywords: list[str] | None = Field(
        default=None, min_length=1, max_length=MAX_TEAM_KEYWORDS
    )

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str | None) -> str | None:
        return None if v is None else _clean_team_name(v)

    @field_validator("description")
    @classmethod
    def strip_description(cls, v: str | None) -> str | None:
        return _clean_team_description(v)

    @field_validator("keywords")
    @classmethod
    def clean_keywords(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else _clean_team_keywords(v)

    @model_validator(mode="after")
    def not_empty(self):
        if not self.model_fields_set:
            raise ValueError("변경할 항목을 입력해주세요.")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("팀 이름을 입력해주세요.")
        if "keywords" in self.model_fields_set and self.keywords is None:
            raise ValueError("키워드를 하나 이상 입력해주세요.")
        return self


# 팀의 PL 1명
class ProjectTeamPL(BaseModel):
    user_id: int
    name: str


# 프로젝트 팀 1개 응답
class ProjectTeamResponse(BaseModel):
    project_team_id: int
    project_id: int
    name: str
    description: str | None
    keywords: list[str]
    pls: list[ProjectTeamPL]
    member_count: int


# 프로젝트 팀 목록 api response
class ProjectTeamListResponse(BaseModel):
    teams: list[ProjectTeamResponse]


# 프로젝트 멤버 추가 대상 1명
class ProjectMemberCreateItem(BaseModel):
    user_id: Id
    project_team_id: Id
    role: ProjectMemberRole = ProjectMemberRole.MEMBER

    @field_validator("role")
    @classmethod
    def not_pm(cls, v: ProjectMemberRole) -> ProjectMemberRole:
        if v == ProjectMemberRole.PM:
            raise ValueError("PM 권한은 부여할 수 없습니다.")
        return v


# 프로젝트 멤버 일괄 추가 api request
class ProjectMembersCreateRequest(BaseModel):
    members: list[ProjectMemberCreateItem] = Field(
        min_length=1, max_length=MAX_MEMBERS_PER_REQUEST
    )

    @field_validator("members")
    @classmethod
    def unique_users(
        cls, v: list[ProjectMemberCreateItem]
    ) -> list[ProjectMemberCreateItem]:
        user_ids = [member.user_id for member in v]
        if len(user_ids) != len(set(user_ids)):
            raise ValueError("같은 사용자를 중복으로 추가할 수 없습니다.")
        return v


# 프로젝트 멤버 수정 api request: PL 권한 부여·해제
class ProjectMemberUpdateRequest(BaseModel):
    role: ProjectMemberRole

    @field_validator("role")
    @classmethod
    def not_pm(cls, v: ProjectMemberRole) -> ProjectMemberRole:
        if v == ProjectMemberRole.PM:
            raise ValueError("PM 권한은 부여할 수 없습니다.")
        return v


# 프로젝트 멤버 1명 응답
class ProjectMemberCreateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    project_member_id: int
    project_id: int
    project_team_id: int
    user_id: int
    role: ProjectMemberRole


# 프로젝트 멤버 일괄 추가 api response
class ProjectMembersCreateResponse(BaseModel):
    members: list[ProjectMemberCreateResponse]


# 내 프로젝트 1개 응답
class ProjectListItem(BaseModel):
    project_id: int
    name: str
    status: ProjectStatus
    created_at: datetime
    my_role: ProjectMemberRole


# 내 프로젝트 목록 api response
class ProjectListResponse(BaseModel):
    projects: list[ProjectListItem]


# 프로젝트 상세 api response
class ProjectDetailResponse(BaseModel):
    project_id: int
    name: str
    status: ProjectStatus
    created_at: datetime
    updated_at: datetime
    my_role: ProjectMemberRole
    my_project_team_id: int | None


# 프로젝트 멤버 목록의 멤버 1명 응답 (PM은 팀 소속이 없어 project_team_id가 None)
class ProjectMemberDetail(BaseModel):
    project_member_id: int
    project_team_id: int | None
    user_id: int
    name: str
    email: str
    role: ProjectMemberRole


# 프로젝트 멤버 목록 api response
class ProjectMemberListResponse(BaseModel):
    members: list[ProjectMemberDetail]


# 승인권자 후보 1명 (승인 요청 시 project_member_id를 to_user_id로 사용, PM은 팀 없음)
class ApproverItem(BaseModel):
    project_member_id: int
    project_team_id: int | None
    user_id: int
    name: str
    email: str
    is_pm: bool


# 승인권자 후보 목록 api response (PM·PL 본인 제출은 self_approval=True, 후보 없음)
class ApproverListResponse(BaseModel):
    self_approval: bool
    approvers: list[ApproverItem]


# PL 초대 api request: 같은 회사 직원 여러 명을 PL로 초대
class ProjectInvitationCreateRequest(BaseModel):
    user_ids: list[Id] = Field(min_length=1, max_length=MAX_INVITATIONS_PER_REQUEST)

    @field_validator("user_ids")
    @classmethod
    def unique_users(cls, v: list[int]) -> list[int]:
        if len(v) != len(set(v)):
            raise ValueError("같은 사용자를 중복으로 초대할 수 없습니다.")
        return v


# 초대 1건 응답 (PL 초대는 수락 전 project_team_id·team_name이 None)
# excluded_user_ids: 내가 받은 대기 중 PL 초대에서만 채움. 팀원으로 초대할 수 없는 사람
# (프로젝트 멤버, 대기 중 초대가 있는 사람). 팀 생성 폼의 팀원 후보에서 뺀다
class InvitationResponse(BaseModel):
    invitation_id: int
    kind: InvitationKind
    status: Literal["PENDING", "ACCEPTED"]
    project_id: int
    project_name: str
    project_team_id: int | None
    team_name: str | None
    invited_by: str
    invitee_user_id: int
    invitee_name: str
    created_at: datetime
    excluded_user_ids: list[int] = []


# ---------- PM·PMO 전체 현황 (GET /projects/{project_id}/overview) ----------


class OverviewStats(BaseModel):
    head_documents: int
    pending_approvals: int
    avg_approval_days: float | None = Field(
        description="승인권자가 따로 처리한 승인·반려의 평균 소요 일수. 처리한 건이 없으면 null"
    )
    decided_today: int = Field(description="오늘(KST) 승인권자가 처리한 승인·반려 수")
    unread_alerts: int = Field(description="아직 응답하지 않은 변경 알림 수")
    overdue_alerts: int = Field(description="그중 2일이 지나 리마인드가 나간 알림 수")
    member_count: int = Field(description="참여 인원 (PM 포함)")


class OverviewTeam(BaseModel):
    project_team_id: int
    name: str
    leader_names: list[str]
    member_count: int
    document_count: int
    unread_alerts: int
    overdue_alerts: int = Field(description="미응답 중 리마인드가 나간 수")


class OverviewTeamResponse(BaseModel):
    """마지막 변경 알림을 받은 팀 하나의 응답 현황 (작업 필요/불필요를 누른 사람 수)."""

    team: str
    responded: int
    total: int


class OverviewDocument(BaseModel):
    document_id: int
    name: str
    team: str
    head_version: int | None = Field(default=None, description="HEAD가 없는 첫 제출이면 null")
    head_version_id: int | None = None
    submitter: str | None = Field(
        default=None, description="승인 대기면 대기 중인 제출자, 아니면 HEAD 버전 제출자"
    )
    approved_at: datetime | None = Field(default=None, description="HEAD 버전이 승인된 시각")
    approval_policy: Literal["REQUIRED", "SKIP"]
    state: Literal["HEAD", "PENDING_APPROVAL"]
    pending_version_id: int | None = None
    approver: str | None = None
    requested_at: datetime | None = None
    updated_at: datetime
    read_counts: list[OverviewTeamResponse] = Field(
        description="마지막 변경 알림의 수신 팀별 응답. 알림이 나간 적 없으면 빈 배열"
    )


class ProjectOverviewResponse(BaseModel):
    stats: OverviewStats
    teams: list[OverviewTeam]
    documents: list[OverviewDocument]
