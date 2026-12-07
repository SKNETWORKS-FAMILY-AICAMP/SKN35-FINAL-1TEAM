import pytest
from sqlalchemy import JSON, text

from app.projects.models import ProjectMember, ProjectTeam


@pytest.fixture
def sqlite_schema(monkeypatch):
    # 운영 PostgreSQL의 ARRAY를 SQLite 테스트에서 JSON 배열로 저장한다.
    monkeypatch.setattr(ProjectTeam.__table__.c.keywords, "type", JSON())
    for index in ProjectMember.__table__.indexes:
        if index.name == "uq_project_member_pm":
            monkeypatch.setitem(index.dialect_options["sqlite"], "where", text("role = 'PM'"))
