"""MCP 허용 목록의 .env 로딩과 기존 프로세스 환경변수 우선순위를 검증한다."""

import pytest

from app.core.config import Settings
from app.mcp import server


@pytest.fixture
def load_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("MCP_ALLOWED_ORIGINS", raising=False)
    env_file = tmp_path / ".env"

    def load(content):
        env_file.write_text(content, encoding="utf-8")
        configured = Settings(
            _env_file=env_file,
            POSTGRES_USER="test",
            POSTGRES_PASSWORD="test",
            POSTGRES_DB="test",
            JWT_SECRET_KEY="test",
        )
        monkeypatch.setattr(server, "settings", configured)
        return configured

    return load


@pytest.mark.parametrize(
    "content, expected",
    [
        ("", ["localhost:*"]),
        ("MCP_ALLOWED_HOSTS=\n", []),
        (
            'MCP_ALLOWED_HOSTS=" localhost:* , tunnel.example.com, , "\n',
            ["localhost:*", "tunnel.example.com"],
        ),
    ],
)
def test_hosts_load_from_dotenv_and_preserve_empty_and_default_behavior(
    load_settings, content, expected
):
    load_settings(content)
    assert server._allowed_values("MCP_ALLOWED_HOSTS", ["localhost:*"]) == expected


def test_origins_load_from_dotenv(load_settings):
    load_settings(
        "MCP_ALLOWED_ORIGINS=https://chatgpt.com, http://localhost:5173\n"
    )
    assert server._allowed_values("MCP_ALLOWED_ORIGINS", []) == [
        "https://chatgpt.com",
        "http://localhost:5173",
    ]


def test_process_environment_still_overrides_dotenv(load_settings, monkeypatch):
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "production.example.com")
    monkeypatch.setenv("MCP_ALLOWED_ORIGINS", "https://production.example.com")
    load_settings(
        "MCP_ALLOWED_HOSTS=tunnel.example.com\n"
        "MCP_ALLOWED_ORIGINS=https://chatgpt.com\n"
    )
    assert server._allowed_values("MCP_ALLOWED_HOSTS", []) == [
        "production.example.com"
    ]
    assert server._allowed_values("MCP_ALLOWED_ORIGINS", []) == [
        "https://production.example.com"
    ]
