from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Query, Response, UploadFile, status

from app.auth.dependencies import CurrentUser
from app.core.types import IdPath
from app.db.session import SessionDep
from app.organizations import rules, service
from app.organizations.schemas import (
    CompanyResponse,
    CompanyUpdateRequest,
    CompanyUserResponse,
    CompanyUsersQuery,
    CompanyUsersResponse,
    DepartmentCreateRequest,
    DepartmentListResponse,
    DepartmentResponse,
    DepartmentUpdateRequest,
    MeResponse,
    UserDepartmentUpdateRequest,
    UserImportPreviewResponse,
    UserImportResponse,
    UserTypeUpdateRequest,
)

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
IMPORT_TEMPLATE_FILENAME = "직원_등록_양식.xlsx"


# 업로드 파일을 한도 + 1바이트까지만 읽음 (한도 초과 여부는 service가 판단)
async def _read_upload(file: UploadFile) -> bytes:
    return await file.read(rules.MAX_IMPORT_FILE_BYTES + 1)


router = APIRouter(prefix="/companies", tags=["companies"])
users_router = APIRouter(prefix="/users", tags=["users"])


# 내 회사 조회
@router.get("", response_model=CompanyResponse)
async def get_my_company(db: SessionDep, current_user: CurrentUser):
    return await service.get_my_company(db, current_user)


# 내 회사 직원 목록 조회 (페이지): 회사 관리 직원 표, 초대·멤버 추가·PM 지정 대상 검색에 사용
# ?page=1&size=20&dept_id=3|none&q=이름·이메일&user_type=MANAGER&user_type=ADMIN
@router.get("/users", response_model=CompanyUsersResponse)
async def get_company_users(
    query: Annotated[CompanyUsersQuery, Query()],
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.get_company_users(db, current_user, query)


# 직원 엑셀 일괄 등록 샘플 양식 다운로드: ADMIN만 가능
@router.get("/users/import-template")
async def get_user_import_template(db: SessionDep, current_user: CurrentUser):
    content = await service.get_user_import_template(db, current_user)
    return Response(
        content,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": "attachment; "
            f"filename*=UTF-8''{quote(IMPORT_TEMPLATE_FILENAME)}"
        },
    )


# 직원 엑셀 일괄 등록 미리보기: 행별 검증 결과만 반환 (저장 안 함)
@router.post("/users/import/preview", response_model=UserImportPreviewResponse)
async def preview_user_import(
    file: UploadFile, db: SessionDep, current_user: CurrentUser
):
    return await service.preview_user_import(
        db, current_user, file.filename, await _read_upload(file)
    )


# 직원 엑셀 일괄 등록: 정상 행만 초대 상태로 만들고, 초대 메일은 commit 뒤 백그라운드로 발송
@router.post(
    "/users/import",
    response_model=UserImportResponse,
    status_code=status.HTTP_201_CREATED,
)
async def import_users(
    file: UploadFile,
    db: SessionDep,
    current_user: CurrentUser,
    background_tasks: BackgroundTasks,
):
    response, company_name, invitations = await service.import_users(
        db, current_user, file.filename, await _read_upload(file)
    )
    background_tasks.add_task(
        service.send_account_invitations, company_name, invitations
    )
    return response


# 초대 메일 재발송: ADMIN만 가능, 비밀번호를 아직 정하지 않은 직원만
@router.post("/users/{user_id}/invitation", status_code=status.HTTP_204_NO_CONTENT)
async def resend_account_invitation(
    user_id: IdPath, db: SessionDep, current_user: CurrentUser
):
    await service.resend_account_invitation(db, current_user, user_id)


# 직원 권한 변경: ADMIN만 가능, 본인·다른 ADMIN도 변경 가능 (ADMIN 최소 1명, PM은 LIMITED 불가)
@router.patch("/users/{user_id}/user-type", response_model=CompanyUserResponse)
async def update_user_type(
    user_id: IdPath,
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
    user_id: IdPath,
    body: UserDepartmentUpdateRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.update_user_department(db, current_user, user_id, body.dept_id)


# 직원 삭제(비활성화): ADMIN만 가능, 마지막 ADMIN·프로젝트 PM·팀의 마지막 PL 제외
@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(user_id: IdPath, db: SessionDep, current_user: CurrentUser):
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
    departments = await service.get_company_department_items(db, current_user)
    return {"departments": departments}


# 부서 수정: ADMIN만 가능, 보낸 항목만 변경
@router.patch("/departments/{dept_id}", response_model=DepartmentResponse)
async def update_department(
    dept_id: IdPath,
    body: DepartmentUpdateRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    return await service.update_department(
        db, current_user, dept_id, body.name, body.description
    )


# 부서 삭제: ADMIN만 가능, 소속 직원은 부서 없음으로 변경
@router.delete("/departments/{dept_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_department(dept_id: IdPath, db: SessionDep, current_user: CurrentUser):
    await service.delete_department(db, current_user, dept_id)


# 내 정보 조회: 로그인 사용자 본인
@users_router.get("/me", response_model=MeResponse)
async def get_me(current_user: CurrentUser):
    return current_user
