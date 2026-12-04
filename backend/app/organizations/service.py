from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import service as auth_service
from app.core.enums import YN, VerificationPurpose
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.core.security import hash_password
from app.organizations import repository as org_repo
from app.organizations.models import Company, Department, User, UserLevel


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


# 내 회사의 재직 직원 목록 조회
async def get_company_users(db: AsyncSession, current_user: User) -> list[User]:
    if current_user.company_id is None:
        raise NotFoundError("소속 회사를 찾을 수 없습니다.")

    return await org_repo.get_active_company_users(db, current_user.company_id)


# 직원 권한 변경: ADMIN만 가능. 본인과 다른 ADMIN은 바꿀 수 없음
async def update_user_type(
    db: AsyncSession, current_user: User, user_id: int, user_type: UserLevel
) -> User:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("직원 권한을 변경할 권한이 없습니다.")

    if user_id == current_user.user_id:
        raise ForbiddenError("본인 권한은 변경할 수 없습니다.")

    target = await org_repo.get_active_user_by_id(db, user_id)

    if target is None or target.company_id != current_user.company_id:
        raise NotFoundError("사용자를 찾을 수 없습니다.")

    if target.user_type == UserLevel.ADMIN:
        raise ForbiddenError("ADMIN 권한은 변경할 수 없습니다.")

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


# 직원 삭제(비활성화): ADMIN만 가능. 본인과 다른 ADMIN은 삭제할 수 없음
async def delete_user(db: AsyncSession, current_user: User, user_id: int) -> None:
    if current_user.user_type != UserLevel.ADMIN:
        raise ForbiddenError("직원을 삭제할 권한이 없습니다.")

    if user_id == current_user.user_id:
        raise ForbiddenError("본인 계정은 삭제할 수 없습니다.")

    target = await org_repo.get_active_user_by_id(db, user_id)

    if target is None or target.company_id != current_user.company_id:
        raise NotFoundError("사용자를 찾을 수 없습니다.")

    if target.user_type == UserLevel.ADMIN:
        raise ForbiddenError("ADMIN 계정은 삭제할 수 없습니다.")

    # 소프트 삭제 + refresh 토큰 제거: 로그인·토큰 재발급·API 호출이 모두 막힘
    target.is_deleted = YN.Y
    target.refresh_token = None
    await db.flush()
