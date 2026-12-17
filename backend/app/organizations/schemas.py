from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.types import INT4_MAX, Id
from app.organizations.models import UserLevel, UserStatus


# 내 회사 조회 응답
class CompanyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    company_id: int
    name: str | None
    email_domain: str


# 회사 직원 1명 응답
class CompanyUserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: int
    dept_id: int | None
    name: str
    email: str
    user_type: UserLevel
    status: UserStatus


DEFAULT_USER_PAGE_SIZE = 20
MAX_USER_PAGE_SIZE = 100
NO_DEPARTMENT = "none"


# 회사 직원 목록 query: 페이지 + 검색 조건 (보낸 조건만 적용)
class CompanyUsersQuery(BaseModel):
    page: int = Field(default=1, ge=1, le=INT4_MAX)
    size: int = Field(default=DEFAULT_USER_PAGE_SIZE, ge=1, le=MAX_USER_PAGE_SIZE)
    # 부서 id, 또는 "none"(부서 없음)
    dept_id: str | None = Field(default=None, pattern=r"^([1-9][0-9]*|none)$")
    # 이름·이메일 부분 일치
    q: str | None = Field(default=None, max_length=100)
    user_type: list[UserLevel] = Field(default_factory=list)

    # DB id 범위(INTEGER)를 넘는 부서 id는 조회 전에 막음
    @field_validator("dept_id")
    @classmethod
    def check_dept_id_range(cls, v: str | None) -> str | None:
        if v is not None and v != NO_DEPARTMENT and int(v) > INT4_MAX:
            raise ValueError("올바르지 않은 부서입니다.")

        return v

    @field_validator("q")
    @classmethod
    def strip_q(cls, v: str | None) -> str | None:
        if v is None:
            return None

        return v.strip() or None


# 회사 직원 목록 응답 (한 페이지)
class CompanyUsersResponse(BaseModel):
    users: list[CompanyUserResponse]
    total: int
    page: int
    size: int


# 내 정보 조회 응답
class MeResponse(CompanyUserResponse):
    company_id: int


# 직원 권한 변경 api request: LIMITED·MANAGER·ADMIN 중 하나
class UserTypeUpdateRequest(BaseModel):
    user_type: UserLevel


# 부서 생성 api request
class DepartmentCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    description: str = Field(min_length=1, max_length=255)

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        v = v.strip()

        if not v:
            raise ValueError("부서 이름을 입력해주세요.")

        return v

    @field_validator("description")
    @classmethod
    def strip_description(cls, v: str) -> str:
        v = v.strip()

        if not v:
            raise ValueError("부서 설명을 입력해주세요.")

        return v


# 부서 수정 api request: 보낸 항목만 수정
class DepartmentUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    description: str | None = Field(default=None, min_length=1, max_length=255)

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str | None) -> str | None:
        if v is None:
            return v

        v = v.strip()

        if not v:
            raise ValueError("부서 이름을 입력해주세요.")

        return v

    @field_validator("description")
    @classmethod
    def strip_description(cls, v: str | None) -> str | None:
        if v is None:
            return v

        v = v.strip()

        if not v:
            raise ValueError("부서 설명을 입력해주세요.")

        return v


# 부서 생성 api response
class DepartmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dept_id: int
    name: str
    description: str | None


# 부서 목록의 부서 1개: 재직 직원 수 포함
class DepartmentListItem(DepartmentResponse):
    member_count: int


class DepartmentListResponse(BaseModel):
    departments: list[DepartmentListItem]


# 회사 정보 수정 api request: 메일 도메인은 바꿀 수 없음
class CompanyUpdateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=50)

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        v = v.strip()

        if not v:
            raise ValueError("회사 이름을 입력해주세요.")

        return v


# 직원 부서 이동 api request
class UserDepartmentUpdateRequest(BaseModel):
    dept_id: Id


# 엑셀 일괄 등록: 행 하나의 검증 결과 (errors가 비어 있으면 등록 가능)
class UserImportRowResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    row_number: int
    name: str
    email: str
    dept_name: str
    user_type: UserLevel | None
    errors: list[str]


# 엑셀 일괄 등록 미리보기 응답: DB에는 저장하지 않음
class UserImportPreviewResponse(BaseModel):
    rows: list[UserImportRowResponse]
    valid_count: int
    error_count: int


# 엑셀 일괄 등록 응답: 정상 행만 등록하고 오류 행은 그대로 돌려줌
class UserImportResponse(BaseModel):
    created_count: int
    skipped_rows: list[UserImportRowResponse]
