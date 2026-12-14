from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class MCPOAuthClient(Base):
    __tablename__ = "mcp_oauth_client"

    client_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    redirect_uris: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )
    auth_method: Mapped[str] = mapped_column(String(30))
    grant_types: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )
    secret_hash: Mapped[str | None] = mapped_column(String(64))
    scopes: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MCPAuth(Base):
    """OAuth 토큰 쌍. 갱신 시 이전 행을 회전 처리하고 같은 grant_id로 새 행을 만든다."""

    __tablename__ = "mcp_auth"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_mcp_auth_token_hash"),
        UniqueConstraint("refresh_token_hash", name="uq_mcp_auth_refresh_hash"),
        CheckConstraint("length(token_hash) = 64", name="ck_mcp_auth_hash_length"),
        CheckConstraint("length(name) > 0", name="ck_mcp_auth_name"),
        CheckConstraint("expires_at > created_at", name="ck_mcp_auth_expiry"),
        Index("ix_mcp_auth_owner", "user_id", "company_id"),
        Index("ix_mcp_auth_grant", "grant_id"),
    )

    token_id: Mapped[int] = mapped_column(primary_key=True)
    grant_id: Mapped[str] = mapped_column(String(32))
    user_id: Mapped[int] = mapped_column(ForeignKey("user.user_id", ondelete="CASCADE"))
    company_id: Mapped[int] = mapped_column(
        ForeignKey("company.company_id", ondelete="CASCADE")
    )
    client_id: Mapped[str] = mapped_column(ForeignKey("mcp_oauth_client.client_id"))
    name: Mapped[str] = mapped_column(String(100))
    resource: Mapped[str] = mapped_column(String(500))
    token_hash: Mapped[str] = mapped_column(String(64))
    refresh_token_hash: Mapped[str | None] = mapped_column(String(64))
    scopes: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    refresh_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
