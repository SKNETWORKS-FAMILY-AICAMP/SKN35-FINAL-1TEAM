import logging
from pathlib import Path
from tempfile import TemporaryDirectory

import anyio
from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import mailer
from app.auth import service as auth_service
from app.core.config import settings
from app.core.enums import YN, VerificationPurpose
from app.core.exceptions import (
    AppError,
    ConflictError,
    ContentTooLargeError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.core.security import create_account_invitation_token, hash_password
from app.organizations import repository as org_repo
from app.organizations import rules
from app.organizations.models import Company, Department, User, UserLevel, UserStatus
from app.organizations.schemas import (
    NO_DEPARTMENT,
    CompanyUserResponse,
    CompanyUsersQuery,
    CompanyUsersResponse,
    DepartmentListItem,
    UserImportPreviewResponse,
    UserImportResponse,
    UserImportRowResponse,
)
from app.projects import repository as project_repo
from app.projects.models import ProjectMemberRole
from app.safety.guardrails.doc_guard.file_guard import check_file
from app.safety.guardrails.virus import make_scanner

logger = logging.getLogger(__name__)


# 회사 첫 등록: 도메인 중복을 확인하고 회사명과 함께 인증번호 발송
async def send_company_verification(
    db: AsyncSession, redis: Redis, company_name: str, email: str
) -> None:
    email_domain = auth_service.get_email_domain(email)

    if await org_repo.get_company_by_email_domain(db, email_domain):
        raise ConflictError("이미 등록된 회사입니다. 직원 회원가입을 이용해 주세요.")

    await auth_service.send_email_verification(
        db, redis, email, VerificationPurpose.COMPANY_REGISTER, company_name
    )


# 회사 등록 전체 흐름: 메일 인증 확인 → 도메인 중복 확인 → 회사·ADMIN 계정 생성
async def register_company(
    db: AsyncSession,
    verification_token: str,
    name: str,
    password: str,
) -> tuple[Company, User]:
    email, company_name = auth_service.get_verified_email(
        verification_token, VerificationPurpose.COMPANY_REGISTER
    )
    email_domain = auth_service.get_email_domain(email)

    if await org_repo.get_company_by_email_domain(db, email_domain):
        raise ConflictError("이미 등록된 회사입니다.")

    if await org_repo.email_exists(db, email):
        raise ConflictError("이미 가입된 이메일입니다.")

    try:
        company = await org_repo.create_company(db, company_name, email_domain)
        user = await org_repo.create_user(
            db,
            company_id=company.company_id,
            name=name,
            email=email,
            password_hash=hash_password(password),
            user_type=UserLevel.ADMIN,
        )
    except IntegrityError:
        # 같은 도메인으로 동시에 두 요청이 들어온 경우 UNIQUE 제약에서 걸림
        raise ConflictError("이미 등록된 회사입니다.") from None

    return company, user


# 내 회사 조회
async def get_my_company(db: AsyncSession, current_user: User) -> Company:
    if current_user.company_id is None:
        raise NotFoundError("소속 회사를 찾을 수 없습니다.")

    company = await org_repo.get_company_by_id(db, current_user.company_id)

    if company is None:
        raise NotFoundError("소속 회사를 찾을 수 없습니다.")

    return company


# 내 회사의 재직 직원 목록 조회 (한 페이지, 이름순): 부서·이름/이메일·권한으로 거름
async def get_company_users(
    db: AsyncSession, current_user: User, query: CompanyUsersQuery
) -> CompanyUsersResponse:
    if current_user.company_id is None:
        raise NotFoundError("소속 회사를 찾을 수 없습니다.")

    no_department = query.dept_id == NO_DEPARTMENT
    users, total = await org_repo.get_active_company_users_page(
        db,
        current_user.company_id,
        offset=(query.page - 1) * query.size,
        limit=query.size,
        dept_id=None if no_department or query.dept_id is None else int(query.dept_id),
        no_department=no_department,
        keyword=query.q,
        user_types=query.user_type,
    )

    return CompanyUsersResponse(
        users=[CompanyUserResponse.model_validate(user) for user in users],
        total=total,
        page=query.page,
        size=query.size,
    )


# ADMIN을 강등·삭제한 뒤에도 회사에 ADMIN이 1명 이상 남는지 확인
# 회사 행을 잠가 두 ADMIN을 동시에 처리해도 ADMIN이 0명이 되지 않게 함
async def _ensure_other_admin(db: AsyncSession, target: User) -> None:
    await org_repo.get_company_for_update(db, target.company_id)

    if await org_repo.count_active_admins(db, target.company_id, target.user_id) == 0:
        raise ConflictError("회사에는 ADMIN이 최소 1명 있어야 합니다.")


# 직원 권한 변경: ADMIN만 가능. 본인·다른 ADMIN도 변경 가능 (ADMIN은 최소 1명 유지)
# 프로젝트 PM은 LIMITED로 내릴 수 없음 (PM은 MANAGER·ADMIN만)
async def update_user_type(
    db: AsyncSession, current_user: User, user_id: int, user_type: UserLevel
) -> User:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("직원 권한을 변경할 권한이 없습니다.")

    target = await org_repo.get_active_user_by_id(db, user_id)

    if target is None or target.company_id != current_user.company_id:
        raise NotFoundError("사용자를 찾을 수 없습니다.")

    if target.user_type == user_type:
        return target

    if target.user_type == UserLevel.ADMIN:
        await _ensure_other_admin(db, target)

    if user_type == UserLevel.LIMITED:
        # 종료된 프로젝트 포함, PM인 프로젝트를 한 번에 알려줌
        pm_projects = [
            project_name
            for member, project_name, _ in await project_repo.get_user_memberships(
                db, target.user_id
            )
            if member.role == ProjectMemberRole.PM
        ]

        if pm_projects:
            raise ConflictError(
                f"{target.name} 님은 다음 프로젝트의 PM이라 일반 권한으로 바꿀 수 없습니다: "
                f"{', '.join(pm_projects)}. PM을 먼저 넘겨주세요."
            )

    target.user_type = user_type
    await db.flush()

    return target


# 회사 내의 부서 생성: 삭제된 같은 이름의 부서가 있으면 복구
async def create_department(
    db: AsyncSession, current_user: User, name: str, description: str
) -> Department:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("부서 생성 권한이 없습니다.")

    if current_user.company_id is None:
        raise NotFoundError("소속 회사를 찾을 수 없습니다.")

    company = await org_repo.get_company_for_update(db, current_user.company_id)

    if company is None:
        raise NotFoundError("소속 회사를 찾을 수 없습니다.")

    department = await org_repo.get_department_by_name(db, company.company_id, name)

    if department is not None:
        if department.is_deleted == YN.N:
            raise ConflictError("이미 존재하는 부서입니다.")

        # 삭제된 같은 이름의 부서는 UNIQUE 제약 때문에 새로 만들지 않고 복구
        department.is_deleted = YN.N
        department.description = description
        await db.flush()

        return department

    return await org_repo.create_department(db, company.company_id, name, description)


# 내 회사의 부서 목록 조회
async def get_company_departments(
    db: AsyncSession, current_user: User
) -> list[Department]:
    if current_user.company_id is None:
        raise NotFoundError("소속 회사를 찾을 수 없습니다.")

    return await org_repo.get_company_departments(db, current_user.company_id)


# 내 회사의 부서 목록과 부서별 재직 직원 수 조회
async def get_company_department_items(
    db: AsyncSession, current_user: User
) -> list[DepartmentListItem]:
    departments = await get_company_departments(db, current_user)
    counts = await org_repo.count_users_by_department(db, current_user.company_id)

    return [
        DepartmentListItem(
            dept_id=department.dept_id,
            name=department.name,
            description=department.description,
            member_count=counts.get(department.dept_id, 0),
        )
        for department in departments
    ]


# 회사 정보 수정: ADMIN만 가능. 회사 이름만 바꿀 수 있음
async def update_company(db: AsyncSession, current_user: User, name: str) -> Company:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("회사 정보를 수정할 권한이 없습니다.")

    company = await get_my_company(db, current_user)

    company.name = name
    await db.flush()

    return company


# 부서 수정: ADMIN만 가능. 보낸 항목만 바꿈
async def update_department(
    db: AsyncSession,
    current_user: User,
    dept_id: int,
    name: str | None,
    description: str | None,
) -> Department:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("부서를 수정할 권한이 없습니다.")

    if current_user.company_id is None:
        raise NotFoundError("소속 회사를 찾을 수 없습니다.")

    company = await org_repo.get_company_for_update(db, current_user.company_id)

    if company is None:
        raise NotFoundError("소속 회사를 찾을 수 없습니다.")

    department = await org_repo.get_company_department(db, company.company_id, dept_id)

    if department is None:
        raise NotFoundError("부서를 찾을 수 없습니다.")

    if name is not None and name != department.name:
        # 삭제된 부서도 UNIQUE 제약에 걸리므로 함께 확인
        if await org_repo.department_name_exists(db, company.company_id, name):
            raise ConflictError("이미 존재하는 부서 이름입니다.")

        department.name = name

    if description is not None:
        department.description = description

    await db.flush()

    return department


# 부서 삭제: ADMIN만 가능. 소속 직원은 부서 없음으로 바꾼 뒤 소프트 삭제
async def delete_department(db: AsyncSession, current_user: User, dept_id: int) -> None:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("부서를 삭제할 권한이 없습니다.")

    if current_user.company_id is None:
        raise NotFoundError("소속 회사를 찾을 수 없습니다.")

    department = await org_repo.get_company_department(
        db, current_user.company_id, dept_id
    )

    if department is None:
        raise NotFoundError("부서를 찾을 수 없습니다.")

    await org_repo.clear_users_department(db, department.dept_id)

    department.is_deleted = YN.Y
    await db.flush()


# 직원 부서 이동: ADMIN만 가능. 같은 회사의 삭제되지 않은 부서로만 이동
async def update_user_department(
    db: AsyncSession, current_user: User, user_id: int, dept_id: int
) -> User:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("직원 부서를 변경할 권한이 없습니다.")

    target = await org_repo.get_active_user_by_id(db, user_id)

    if target is None or target.company_id != current_user.company_id:
        raise NotFoundError("사용자를 찾을 수 없습니다.")

    department = await org_repo.get_company_department(
        db, current_user.company_id, dept_id
    )

    if department is None:
        raise NotFoundError("부서를 찾을 수 없습니다.")

    target.dept_id = department.dept_id
    await db.flush()

    return target


# 직원 삭제(비활성화): ADMIN만 가능. 본인·다른 ADMIN도 삭제 가능 (ADMIN은 최소 1명 유지)
# 프로젝트 PM·팀의 마지막 PL이면 불가, 그 외에는 프로젝트 멤버에서 빼고 대기 중 초대 삭제
async def delete_user(db: AsyncSession, current_user: User, user_id: int) -> None:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("직원을 삭제할 권한이 없습니다.")

    target = await org_repo.get_active_user_by_id(db, user_id)

    if target is None or target.company_id != current_user.company_id:
        raise NotFoundError("사용자를 찾을 수 없습니다.")

    if target.user_type == UserLevel.ADMIN:
        await _ensure_other_admin(db, target)

    # PM이거나 팀의 마지막 PL이면 삭제 불가 (프로젝트에 PM·PL 없는 상태가 생기지 않게)
    # 직원 삭제는 모든 프로젝트에서 빼므로, 막히는 프로젝트를 한 번에 모두 알려줌
    memberships = await project_repo.get_user_memberships(db, target.user_id)
    blockers: list[str] = []

    for member, project_name, team_name in memberships:
        if member.role == ProjectMemberRole.PM:
            blockers.append(f"{project_name}(PM)")
        elif member.role == ProjectMemberRole.PL:
            # 같은 팀의 PL 강등·삭제와 동시에 실행돼도 마지막 PL이 빠지지 않게 팀을 잠금
            await project_repo.lock_project_team(db, member.project_team_id)

            if await project_repo.count_team_pls(db, member.project_team_id) > 1:
                continue

            blockers.append(f"{project_name} - {team_name}(마지막 PL)")

    if blockers:
        raise ConflictError(
            f"{target.name} 님은 다음 프로젝트에서 PM 또는 팀의 마지막 PL이라 삭제할 수 없습니다: "
            f"{', '.join(blockers)}. PM을 넘기거나 다른 PL을 먼저 지정해주세요."
        )

    # 프로젝트에서 빼고, 받은 대기 중 초대도 지움
    await project_repo.soft_delete_user_members(db, target.user_id)
    await project_repo.delete_user_pending_invitations(db, target.user_id)

    # 소프트 삭제 + refresh 토큰 제거: 로그인·토큰 재발급·API 호출이 모두 막힘
    target.is_deleted = YN.Y
    target.refresh_token = None
    await db.flush()


# 직원 엑셀 일괄 등록 샘플 양식: ADMIN만 가능. 두 번째 시트에 현재 부서 목록을 넣음
async def get_user_import_template(db: AsyncSession, current_user: User) -> bytes:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("직원을 등록할 권한이 없습니다.")

    departments = await get_company_departments(db, current_user)

    return rules.build_import_template([d.name for d in departments])


def _check_and_read_import(filename: str, content: bytes) -> list[rules.ImportRow]:
    scanner = make_scanner(settings.CLAMAV_ENABLED, settings.CLAMAV_HOST, settings.CLAMAV_PORT)
    with TemporaryDirectory(prefix="employee-import-") as directory:
        path = Path(directory) / "employees.xlsx"
        path.write_bytes(content)
        check_file(path, filename, scanner, max_size=rules.MAX_IMPORT_FILE_BYTES)
    return rules.read_import_file(content)


# 엑셀 일괄 등록 공통: ADMIN 확인 → 파일 검사·읽기 → 행마다 검증
async def _read_user_import(
    db: AsyncSession, current_user: User, filename: str | None, content: bytes
) -> tuple[Company, list[rules.ImportRow], dict[str, int]]:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("직원을 등록할 권한이 없습니다.")

    if not filename or Path(filename).suffix.lower() != ".xlsx":
        raise AppError("엑셀(.xlsx) 파일만 올릴 수 있습니다.")

    if len(content) > rules.MAX_IMPORT_FILE_BYTES:
        raise ContentTooLargeError("파일은 5MB 이하만 올릴 수 있습니다.")

    try:
        rows = await anyio.to_thread.run_sync(_check_and_read_import, filename, content)
    except rules.ImportFileError as e:
        raise AppError(str(e)) from None
    except OSError as exc:
        raise ServiceUnavailableError("직원 파일을 검사할 수 없습니다.") from exc

    company = await get_my_company(db, current_user)
    departments = await org_repo.get_company_departments(db, company.company_id)
    dept_ids_by_name = {d.name: d.dept_id for d in departments}

    rules.validate_import_rows(
        rows,
        email_domain=company.email_domain,
        dept_ids_by_name=dept_ids_by_name,
        registered_emails=await org_repo.get_existing_emails(
            db, [row.email for row in rows if row.email]
        ),
    )

    return company, rows, dept_ids_by_name


# 엑셀 일괄 등록 미리보기: 검증 결과만 돌려주고 DB에는 저장하지 않음
async def preview_user_import(
    db: AsyncSession, current_user: User, filename: str | None, content: bytes
) -> UserImportPreviewResponse:
    _, rows, _ = await _read_user_import(db, current_user, filename, content)
    error_count = sum(1 for row in rows if row.errors)

    return UserImportPreviewResponse(
        rows=[UserImportRowResponse.model_validate(row) for row in rows],
        valid_count=len(rows) - error_count,
        error_count=error_count,
    )


# 엑셀 일괄 등록: 같은 파일을 다시 검증한 뒤 정상 행만 초대 상태로 생성
# 반환: (응답, 회사 이름, 초대 메일 보낼 (이메일, 토큰) 목록) - 메일은 commit 뒤에 보냄
async def import_users(
    db: AsyncSession, current_user: User, filename: str | None, content: bytes
) -> tuple[UserImportResponse, str | None, list[tuple[str, str]]]:
    company, rows, dept_ids_by_name = await _read_user_import(
        db, current_user, filename, content
    )
    valid_rows = [row for row in rows if not row.errors]

    if not valid_rows:
        raise AppError(
            "등록할 수 있는 직원이 없습니다. 오류를 고친 뒤 다시 올려 주세요."
        )

    try:
        users = await org_repo.create_invited_users(
            db,
            company.company_id,
            [
                (row.name, row.email, dept_ids_by_name[row.dept_name], row.user_type)
                for row in valid_rows
            ],
        )
    except IntegrityError:
        # 검증과 저장 사이에 같은 이메일이 가입된 경우
        raise ConflictError(
            "그 사이 가입된 이메일이 있습니다. 파일을 다시 확인해 주세요."
        ) from None

    response = UserImportResponse(
        created_count=len(users),
        skipped_rows=[
            UserImportRowResponse.model_validate(row) for row in rows if row.errors
        ],
    )
    invitations = [
        (user.email, create_account_invitation_token(user.user_id)) for user in users
    ]

    return response, company.name, invitations


# 초대 메일 여러 통 발송 (응답 후 백그라운드에서 실행, 실패한 메일은 로그만 남김)
async def send_account_invitations(
    company_name: str | None, invitations: list[tuple[str, str]]
) -> None:
    for email, token in invitations:
        try:
            await mailer.send_account_invitation(
                email,
                company_name,
                token,
                settings.ACCOUNT_INVITATION_TOKEN_EXPIRE_DAYS,
            )
        except ServiceUnavailableError:
            logger.warning("계정 초대 메일 발송 실패: %s", email)


# 초대 메일 재발송: ADMIN만 가능. 아직 비밀번호를 정하지 않은 직원만
async def resend_account_invitation(
    db: AsyncSession, current_user: User, user_id: int
) -> None:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("초대 메일을 보낼 권한이 없습니다.")

    target = await org_repo.get_active_user_by_id(db, user_id)

    if target is None or target.company_id != current_user.company_id:
        raise NotFoundError("사용자를 찾을 수 없습니다.")

    if target.status != UserStatus.INVITED:
        raise ConflictError("이미 비밀번호를 설정한 직원입니다.")

    company = await get_my_company(db, current_user)

    await mailer.send_account_invitation(
        target.email,
        company.name,
        create_account_invitation_token(target.user_id),
        settings.ACCOUNT_INVITATION_TOKEN_EXPIRE_DAYS,
    )
