from datetime import datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp_auth.models import MCPAuth, MCPOAuthClient


async def get_client(db: AsyncSession, client_id: str) -> MCPOAuthClient | None:
    return await db.scalar(
        select(MCPOAuthClient).where(MCPOAuthClient.client_id == client_id)
    )


async def create_token(db: AsyncSession, **values) -> MCPAuth:
    record = MCPAuth(**values)
    db.add(record)
    await db.flush()
    await db.refresh(record)
    return record


async def get_token_by_hash(db: AsyncSession, token_hash: str) -> MCPAuth | None:
    return await db.scalar(
        select(MCPAuth)
        .where(MCPAuth.token_hash == token_hash)
        .execution_options(populate_existing=True)
    )


async def get_token_by_id(db: AsyncSession, token_id: int) -> MCPAuth | None:
    return await db.scalar(
        select(MCPAuth)
        .where(MCPAuth.token_id == token_id)
        .execution_options(populate_existing=True)
    )


async def get_by_refresh(db: AsyncSession, token_hash: str) -> MCPAuth | None:
    return await db.scalar(
        select(MCPAuth)
        .where(MCPAuth.refresh_token_hash == token_hash)
        .execution_options(populate_existing=True)
    )


async def claim_rotation(db: AsyncSession, token_id: int, now: datetime) -> bool:
    result = await db.scalar(
        update(MCPAuth)
        .where(
            MCPAuth.token_id == token_id,
            MCPAuth.rotated_at.is_(None),
            MCPAuth.revoked_at.is_(None),
            MCPAuth.refresh_expires_at > now,
        )
        .values(rotated_at=now)
        .returning(MCPAuth.token_id)
        .execution_options(synchronize_session=False)
    )
    return result is not None


async def revoke_grant(db: AsyncSession, grant_id: str, now: datetime) -> None:
    await db.execute(
        update(MCPAuth)
        .where(MCPAuth.grant_id == grant_id)
        .values(revoked_at=func.coalesce(MCPAuth.revoked_at, now))
        .execution_options(synchronize_session=False)
    )


async def find_for_revocation(
    db: AsyncSession, token_hash: str, client_id: str
) -> MCPAuth | None:
    return await db.scalar(
        select(MCPAuth).where(
            MCPAuth.client_id == client_id,
            or_(
                MCPAuth.token_hash == token_hash,
                MCPAuth.refresh_token_hash == token_hash,
            ),
        )
    )


async def list_owned(
    db: AsyncSession, user_id: int, company_id: int, limit: int, offset: int
) -> list[MCPAuth]:
    return list(
        await db.scalars(
            select(MCPAuth)
            .where(
                MCPAuth.user_id == user_id,
                MCPAuth.company_id == company_id,
                MCPAuth.rotated_at.is_(None),
            )
            .order_by(MCPAuth.created_at.desc(), MCPAuth.token_id.desc())
            .limit(limit)
            .offset(offset)
        )
    )


async def mark_used(db: AsyncSession, token_id: int, now: datetime) -> bool:
    result = await db.scalar(
        update(MCPAuth)
        .where(
            MCPAuth.token_id == token_id,
            MCPAuth.revoked_at.is_(None),
            MCPAuth.rotated_at.is_(None),
            MCPAuth.expires_at > now,
        )
        .values(last_used_at=now)
        .returning(MCPAuth.token_id)
        .execution_options(synchronize_session=False)
    )
    return result is not None
