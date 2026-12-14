from urllib.parse import urlsplit

from app.core.config import settings


def base_url() -> str:
    value = settings.MCP_PUBLIC_BASE_URL.rstrip("/")
    parsed = urlsplit(value)
    if (
        not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path
        or (
            parsed.scheme != "https"
            and not (
                parsed.scheme == "http"
                and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
            )
        )
    ):
        raise ValueError(
            "MCP_PUBLIC_BASE_URL은 HTTPS origin이어야 합니다. 로컬 개발만 HTTP를 허용합니다."
        )
    return value


def issuer_url() -> str:
    return base_url() + "/mcp/oauth"


def resource_url() -> str:
    return base_url() + "/mcp/protocol/"


def metadata_url() -> str:
    return base_url() + "/.well-known/oauth-protected-resource/mcp/protocol"
