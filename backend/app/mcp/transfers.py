"""파일 다운로드용 임시 전송권. 업로드는 첨부파일을 MCP 도구로 직접 받는다."""

import hashlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, ServiceUnavailableError
from app.db.redis import redis_client
from app.mcp.auth import MCPAccessPolicy, MCPIdentity, authenticate_mcp_transfer
from app.mcp_auth.schemas import MCPScope

TRANSFER_TTL = 5 * 60
Direction = Literal["download"]


def transfer_key(direction: Direction, ticket: str) -> str:
    digest = hashlib.sha256(ticket.encode("ascii")).hexdigest()
    return f"mcp:transfer:{direction}:{digest}"


async def issue_transfer(
    direction: Direction, identity: MCPIdentity, target_id: int
) -> tuple[str, datetime]:
    ticket = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + timedelta(seconds=TRANSFER_TTL)
    record = {
        "token_id": identity.token_id,
        "user_id": identity.user.user_id,
        "company_id": identity.user.company_id,
        "target_id": target_id,
        "expires_at": expires_at.isoformat(),
    }
    try:
        await redis_client.set(
            transfer_key(direction, ticket), json.dumps(record), ex=TRANSFER_TTL
        )
    except RedisError as exc:
        raise ServiceUnavailableError("파일 전송 정보를 저장할 수 없습니다.") from exc
    return ticket, expires_at


async def authorize_transfer(
    db: AsyncSession,
    direction: Direction,
    ticket: str,
    *,
    policy: MCPAccessPolicy | None = None,
) -> tuple[MCPIdentity, dict]:
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket) is None:
        raise NotFoundError("파일 전송 링크가 없거나 만료되었습니다.")
    try:
        raw = await redis_client.get(transfer_key(direction, ticket))
    except RedisError as exc:
        raise ServiceUnavailableError("파일 전송 정보를 조회할 수 없습니다.") from exc
    if raw is None:
        raise NotFoundError("파일 전송 링크가 없거나 만료되었습니다.")
    record = json.loads(raw)
    identity = await authenticate_mcp_transfer(
        db,
        record["token_id"],
        required_scope=MCPScope.DOCUMENTS_READ,
        policy=policy,
    )
    if (
        identity.user.user_id != record["user_id"]
        or identity.user.company_id != record["company_id"]
    ):
        raise NotFoundError("파일 전송 링크를 사용할 수 없습니다.")
    await db.commit()
    return identity, record
