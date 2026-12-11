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


class MCPPersonalToken(Base):
    __tablename__ = "mcp_personal_token"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_mcp_personal_token_hash"),
        CheckConstraint(
            "length(token_hash) = 64", name="ck_mcp_personal_token_hash_length"
        ),
        CheckConstraint("length(name) > 0", name="ck_mcp_personal_token_name"),
        CheckConstraint("expires_at > created_at", name="ck_mcp_personal_token_expiry"),
        Index("ix_mcp_personal_token_owner", "user_id", "company_id"),
    )

    token_id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.user_id", ondelete="CASCADE"))
    # 발급 당시 회사를 고정한다. 사용자가 다른 회사로 이동해도 토큰 권한은 옮겨가지 않는다.
    company_id: Mapped[int] = mapped_column(
        ForeignKey("company.company_id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(100))
    token_hash: Mapped[str] = mapped_column(String(64))
    token_prefix: Mapped[str] = mapped_column(String(18))
    scopes: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
