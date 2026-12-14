"""OAuth 액세스 토큰으로 MCP 사용자를 식별하고 접근 정책·scope를 검사한다."""

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import YN
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.mcp_auth import repository as token_repo
from app.mcp_auth.models import MCPAuth
from app.mcp_auth.schemas import MCPScope
from app.mcp_auth.settings import resource_url
from app.mcp_auth.tokens import ACCESS_PATTERN, hash_oauth_token
from app.organizations import repository as user_repo
from app.organizations.models import User, UserStatus


@dataclass(frozen=True)
class MCPAccessPolicy:
    """None은 제한 없음, 빈 집합은 모두 차단. 두 조건은 AND로 적용한다.

    기본 정책은 삭제되지 않은 ACTIVE 사용자를 허용한다. LIMITED는 일반
    사용자이므로 차단하지 않는다. 프로젝트·문서 권한은 각 서비스가 검사한다.
    """

    allowed_user_ids: frozenset[int] | None = None
    allowed_company_ids: frozenset[int] | None = None

    def __post_init__(self) -> None:
        # 호출자가 mutable set을 전달해도 요청 도중 정책이 바뀌지 않게 복사한다.
        for name in ("allowed_user_ids", "allowed_company_ids"):
            values = getattr(self, name)
            if values is not None:
                values = frozenset(values)
                if any(type(value) is not int or value <= 0 for value in values):
                    raise ValueError(f"{name}에는 양의 정수 ID만 지정할 수 있습니다.")
                object.__setattr__(self, name, values)

    def check(self, user: User) -> None:
        if (
            self.allowed_user_ids is not None
            and user.user_id not in self.allowed_user_ids
        ) or (
            self.allowed_company_ids is not None
            and user.company_id not in self.allowed_company_ids
        ):
            raise ForbiddenError("MCP 접근이 허용되지 않은 사용자입니다.")


@dataclass(frozen=True)
class MCPIdentity:
    user: User = field(repr=False)
    token_id: int
    scopes: frozenset[MCPScope]


def _access_token(authorization: str | None) -> str:
    """Authorization 헤더만 허용한다. URL·쿠키·도구 인자는 인증에 쓰지 않는다."""
    if not authorization:
        raise UnauthorizedError("MCP OAuth 액세스 토큰이 필요합니다.")
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise UnauthorizedError("Authorization: Bearer <mcp_token>이 필요합니다.")
    if ACCESS_PATTERN.fullmatch(parts[1]) is None:
        raise UnauthorizedError("유효한 MCP OAuth 액세스 토큰이 필요합니다.")
    return parts[1]


async def authenticate_mcp_user(
    db: AsyncSession,
    authorization: str | None,
    *,
    policy: MCPAccessPolicy | None = None,
    required_scopes: Collection[MCPScope] = (MCPScope.CONNECT,),
) -> MCPIdentity:
    """토큰 해시 조회 → 유효기간·폐기·회사·사용자·scope 검사 → 사용 시각 기록.

    웹 JWT는 받지 않는다. 인증 결과를 캐시하지 않으며 사용자 정보는 현재 DB를
    기준으로 한다. 마지막 사용 시각의 commit은 호출자가 하위 앱 실행 전에 한다.
    """
    token = _access_token(authorization)
    record = await token_repo.get_token_by_hash(db, hash_oauth_token(token))
    return await _authenticate_record(db, record, policy, required_scopes)


async def authenticate_mcp_transfer(
    db: AsyncSession,
    token_id: int,
    *,
    required_scope: MCPScope,
    policy: MCPAccessPolicy | None = None,
) -> MCPIdentity:
    """전송권에 연결된 OAuth 액세스 토큰을 재검증한다. 파일 전송 방식은 유지한다."""
    record = await token_repo.get_token_by_id(db, token_id)
    return await _authenticate_record(
        db, record, policy, (MCPScope.CONNECT, required_scope)
    )


async def _authenticate_record(
    db: AsyncSession,
    record: MCPAuth | None,
    policy: MCPAccessPolicy | None,
    required_scopes: Collection[MCPScope],
) -> MCPIdentity:
    if (
        record is None
        or record.revoked_at is not None
        or record.rotated_at is not None
        or record.resource != resource_url()
    ):
        raise UnauthorizedError("유효한 MCP OAuth 액세스 토큰이 필요합니다.")
    expires_at = record.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= datetime.now(UTC):
        raise UnauthorizedError("유효한 MCP OAuth 액세스 토큰이 필요합니다.")

    user = await user_repo.get_active_user_by_id(db, record.user_id)
    if user is None or user.is_deleted != YN.N:
        raise UnauthorizedError("유효한 MCP OAuth 액세스 토큰이 필요합니다.")
    if user.company_id != record.company_id:
        raise UnauthorizedError("유효한 MCP OAuth 액세스 토큰이 필요합니다.")
    if user.status != UserStatus.ACTIVE or not user.password_hash:
        raise ForbiddenError("활성화된 계정만 MCP에 접근할 수 있습니다.")

    (policy or MCPAccessPolicy()).check(user)
    try:
        scopes = frozenset(MCPScope(scope) for scope in record.scopes)
    except (TypeError, ValueError):
        raise ForbiddenError("MCP 토큰의 권한이 올바르지 않습니다.") from None
    if not set(required_scopes).issubset(scopes):
        raise ForbiddenError("이 작업에 필요한 MCP 토큰 권한이 없습니다.")

    if not await token_repo.mark_used(db, record.token_id, datetime.now(UTC)):
        raise UnauthorizedError("유효한 MCP OAuth 액세스 토큰이 필요합니다.")
    return MCPIdentity(user=user, token_id=record.token_id, scopes=scopes)
