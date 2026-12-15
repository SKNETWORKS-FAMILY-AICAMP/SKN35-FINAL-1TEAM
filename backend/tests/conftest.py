import pytest
from fakeredis.aioredis import FakeRedis
from sqlalchemy import JSON, text

from app.audit import service as audit_service
from app.projects.models import ProjectMember, ProjectTeam


@pytest.fixture(autouse=True)
def audit_redis(monkeypatch):
    # 감사 로그 열람 중복 방지가 실제 Redis에 붙지 않도록 테스트마다 새 FakeRedis를 쓴다.
    redis = FakeRedis(decode_responses=True)
    monkeypatch.setattr(audit_service, "redis_client", redis)
    return redis


@pytest.fixture
def sqlite_schema(monkeypatch):
    # 운영 PostgreSQL의 ARRAY를 SQLite 테스트에서 JSON 배열로 저장한다.
    monkeypatch.setattr(ProjectTeam.__table__.c.keywords, "type", JSON())
    for index in ProjectMember.__table__.indexes:
        if index.name == "uq_project_member_pm":
            monkeypatch.setitem(index.dialect_options["sqlite"], "where", text("role = 'PM'"))
