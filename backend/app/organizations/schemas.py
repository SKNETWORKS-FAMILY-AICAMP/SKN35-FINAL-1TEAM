from pydantic import BaseModel, ConfigDict, Field, field_validator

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


# 회사 직원 목록 응답
class CompanyUsersResponse(BaseModel):
    users: list[CompanyUserResponse]


# 내 정보 조회 응답
class MeResponse(CompanyUserResponse):
    company_id: int


# 직원 권한 변경 api request: ADMIN 권한은 부여할 수 없음
class UserTypeUpdateRequest(BaseModel):
    user_type: UserLevel

    @field_validator("user_type")
    @classmethod
    def not_admin(cls, v: UserLevel) -> UserLevel:
        if v == UserLevel.ADMIN:
            raise ValueError("ADMIN 권한은 부여할 수 없습니다.")
        return v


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


class DepartmentListResponse(BaseModel):
    departments: list[DepartmentResponse]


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
    dept_id: int = Field(gt=0)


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
