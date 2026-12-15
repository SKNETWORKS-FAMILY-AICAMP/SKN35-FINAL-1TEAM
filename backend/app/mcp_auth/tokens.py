import hashlib
import re
import secrets

from app.core.enums import YN
from app.core.exceptions import ForbiddenError
from app.organizations.models import User, UserStatus

ACCESS_PREFIX = "heady_mcp_at_"
REFRESH_PREFIX = "heady_mcp_rt_"
ACCESS_PATTERN = re.compile(r"heady_mcp_at_[A-Za-z0-9_-]{43}\Z")
REFRESH_PATTERN = re.compile(r"heady_mcp_rt_[A-Za-z0-9_-]{43}\Z")


def hash_oauth_token(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def new_token(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(32)


def ensure_active_user(user: User) -> None:
    if (
        user.is_deleted != YN.N
        or user.status != UserStatus.ACTIVE
        or not user.password_hash
    ):
        raise ForbiddenError("활성화된 계정만 MCP 연결을 사용할 수 있습니다.")
