"""인메모리 SQLite로 실제 모델·SQL·REST·MCP를 검증한다. 외부 DB는 쓰지 않는다."""

import asyncio
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fakeredis.aioredis import FakeRedis
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import main
from app.audit import service as audit_service
from app.core import security
from app.core.enums import YN
from app.db.base import Base
from app.db.session import get_db
from app.mcp.server import mcp_app
from app.mcp_auth.models import MCPAuth, MCPOAuthClient
from app.mcp_auth.schemas import MCPScope
from app.mcp_auth.settings import resource_url
from app.mcp_auth.tokens import ACCESS_PREFIX, hash_oauth_token
from app.organizations.models import Company, Department, User, UserLevel, UserStatus


class AsyncSessionAdapter:
    """테스트에서 동기 SQLite 세션을 기존 async repository 인터페이스로 사용한다."""

    def __init__(self, session):
        self.session = session

    def add(self, value):
        self.session.add(value)

    def get_bind(self):
        return self.session.get_bind()

    async def get(self, model, identity):
        return self.session.get(model, identity)

    async def flush(self):
        self.session.flush()

    async def refresh(self, value):
        self.session.refresh(value)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def execute(self, statement):
        return self.session.execute(statement)

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.session.rollback()


@pytest.fixture
def database():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def foreign_keys(dbapi_connection, _):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(
        engine,
        tables=[
            Company.__table__,
            Department.__table__,
            User.__table__,
            MCPOAuthClient.__table__,
            MCPAuth.__table__,
        ],
    )
    with Session(engine, expire_on_commit=False) as session:
        session.add_all(
            [
                Company(company_id=3, email_domain="example.test"),
                Company(company_id=4, email_domain="other.test"),
            ]
        )
        session.flush()
        users = []
        for user_id, company_id in ((7, 3), (8, 3), (9, 4)):
            user = User(
                user_id=user_id,
                company_id=company_id,
                name=f"user-{user_id}",
                email=f"user-{user_id}@example.test",
                password_hash="test-password-hash",
                status=UserStatus.ACTIVE,
                user_type=UserLevel.LIMITED,
                is_deleted=YN.N,
            )
            users.append(user)
            session.add(user)
        session.commit()

        session.add(
            MCPOAuthClient(
                client_id="fixture-client",
                name="test OAuth client",
                redirect_uris=["https://chatgpt.com/connector/oauth/test"],
                auth_method="none",
                grant_types=["authorization_code", "refresh_token"],
                secret_hash=None,
                scopes=[scope.value for scope in MCPScope],
            )
        )
        session.commit()

        def issue_token(user_id=7, company_id=3, **overrides):
            raw = ACCESS_PREFIX + secrets.token_urlsafe(32)
            now = datetime.now(UTC)
            values = {
                "user_id": user_id,
                "company_id": company_id,
                "name": "test OAuth connection",
                "grant_id": uuid4().hex,
                "client_id": "fixture-client",
                "resource": resource_url(),
                "token_hash": hash_oauth_token(raw),
                "refresh_token_hash": hash_oauth_token(secrets.token_urlsafe(32)),
                "scopes": [MCPScope.CONNECT.value],
                "created_at": now - timedelta(days=1),
                "expires_at": now + timedelta(days=30),
                "refresh_expires_at": now + timedelta(days=30),
                **overrides,
            }
            record = MCPAuth(**values)
            session.add(record)
            session.commit()
            return raw, record.token_id

        @asynccontextmanager
        async def sessions():
            with Session(engine, expire_on_commit=False) as request_session:
                yield AsyncSessionAdapter(request_session)

        yield SimpleNamespace(
            engine=engine,
            session=session,
            db=AsyncSessionAdapter(session),
            user=users[0],
            other=users[1],
            foreign=users[2],
            issue_token=issue_token,
            sessions=sessions,
        )
    engine.dispose()


@pytest.fixture(scope="session")
def main_client():
    # SDK session manager는 인스턴스당 한 번 실행한다.
    # MCP 테스트는 검색 모델 다운로드나 실제 Redis 알림 구독을 시작하지 않는다.
    # lifespan과 SDK는 실제로 실행하고 외부 부수 작업만 격리한다.
    async def idle_relay(_redis):
        await asyncio.Event().wait()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(main, "warm_up_assistant_search", lambda: None)
        patch.setattr(main, "run_relay", idle_relay)
        close_redis = AsyncMock()
        patch.setattr(main.redis_client, "aclose", close_redis)
        with TestClient(main.app, base_url="http://127.0.0.1:8000") as client:
            yield client
        close_redis.assert_awaited_once()


@pytest.fixture
def connection(main_client, database, monkeypatch):
    audit_redis = FakeRedis(decode_responses=True)
    monkeypatch.setattr(audit_service, "redis_client", audit_redis)
    monkeypatch.setattr(
        security.settings, "MCP_PUBLIC_BASE_URL", "http://127.0.0.1:8000"
    )
    monkeypatch.setattr(
        security.settings, "JWT_SECRET_KEY", "mcp-web-login-test-key-" * 4
    )
    monkeypatch.setattr(security.settings, "JWT_ALGORITHM", "HS256")
    monkeypatch.setattr(mcp_app, "session_factory", database.sessions)

    async def override_db():
        async with database.sessions() as db:
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    main.app.dependency_overrides[get_db] = override_db
    raw, token_id = database.issue_token()
    try:
        yield SimpleNamespace(
            client=main_client,
            database=database,
            token=raw,
            token_id=token_id,
            web_token=security.create_access_token(database.user.user_id),
        )
    finally:
        main.app.dependency_overrides.pop(get_db, None)
        main_client.portal.call(audit_redis.aclose)
