from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import YN
from app.organizations.models import Company, Department, User, UserLevel, UserStatus


# 삭제되지 않은 사용자를 이메일로 조회
async def get_active_user_by_email(db: AsyncSession, email: str) -> User | None:
    """삭제되지 않은 사용자를 이메일로 조회."""
    return await db.scalar(
        select(User).where(User.email == email, User.is_deleted == YN.N)
    )


# 사용자의 refresh 토큰 해시 저장 (None이면 삭제)
async def update_refresh_token(
    db: AsyncSession, user: User, refresh_token_hash: str | None
) -> None:
    """refresh 토큰 해시 저장. None이면 지움(로그아웃). commit은 get_db가 함."""
    user.refresh_token = refresh_token_hash
    await db.flush()


# refresh 토큰 교체: DB 해시가 아직 기존 토큰일 때만 새 해시로 바꿈
# 같은 토큰으로 동시에 재발급하면 먼저 바꾼 1건만 True (나머지는 행 잠금이 풀린 뒤 조건이 안 맞아 False)
async def rotate_refresh_token(
    db: AsyncSession, user_id: int, old_hash: str, new_hash: str
) -> bool:
    result = await db.execute(
        update(User)
        .where(
            User.user_id == user_id,
            User.refresh_token == old_hash,
            User.is_deleted == YN.N,
        )
        .values(refresh_token=new_hash)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


# 해당 이메일의 사용자가 있는지 확인 (삭제된 사용자 포함)
async def email_exists(db: AsyncSession, email: str) -> bool:
    """삭제된 사용자도 포함. email 컬럼이 UNIQUE라서."""
    return await db.scalar(select(exists().where(User.email == email)))


# 회사 행 생성 후 company_id를 받아 반환
async def create_company(db: AsyncSession, name: str, email_domain: str) -> Company:
    company = Company(name=name, email_domain=email_domain)
    db.add(company)
    await db.flush()  # company_id를 받아오기 위해
    return company


# 이미 쓰이는 이메일만 골라 반환 (삭제된 사용자 포함, email 컬럼이 UNIQUE라서)
async def get_existing_emails(db: AsyncSession, emails: list[str]) -> set[str]:
    if not emails:
        return set()

    result = await db.scalars(select(User.email).where(User.email.in_(emails)))
    return set(result)


# 초대 상태(비밀번호 없음) 사용자 여러 명을 한 번에 생성
async def create_invited_users(
    db: AsyncSession, company_id: int, users: list[tuple[str, str, int, UserLevel]]
) -> list[User]:
    """users: (이름, 이메일, 부서 id, 권한) 목록"""
    created = [
        User(
            company_id=company_id,
            dept_id=dept_id,
            name=name,
            email=email,
            password_hash=None,
            status=UserStatus.INVITED,
            user_type=user_type,
        )
        for name, email, dept_id, user_type in users
    ]
    db.add_all(created)
    await db.flush()
    return created


# 사용자 행 생성 후 반환
async def create_user(
    db: AsyncSession,
    *,
    company_id: int,
    dept_id: int | None = None,
    name: str,
    email: str,
    password_hash: str,
    user_type: UserLevel,
) -> User:
    user = User(
        company_id=company_id,
        dept_id=dept_id,
        name=name,
        email=email,
        password_hash=password_hash,
        user_type=user_type,
    )
    db.add(user)
    await db.flush()
    return user


# 삭제되지 않은 사용자를 id로 조회
async def get_active_user_by_id(db: AsyncSession, user_id: int) -> User | None:
    """삭제되지 않은 사용자를 id로 조회."""
    return await db.scalar(
        select(User).where(User.user_id == user_id, User.is_deleted == YN.N)
    )


# 삭제되지 않은 사용자들을 id 목록으로 조회
async def get_active_users_by_ids(db: AsyncSession, user_ids: list[int]) -> list[User]:
    result = await db.scalars(
        select(User).where(User.user_id.in_(user_ids), User.is_deleted == YN.N)
    )
    return list(result)


# 회사의 로그인 가능한 ADMIN 수 조회 (exclude_user_id: 권한 변경·삭제 대상 제외)
async def count_active_admins(
    db: AsyncSession, company_id: int, exclude_user_id: int
) -> int:
    return await db.scalar(
        select(func.count(User.user_id)).where(
            User.company_id == company_id,
            User.user_type == UserLevel.ADMIN,
            User.status == UserStatus.ACTIVE,
            User.is_deleted == YN.N,
            User.user_id != exclude_user_id,
        )
    )


# 회사 id로 회사 조회
async def get_company_by_id(db: AsyncSession, company_id: int) -> Company | None:
    return await db.scalar(select(Company).where(Company.company_id == company_id))


# LIKE 검색어의 %, _, \ 를 글자 그대로 찾도록 이스케이프
def _like_pattern(keyword: str) -> str:
    escaped = (
        keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    return f"%{escaped}%"


# 회사의 재직 직원 한 페이지와 조건에 맞는 전체 수 조회 (이름순)
# dept_id: 부서 id, None이면 부서 조건 없음 / no_department: 부서 없는 직원만
async def get_active_company_users_page(
    db: AsyncSession,
    company_id: int,
    *,
    offset: int,
    limit: int,
    dept_id: int | None = None,
    no_department: bool = False,
    keyword: str | None = None,
    user_types: list[UserLevel] | None = None,
) -> tuple[list[User], int]:
    conditions = [User.company_id == company_id, User.is_deleted == YN.N]

    if no_department:
        conditions.append(User.dept_id.is_(None))
    elif dept_id is not None:
        conditions.append(User.dept_id == dept_id)

    if keyword:
        pattern = _like_pattern(keyword)
        conditions.append(
            or_(
                User.name.ilike(pattern, escape="\\"),
                User.email.ilike(pattern, escape="\\"),
            )
        )

    if user_types:
        conditions.append(User.user_type.in_(user_types))

    total = await db.scalar(select(func.count(User.user_id)).where(*conditions))
    result = await db.scalars(
        select(User)
        .where(*conditions)
        .order_by(User.name, User.user_id)
        .offset(offset)
        .limit(limit)
    )
    return list(result), total


# 회사의 부서별 재직 직원 수 조회 (직원이 없는 부서는 빠짐)
async def count_users_by_department(db: AsyncSession, company_id: int) -> dict[int, int]:
    result = await db.execute(
        select(User.dept_id, func.count(User.user_id))
        .where(
            User.company_id == company_id,
            User.is_deleted == YN.N,
            User.dept_id.is_not(None),
        )
        .group_by(User.dept_id)
    )
    return {dept_id: count for dept_id, count in result.all()}


# 메일 도메인으로 회사 조회
async def get_company_by_email_domain(
    db: AsyncSession, email_domain: str
) -> Company | None:
    return await db.scalar(select(Company).where(Company.email_domain == email_domain))


# 회사의 삭제되지 않은 부서 목록 조회
async def get_company_departments(
    db: AsyncSession, company_id: int
) -> list[Department]:
    result = await db.scalars(
        select(Department)
        .where(Department.company_id == company_id, Department.is_deleted == YN.N)
        .order_by(Department.name, Department.dept_id)
    )
    return list(result)


# 해당 회사에 속한 삭제되지 않은 부서 조회
async def get_company_department(
    db: AsyncSession, company_id: int, dept_id: int
) -> Department | None:
    return await db.scalar(
        select(Department).where(
            Department.dept_id == dept_id,
            Department.company_id == company_id,
            Department.is_deleted == YN.N,
        )
    )


# 회사 행을 잠구고 조회(같은 회사의 생성 요청을 순서대로 처리)
async def get_company_for_update(db: AsyncSession, company_id: int) -> Company | None:
    return await db.scalar(
        select(Company).where(Company.company_id == company_id).with_for_update()
    )


# 회사의 같은 이름의 부서가 있는지 확인 (UNIQUE 제약이라 삭제된 부서도 포함)
async def department_name_exists(db: AsyncSession, company_id: int, name: str) -> bool:
    return await db.scalar(
        select(
            exists().where(Department.company_id == company_id, Department.name == name)
        )
    )


# 부서 행 생성 후 반환
async def create_department(
    db: AsyncSession, company_id: int, name: str, description: str
) -> Department:
    department = Department(company_id=company_id, name=name, description=description)
    db.add(department)

    await db.flush()

    return department


# 회사의 부서를 이름으로 조회 (삭제된 부서 포함)
async def get_department_by_name(
    db: AsyncSession, company_id: int, name: str
) -> Department | None:
    return await db.scalar(
        select(Department).where(
            Department.company_id == company_id, Department.name == name
        )
    )


# 부서 소속 직원들의 부서를 해제
async def clear_users_department(db: AsyncSession, dept_id: int) -> None:
    await db.execute(update(User).where(User.dept_id == dept_id).values(dept_id=None))
