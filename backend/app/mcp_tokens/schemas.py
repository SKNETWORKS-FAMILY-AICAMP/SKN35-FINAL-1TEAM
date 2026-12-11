from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class MCPScope(StrEnum):
    CONNECT = "mcp:connect"
    DOCUMENTS_READ = "documents:read"
    DOCUMENTS_UPLOAD = "documents:upload"
    DOCUMENTS_SUBMIT = "documents:submit"
    SEARCH_READ = "search:read"


class MCPTokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    scopes: list[MCPScope] = Field(
        default_factory=lambda: [MCPScope.CONNECT], min_length=1, max_length=5
    )
    expires_in_days: int = Field(default=30, ge=1, le=365, strict=True)

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("scopes")
    @classmethod
    def validate_scopes(cls, values: list[MCPScope]) -> list[MCPScope]:
        if MCPScope.CONNECT not in values:
            raise ValueError("mcp:connect 권한을 포함해주세요.")
        return sorted(set(values))


class MCPTokenResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    token_id: int
    name: str
    token_prefix: str
    scopes: list[MCPScope]
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None

    @field_validator("created_at", "expires_at", "revoked_at", "last_used_at")
    @classmethod
    def utc_datetime(cls, value: datetime | None) -> datetime | None:
        # SQLite 테스트는 timezone을 보존하지 않는다. 저장 시각은 항상 UTC다.
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


class MCPTokenCreated(MCPTokenResponse):
    # 응답에는 한 번만 포함한다. 모델 repr에도 원문을 남기지 않는다.
    token: str = Field(repr=False)
