import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import YN
from app.core.exceptions import ForbiddenError, NotFoundError
from app.mcp_tokens import repository
from app.mcp_tokens.schemas import MCPTokenCreate, MCPTokenCreated, MCPTokenResponse
from app.organizations.models import User, UserStatus

TOKEN_PREFIX = "heady_mcp_"
TOKEN_PATTERN = re.compile(r"heady_mcp_[A-Za-z0-9_-]{43}\Z")


def hash_personal_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def ensure_active_user(user: User) -> None:
    if (
        user.is_deleted != YN.N
        or user.status != UserStatus.ACTIVE
        or not user.password_hash
    ):
        raise ForbiddenError("활성화된 계정만 MCP 개인 토큰을 관리할 수 있습니다.")


async def create_personal_token(
    db: AsyncSession, current_user: User, body: MCPTokenCreate
) -> MCPTokenCreated:
    ensure_active_user(current_user)
    now = datetime.now(UTC)
    raw_token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    record = await repository.create_token(
        db,
        user_id=current_user.user_id,
        company_id=current_user.company_id,
        name=body.name,
        token_hash=hash_personal_token(raw_token),
        token_prefix=raw_token[:18],
        scopes=[scope.value for scope in body.scopes],
        created_at=now,
        expires_at=now + timedelta(days=body.expires_in_days),
    )
    metadata = MCPTokenResponse.model_validate(record)
    return MCPTokenCreated(**metadata.model_dump(), token=raw_token)


async def list_personal_tokens(
    db: AsyncSession, current_user: User, *, limit: int = 20, offset: int = 0
) -> list[MCPTokenResponse]:
    ensure_active_user(current_user)
    records = await repository.list_owned_tokens(
        db, current_user.user_id, current_user.company_id, limit=limit, offset=offset
    )
    return [MCPTokenResponse.model_validate(record) for record in records]


async def revoke_personal_token(
    db: AsyncSession, current_user: User, token_id: int
) -> None:
    ensure_active_user(current_user)
    found = await repository.revoke_owned_token(
        db, token_id, current_user.user_id, current_user.company_id, datetime.now(UTC)
    )
    if not found:
        raise NotFoundError("MCP 개인 토큰을 찾을 수 없습니다.")
