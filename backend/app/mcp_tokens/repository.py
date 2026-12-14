from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp_tokens.models import MCPPersonalToken


async def create_token(db: AsyncSession, **values) -> MCPPersonalToken:
    record = MCPPersonalToken(**values)
    db.add(record)
    await db.flush()
    await db.refresh(record)
    return record


async def list_owned_tokens(
    db: AsyncSession, user_id: int, company_id: int, *, limit: int, offset: int
) -> list[MCPPersonalToken]:
    records = await db.scalars(
        select(MCPPersonalToken)
        .where(
            MCPPersonalToken.user_id == user_id,
            MCPPersonalToken.company_id == company_id,
        )
        .order_by(MCPPersonalToken.created_at.desc(), MCPPersonalToken.token_id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(records)


async def get_token_by_hash(
    db: AsyncSession, token_hash: str
) -> MCPPersonalToken | None:
    # 매번 SQL을 실행한다. 인증 결과나 이전 요청의 ORM 상태를 캐시하지 않는다.
    return await db.scalar(
        select(MCPPersonalToken)
        .where(MCPPersonalToken.token_hash == token_hash)
        .execution_options(populate_existing=True)
    )


async def get_token_by_id(db: AsyncSession, token_id: int) -> MCPPersonalToken | None:
    return await db.scalar(
        select(MCPPersonalToken)
        .where(MCPPersonalToken.token_id == token_id)
        .execution_options(populate_existing=True)
    )


async def revoke_owned_token(
    db: AsyncSession, token_id: int, user_id: int, company_id: int, now: datetime
) -> bool:
    result = await db.scalar(
        update(MCPPersonalToken)
        .where(
            MCPPersonalToken.token_id == token_id,
            MCPPersonalToken.user_id == user_id,
            MCPPersonalToken.company_id == company_id,
        )
        .values(revoked_at=func.coalesce(MCPPersonalToken.revoked_at, now))
        .returning(MCPPersonalToken.token_id)
        .execution_options(synchronize_session=False)
    )
    return result is not None


async def mark_used(db: AsyncSession, token_id: int, now: datetime) -> bool:
    # 인증 도중 폐기·만료된 경우에도 갱신 시점에 다시 확인해서 거절한다.
    result = await db.scalar(
        update(MCPPersonalToken)
        .where(
            MCPPersonalToken.token_id == token_id,
            MCPPersonalToken.revoked_at.is_(None),
            MCPPersonalToken.expires_at > now,
        )
        .values(last_used_at=now)
        .returning(MCPPersonalToken.token_id)
        .execution_options(synchronize_session=False)
    )
    return result is not None
