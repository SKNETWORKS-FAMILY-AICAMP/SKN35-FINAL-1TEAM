from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.auth.dependencies import get_current_user
from app.core.enums import YN, ApprovalStatus
from app.core.exceptions import AppError, NotFoundError, app_error_handler
from app.db import models  # noqa: F401
from app.db.base import Base
from app.db.session import get_db
from app.documents import service as document_service
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.documents.schemas import (
    DocumentResubmitRequest,
    NewDocumentUploadRequest,
    UpdateDocumentUploadRequest,
)
from app.notifications import repository, service
from app.notifications.router import router
from app.notifications.schemas import NotificationCreate, NotificationResponse
from app.organizations.models import Company, User
from app.projects.models import Project, ProjectMember, ProjectMemberRole, ProjectTeam
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


class AsyncSessionAdapter:
    """SQLite의 실제 SQL로 repository의 수신자 필터와 갱신을 검증한다."""

    def __init__(self, session):
        self.session = session

    def add(self, item):
        self.session.add(item)

    async def flush(self):
        self.session.flush()

    async def refresh(self, item):
        self.session.refresh(item)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)


@pytest.fixture
def database():
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Company(company_id=1, email_domain="example.com"))
        session.flush()
        session.add_all(
            [
                User(
                    user_id=user_id,
                    company_id=1,
                    name=f"user {user_id}",
                    email=f"{user_id}@example.com",
                    password_hash="test",
                )
                for user_id in (11, 22, 33)
            ]
        )
        session.flush()
        session.add(
            Project(project_id=1, company_id=1, name="project", project_owner=11)
        )
        session.flush()
        session.add(
            ProjectTeam(project_team_id=1, project_id=1, name="team", team_leader=22)
        )
        session.flush()
        session.add_all(
            [
                ProjectMember(
                    project_member_id=member_id,
                    project_id=1,
                    project_team_id=1,
                    user_id=user_id,
                    role=ProjectMemberRole.LEADER,
                    is_approval=YN.Y,
                )
                for member_id, user_id in ((10, 11), (20, 22), (30, 33))
            ]
        )
        session.add(Document(document_id=1, project_id=1))
        session.flush()
        session.add(
            DocumentVersion(
                version_id=1,
                document_id=1,
                project_team_id=1,
                name="document",
                upload_user=10,
            )
        )
        session.flush()
        session.add(
            DocumentApproval(
                approval_id=1, version_id=1, to_user_id=20, from_user_id=10
            )
        )
        session.flush()
        yield AsyncSessionAdapter(session)
    engine.dispose()


@pytest.mark.asyncio
async def test_repository_uses_member_id_for_storage_and_user_id_for_delivery(database):
    notification = await repository.create_notification(
        database,
        NotificationCreate(
            approval_id=1,
            to_user_id=20,
            from_user_id=10,
            title="승인 요청",
        ),
    )
    assert notification.notification_id > 0
    assert notification.is_read == YN.N
    assert notification.created_at is not None
    assert notification.content is None
    assert await repository.get_recipient_user_id(database, 20) == 22
    assert await repository.get_recipient_user_id(database, 22) is None
    user = database.session.get(User, 22)
    user.is_deleted = YN.Y
    assert await repository.get_recipient_user_id(database, 20) is None


@pytest.mark.asyncio
async def test_list_and_read_are_scoped_to_recipient_and_company(database):
    for recipient in (20, 30, 20):
        await repository.create_notification(
            database,
            NotificationCreate(
                approval_id=1,
                to_user_id=recipient,
                from_user_id=10,
                title="승인 요청",
            ),
        )
    options = {
        "user_id": 22,
        "company_id": 1,
        "unread_only": False,
        "limit": 20,
        "offset": 0,
    }
    items = await repository.list_notifications(database, **options)
    assert [item.notification_id for item in items] == [3, 1]
    assert (
        await repository.list_notifications(database, **(options | {"company_id": 2}))
        == []
    )
    page = await repository.list_notifications(
        database, **(options | {"limit": 1, "offset": 1})
    )
    assert [item.notification_id for item in page] == [1]
    assert (
        await repository.mark_as_read(
            database, notification_id=2, user_id=22, company_id=1
        )
        is None
    )
    assert (
        await repository.mark_as_read(
            database, notification_id=3, user_id=22, company_id=2
        )
        is None
    )
    for _ in range(2):
        read = await repository.mark_as_read(
            database, notification_id=3, user_id=22, company_id=1
        )
        assert read.is_read == YN.Y
    unread = await repository.list_notifications(
        database, **(options | {"unread_only": True})
    )
    assert [item.notification_id for item in unread] == [1]


def notification_response():
    return NotificationResponse(
        notification_id=9,
        approval_id=8,
        to_user_id=20,
        from_user_id=10,
        title="문서 승인 요청",
        content="문서 승인 요청 내용",
        is_read=YN.N,
        created_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_event_is_json_serializable_and_delivery_failure_is_nonfatal(monkeypatch):
    sender = AsyncMock(return_value=2)
    monkeypatch.setattr(service.manager, "send_to_user", sender)
    notification = notification_response()
    assert await service.send_notification(22, notification) == 2
    user_id, event = sender.call_args.args
    assert user_id == 22
    assert event["type"] == "notification"
    assert event["data"]["to_user_id"] == 20
    assert isinstance(event["data"]["created_at"], str)
    assert event["data"]["is_read"] == "N"
    sender.side_effect = OSError("closed")
    assert await service.send_notification(22, notification) == 0


@pytest.mark.asyncio
async def test_notification_creation_uses_approval_participants(monkeypatch):
    lookup = AsyncMock(return_value=22)
    create = AsyncMock(return_value=notification_response())
    monkeypatch.setattr(repository, "get_recipient_user_id", lookup)
    monkeypatch.setattr(repository, "create_notification", create)
    approval = SimpleNamespace(approval_id=8, to_user_id=20, from_user_id=10)
    recipient, notification = await service.create_approval_notification(
        object(), approval, "설계서"
    )
    assert recipient == 22
    body = create.call_args.args[1]
    assert (body.approval_id, body.to_user_id, body.from_user_id) == (8, 20, 10)
    assert "설계서" in body.content
    assert notification.notification_id == 9
    lookup.return_value = None
    with pytest.raises(NotFoundError):
        await service.create_approval_notification(object(), approval, "설계서")
    assert create.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["new", "update", "resubmit"])
@pytest.mark.parametrize("failure", [None, "save", "commit", "send"])
async def test_upload_transaction_and_notification_order(
    tmp_path, monkeypatch, mode, failure
):
    events = []
    db = SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

    async def commit():
        events.append("commit")
        if failure == "commit":
            raise RuntimeError("commit failed")

    async def create(*args):
        events.append("save")
        if failure == "save":
            raise RuntimeError("save failed")
        return 22, notification_response()

    async def send(*args):
        events.append("send")
        assert events[:2] == ["save", "commit"]
        assert list((tmp_path / "temp").iterdir())
        if failure == "send":
            raise OSError("closed")
        return 1

    db.commit.side_effect = commit
    monkeypatch.setattr(document_service, "BASE_DIR", tmp_path)
    monkeypatch.setattr(document_service, "STORAGE_DIR", tmp_path / "temp")
    monkeypatch.setattr(service, "create_approval_notification", create)
    monkeypatch.setattr(service.manager, "send_to_user", AsyncMock(side_effect=send))
    repo = document_service.doc_repo
    document = SimpleNamespace(
        document_id=1, project_id=1, is_deleted=YN.N, head_version_id=5
    )
    version = SimpleNamespace(
        version_id=6,
        document_id=1,
        project_team_id=1,
        upload_user=10,
        base_version_id=5,
        name="old",
        document_grade="PROJECT_PRIVATE",
    )
    returns = {
        "get_project": SimpleNamespace(company_id=1),
        "get_member": SimpleNamespace(project_member_id=10, project_team_id=1),
        "get_team": SimpleNamespace(project_id=1),
        "get_approver": SimpleNamespace(
            project_id=1, project_member_id=20, is_approval=YN.Y
        ),
        "get_document_for_update": document,
        "get_version": version,
        "get_approval_for_version": SimpleNamespace(status=ApprovalStatus.REJECTED),
        "has_pending_approval": False,
        "create_document": document,
        "create_document_version": SimpleNamespace(version_id=7, version_number=None),
        "create_document_approval": SimpleNamespace(
            approval_id=8, status=ApprovalStatus.PENDING
        ),
    }
    for name, value in returns.items():
        monkeypatch.setattr(repo, name, AsyncMock(return_value=value))
    file = UploadFile(filename="document.txt", file=BytesIO(b"document content"))
    values = {"file": file, "project_id": 1, "project_team_id": 1, "to_user_id": 20}
    if mode == "new":
        body = NewDocumentUploadRequest(**values)
    elif mode == "update":
        body = UpdateDocumentUploadRequest(**values, document_id=1, base_version_id=5)
    else:
        body = DocumentResubmitRequest(file=file, version_id=6, to_user_id=20)
    user = SimpleNamespace(user_id=11, company_id=1)
    if failure in {"save", "commit"}:
        with pytest.raises(RuntimeError):
            await document_service._upload_document(db, body, user)
        db.rollback.assert_awaited_once()
        assert "send" not in events
        assert list((tmp_path / "temp").iterdir()) == []
    else:
        result = await document_service._upload_document(db, body, user)
        assert result.approval_id == 8
        assert events == ["save", "commit", "send"]
        db.rollback.assert_not_awaited()
        assert len(list((tmp_path / "temp").iterdir())) == 1
    assert file.file.closed


def test_notification_api_authentication_validation_and_read_ownership(monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.add_exception_handler(AppError, app_error_handler)

    async def override_db():
        yield object()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as client:
        assert client.get("/api/v1/notifications").status_code == 401

        async def override_user():
            return SimpleNamespace(user_id=22, company_id=1)

        app.dependency_overrides[get_current_user] = override_user
        listing = AsyncMock(return_value=[notification_response()])
        monkeypatch.setattr(repository, "list_notifications", listing)
        result = client.get("/api/v1/notifications?unread_only=true&limit=10&offset=0")
        assert result.status_code == 200
        assert result.json()[0]["to_user_id"] == 20
        assert listing.call_args.kwargs == {
            "user_id": 22,
            "company_id": 1,
            "unread_only": True,
            "limit": 10,
            "offset": 0,
        }
        assert client.get("/api/v1/notifications?limit=101").status_code == 422
        assert client.get("/api/v1/notifications?offset=-1").status_code == 422
        monkeypatch.setattr(repository, "mark_as_read", AsyncMock(return_value=None))
        assert client.patch("/api/v1/notifications/9/read").status_code == 404
        response = notification_response().model_copy(update={"is_read": YN.Y})
        monkeypatch.setattr(
            repository, "mark_as_read", AsyncMock(return_value=response)
        )
        assert client.patch("/api/v1/notifications/9/read").json()["is_read"] == "Y"
