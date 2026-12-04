from fastapi import APIRouter, status

from app.auth.dependencies import CurrentUser
from app.db.session import SessionDep
from app.organizations import service
from app.organizations.schemas import (
    CompanyResponse,
    CompanyUpdateRequest,
    CompanyUserResponse,
    CompanyUsersResponse,
    DepartmentCreateRequest,
    DepartmentListResponse,
    DepartmentResponse,
    DepartmentUpdateRequest,
    MeResponse,
    UserDepartmentUpdateRequest,
    UserTypeUpdateRequest,
)

router = APIRouter(prefix="/companies", tags=["companies"])
users_router = APIRouter(prefix="/users", tags=["users"])


# 내 회사 조회
@router.get("", response_model=CompanyResponse)
async def get_my_company(db: SessionDep, current_user: CurrentUser):
    return await service.get_my_company(db, current_user)


# 내 회사 직원 목록 조회: 프로젝트 멤버 추가 시 대상 선택에 사용
@router.get("/users", response_model=CompanyUsersResponse)
async def get_company_users(db: SessionDep, current_user: CurrentUser):
    users = await service.get_company_users(db, current_user)
    return {"users": users}


# 직원 권한 변경: ADMIN만 가능, LIMITED·MANAGER 사이에서만 변경
@router.patch("/users/{user_id}/user-type", response_model=CompanyUserResponse)
async def update_user_type(
    user_id: int,
    body: UserTypeUpdateRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.update_user_type(db, current_user, user_id, body.user_type)


# 회사 정보 수정: ADMIN만 가능, 회사 이름만 변경
@router.patch("", response_model=CompanyResponse)
async def update_company(
    body: CompanyUpdateRequest, db: SessionDep, current_user: CurrentUser
):
    return await service.update_company(db, current_user, body.name)


# 직원 부서 이동: ADMIN만 가능
@router.patch("/users/{user_id}/department", response_model=CompanyUserResponse)
async def update_user_department(
    user_id: int,
    body: UserDepartmentUpdateRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.update_user_department(db, current_user, user_id, body.dept_id)


# 직원 삭제(비활성화): ADMIN만 가능, 본인·ADMIN 제외
@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(user_id: int, db: SessionDep, current_user: CurrentUser):
    await service.delete_user(db, current_user, user_id)


# 부서 생성: ADMIN만 가능, 삭제된 같은 이름의 부서는 복구
@router.post(
    "/departments",
    response_model=DepartmentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_department(
    body: DepartmentCreateRequest, db: SessionDep, current_user: CurrentUser
):
    return await service.create_department(
        db, current_user, body.name, body.description
    )


# 내 회사 부서 목록 조회
@router.get("/departments", response_model=DepartmentListResponse)
async def get_departments(db: SessionDep, current_user: CurrentUser):
    departments = await service.get_company_departments(db, current_user)
    return {"departments": departments}


# 부서 수정: ADMIN만 가능, 보낸 항목만 변경
@router.patch("/departments/{dept_id}", response_model=DepartmentResponse)
async def update_department(
    dept_id: int,
    body: DepartmentUpdateRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.update_department(
        db, current_user, dept_id, body.name, body.description
    )


# 부서 삭제: ADMIN만 가능, 소속 직원은 부서 없음으로 변경
@router.delete("/departments/{dept_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_department(dept_id: int, db: SessionDep, current_user: CurrentUser):
    await service.delete_department(db, current_user, dept_id)


# 내 정보 조회: 로그인 사용자 본인
@users_router.get("/me", response_model=MeResponse)
async def get_me(current_user: CurrentUser):
    return current_user
