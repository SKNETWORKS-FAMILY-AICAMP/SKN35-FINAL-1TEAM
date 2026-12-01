from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.core.enums import YN, DocumentGrade
from app.core.exceptions import AppError, NotFoundError, app_error_handler
from app.db import models  # noqa: F401
from app.db.base import Base
from app.db.session import get_db
from app.documents import repository, service
from app.documents.models import Document, DocumentVersion
from app.documents.router import router
from app.organizations.models import Company, User
from app.projects.models import Project, ProjectMember, ProjectTeam


class ReadSession:
    def __init__(self, session):
        self.session = session

    async def get(self, model, identity):
        return self.session.get(model, identity)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def execute(self, statement):
        return self.session.execute(statement)


@pytest.fixture
def database():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Company(company_id=1, email_domain="example.com"))
        session.add(User(
            user_id=1, company_id=1, name="member",
            email="member@example.com", password_hash="test",
        ))
        session.flush()
        for project_id in (1, 2, 3):
            session.add(Project(
                project_id=project_id, company_id=1,
                name=f"project {project_id}", project_owner=1,
            ))
            session.flush()
            session.add(ProjectTeam(
                project_team_id=project_id, project_id=project_id,
                name=f"team {project_id}", team_leader=1,
            ))
            session.flush()
            session.add(ProjectMember(
                project_member_id=project_id, project_id=project_id,
                project_team_id=project_id, user_id=1,
            ))
        session.add(ProjectTeam(
            project_team_id=4, project_id=1, name="other team", team_leader=1,
        ))
        session.flush()
        # Accessible projects, another team's private document, deleted
        # documents, and documents without a HEAD must not leak into the list.
        for document_id, project_id, team_id, grade, deleted, has_head in (
            (1, 1, 1, DocumentGrade.PROJECT_PRIVATE, YN.N, True),
            (2, 2, 2, DocumentGrade.PROJECT_PRIVATE, YN.N, True),
            (3, 1, 4, DocumentGrade.TEAM_PRIVATE, YN.N, True),
            (4, 1, 1, DocumentGrade.TEAM_PRIVATE, YN.N, True),
            (5, 1, 1, DocumentGrade.PROJECT_PRIVATE, YN.Y, True),
            (6, 1, 1, DocumentGrade.PROJECT_PRIVATE, YN.N, False),
        ):
            document = Document(
                document_id=document_id, project_id=project_id, is_deleted=deleted,
            )
            session.add(document)
            session.flush()
            session.add(DocumentVersion(
                version_id=document_id, document_id=document_id,
                project_team_id=team_id, name=f"document {document_id}.txt",
                upload_user=project_id, version_number=1 if has_head else None,
                document_grade=grade,
            ))
            session.flush()
            if has_head:
                document.head_version_id = document_id
        session.flush()
        yield ReadSession(session), session.get(User, 1)
    engine.dispose()


@pytest.mark.asyncio
async def test_project_filter_and_document_visibility(database):
    db, user = database
    rows = await repository.list_head_documents(db, user, 1)
    assert {row[0].document_id for row in rows} == {1, 4}
    result = await service.list_documents(db, user, 2)
    assert [item.documentId for item in result] == [2]
    assert result[0].headVersionId == 2
    assert result[0].name == "document 2.txt"
    assert await service.list_documents(db, user, 3) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "other_company", "nonmember"])
async def test_inaccessible_project_is_not_found(monkeypatch, case):
    user = SimpleNamespace(user_id=1, company_id=1)
    project = None if case == "missing" else SimpleNamespace(
        company_id=2 if case == "other_company" else 1,
    )
    monkeypatch.setattr(repository, "get_project", AsyncMock(return_value=project))
    monkeypatch.setattr(repository, "get_member", AsyncMock(return_value=None))
    query = AsyncMock()
    monkeypatch.setattr(repository, "list_head_documents", query)
    with pytest.raises(NotFoundError):
        await service.list_documents(object(), user, 1)
    query.assert_not_awaited()


def test_api_requires_authentication_and_positive_project_id(monkeypatch):
    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(router, prefix="/api/v1")

    async def override_db():
        yield object()

    app.dependency_overrides[get_db] = override_db
    query = AsyncMock(return_value=[])
    monkeypatch.setattr(service, "list_documents", query)
    with TestClient(app) as client:
        assert client.get("/api/v1/documents?project_id=1").status_code == 401
        user = SimpleNamespace(user_id=1, company_id=1)
        app.dependency_overrides[get_current_user] = lambda: user
        for params in ({}, {"project_id": 0}, {"project_id": -1}, {"project_id": "abc"}):
            assert client.get("/api/v1/documents", params=params).status_code == 422
        response = client.get("/api/v1/documents?project_id=1")
    assert response.status_code == 200
    assert response.json() == []
    assert query.await_args.args[1:] == (user, 1)
