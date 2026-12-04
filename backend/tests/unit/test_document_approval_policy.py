from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_user
from app.core.enums import YN, DocumentGrade
from app.core.exceptions import AppError, app_error_handler
from app.db import models  # noqa: F401
from app.db.base import Base
from app.db.session import get_db
from app.documents.models import Document, DocumentVersion
from app.documents.router import router
from app.organizations.models import Company, User
from app.projects.models import Project, ProjectMember, ProjectMemberRole, ProjectTeam


class PolicySession:
    def __init__(self, session):
        self.session = session

    async def get(self, model, identity):
        return self.session.get(model, identity)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def execute(self, statement):
        return self.session.execute(statement)

    async def flush(self):
        self.session.flush()


@pytest.fixture
def policy_api():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([
            Company(company_id=1, email_domain="example.com"),
            Company(company_id=2, email_domain="other.com"),
        ])
        session.flush()
        session.add_all([
            User(user_id=i, company_id=2 if i == 7 else 1, name=f"user {i}",
                 email=f"user{i}@example.com", password_hash="test")
            for i in range(1, 8)
        ])
        session.flush()
        session.add_all([
            Project(project_id=1, company_id=1, project_owner=1, name="project"),
            Project(project_id=2, company_id=1, project_owner=5, name="other project"),
        ])
        session.flush()
        session.add_all([
            ProjectTeam(project_team_id=10, project_id=1, name="team", team_leader=2),
            ProjectTeam(project_team_id=11, project_id=1, name="other team", team_leader=4),
            ProjectTeam(project_team_id=20, project_id=2, name="team 2", team_leader=5),
        ])
        session.flush()
        for user_id, project_id, team_id, role in (
            (1, 1, None, ProjectMemberRole.OWNER),
            (2, 1, 10, ProjectMemberRole.LEADER),
            (3, 1, 10, ProjectMemberRole.MEMBER),
            (4, 1, 11, ProjectMemberRole.LEADER),
            (5, 2, None, ProjectMemberRole.OWNER),
        ):
            session.add(ProjectMember(
                project_member_id=user_id, user_id=user_id, project_id=project_id,
                project_team_id=team_id, role=role,
            ))
        session.flush()
        for doc_id, project_id in ((1, 1), (2, 1), (3, 1), (4, 1), (5, 2)):
            session.add(Document(
                document_id=doc_id, project_id=project_id,
                is_deleted=YN.Y if doc_id == 2 else YN.N,
            ))
        session.flush()
        for doc_id, team_id, uploader in ((1, 10, 2), (3, 10, 2), (5, 20, 5)):
            session.add(DocumentVersion(
                version_id=doc_id, document_id=doc_id, project_team_id=team_id,
                name=f"document {doc_id}", upload_user=uploader,
                version_number=None if doc_id == 3 else 1,
                document_grade=DocumentGrade.PROJECT_PRIVATE,
            ))
        session.flush()
        session.get(Document, 1).head_version_id = 1
        session.get(Document, 5).head_version_id = 5
        # The HEAD team, rather than a newer submission's team, controls PL access.
        session.add(DocumentVersion(
            version_id=6, document_id=1, project_team_id=11,
            name="pending version", upload_user=4,
        ))
        session.commit()

    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(router, prefix="/api/v1")
    actor = {"user_id": 1, "company_id": 1}

    async def override_db():
        with Session(engine) as session:
            try:
                yield PolicySession(session)
                session.commit()
            except Exception:
                session.rollback()
                raise

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(**actor)
    with TestClient(app) as client:
        yield client, engine, actor, app
    engine.dispose()


@pytest.mark.parametrize("user_id", [1, 2])
def test_pm_and_owning_team_pl_can_set_policy(policy_api, user_id):
    client, engine, actor, _ = policy_api
    actor["user_id"] = user_id
    for policy, expected in (("SKIP", YN.N), ("SKIP", YN.N), ("REQUIRED", YN.Y)):
        response = client.patch("/api/v1/documents/approval_policy/1", json={"policy": policy})
        assert response.status_code == 204, response.text
        assert response.content == b""
        with Session(engine) as session:
            assert session.get(Document, 1).need_approval == expected
        documents = client.get("/api/v1/documents?project_id=1").json()
        assert next(doc for doc in documents if doc["documentId"] == 1)["approvalPolicy"] == policy


@pytest.mark.parametrize("user_id,company_id,expected", [
    (3, 1, 403), (4, 1, 403), (5, 1, 404), (6, 1, 404), (7, 2, 404),
])
def test_unauthorized_users_cannot_change_policy(policy_api, user_id, company_id, expected):
    client, engine, actor, _ = policy_api
    actor.update(user_id=user_id, company_id=company_id)
    response = client.patch("/api/v1/documents/approval_policy/1", json={"policy": "SKIP"})
    assert response.status_code == expected
    with Session(engine) as session:
        assert session.get(Document, 1).need_approval == YN.Y


@pytest.mark.parametrize("doc_id", [2, 999])
def test_missing_or_deleted_document_is_not_found(policy_api, doc_id):
    client, _, _, _ = policy_api
    response = client.patch(f"/api/v1/documents/approval_policy/{doc_id}", json={"policy": "SKIP"})
    assert response.status_code == 404


@pytest.mark.parametrize("doc_id,user_id,expected", [(3, 2, 204), (4, 2, 403), (4, 1, 204)])
def test_document_without_head(policy_api, doc_id, user_id, expected):
    client, _, actor, _ = policy_api
    actor["user_id"] = user_id
    response = client.patch(f"/api/v1/documents/approval_policy/{doc_id}", json={"policy": "SKIP"})
    assert response.status_code == expected


@pytest.mark.parametrize("body", [{}, {"policy": "Y"}, {"policy": "skip"}, {"policy": None}])
def test_invalid_policy_is_rejected(policy_api, body):
    client, _, _, _ = policy_api
    assert client.patch("/api/v1/documents/approval_policy/1", json=body).status_code == 422


@pytest.mark.parametrize("document_id", ["0", "-1", "abc"])
def test_invalid_document_id_is_rejected(policy_api, document_id):
    client, _, _, _ = policy_api
    response = client.patch(f"/api/v1/documents/approval_policy/{document_id}", json={"policy": "SKIP"})
    assert response.status_code == 422


def test_api_requires_authentication(policy_api):
    client, _, _, app = policy_api
    del app.dependency_overrides[get_current_user]
    assert client.patch("/api/v1/documents/approval_policy/1", json={"policy": "SKIP"}).status_code == 401


def test_new_documents_default_to_required(policy_api):
    _, engine, _, _ = policy_api
    with Session(engine) as session:
        # Core INSERT omits the column to verify the database default as well.
        session.execute(Document.__table__.insert().values(document_id=100, project_id=1))
        session.commit()
        assert session.scalar(select(Document.need_approval).where(Document.document_id == 100)) == YN.Y
        assert Document.__table__.c.need_approval.nullable is False
