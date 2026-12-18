from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class MCPScope(StrEnum):
    CONNECT = "mcp:connect"
    DOCUMENTS_READ = "documents:read"
    DOCUMENTS_UPLOAD = "documents:upload"
    DOCUMENTS_SUBMIT = "documents:submit"
    DOCUMENTS_APPROVE = "documents:approve"
    SEARCH_READ = "search:read"
    OFFLINE_ACCESS = "offline_access"


class ClientRegistration(BaseModel):
    client_name: str = Field(default="MCP client", min_length=1, max_length=100)
    redirect_uris: list[str] = Field(min_length=1, max_length=10)
    token_endpoint_auth_method: Literal[
        "none", "client_secret_post", "client_secret_basic"
    ] = "none"
    grant_types: list[str] = Field(
        default_factory=lambda: ["authorization_code", "refresh_token"]
    )
    response_types: list[str] = Field(default_factory=lambda: ["code"])
    scope: str | None = Field(default=None, max_length=500)


class MCPAuthResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    token_id: int
    grant_id: str
    client_id: str
    name: str
    scopes: list[MCPScope]
    created_at: datetime
    expires_at: datetime
    refresh_expires_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None
