from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.core.enums import (
    YN,
    ApprovalMode,
    ApprovalStatus,
    DocumentGrade,
    NotificationType,
)
from app.core.exceptions import (
    AppError,
    NotFoundError,
    app_error_handler,
)
from app.db import models  # noqa: F401
from app.db.base import Base
from app.db.session import get_db
from app.documents import (
    approval_state,
    storage_service,
    submission_service,
    workflow_state,
)
from app.documents import service as document_service
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.notifications import repository, service
from app.notifications.router import router
from app.notifications.schemas import (
    ImpactNotificationTargets,
    NotificationCreate,
    NotificationResponse,
)
from app.organizations.models import Company, User
from app.projects.models import Project, ProjectMember, ProjectMemberRole, ProjectTeam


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

    async def get(self, model, ident, **kwargs):
        return self.session.get(model, ident, **kwargs)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def execute(self, statement):
        return self.session.execute(statement)


@pytest.fixture
def database(sqlite_schema):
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
        session.add(Project(project_id=1, company_id=1, name="project"))
        session.flush()
        session.add(ProjectTeam(project_team_id=1, project_id=1, name="team"))
        session.flush()
        session.add_all(
            [
                ProjectMember(
                    project_member_id=member_id,
                    project_id=1,
                    project_team_id=1,
                    user_id=user_id,
                    role=ProjectMemberRole.MEMBER,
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
            type=NotificationType.APPROVAL_REQUEST,
            project_id=1,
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
async def test_list_and_response_are_scoped_to_recipient_and_company(database):
    for recipient in (20, 30, 20):
        await repository.create_notification(
            database,
            NotificationCreate(
                approval_id=1,
                type=NotificationType.DOCUMENT_CHANGE,
                project_id=1,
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
        await repository.respond_to_notification(
            database, notification_id=2, user_id=22, company_id=1, response="NEED_WORK"
        )
        is None
    )
    assert (
        await repository.respond_to_notification(
            database, notification_id=3, user_id=22, company_id=2, response="NEED_WORK"
        )
        is None
    )
    for value in ("NEED_WORK", "NEED_WORK", "NOT_NEED"):
        read = await repository.respond_to_notification(
            database, notification_id=3, user_id=22, company_id=1, response=value
        )
        assert read.is_read == YN.Y
        assert read.response == value
        assert read.version_id == 1
    unread = await repository.list_notifications(
        database, **(options | {"unread_only": True})
    )
    assert [item.notification_id for item in unread] == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind", [NotificationType.APPROVAL_REQUEST, NotificationType.APPROVAL_RESULT]
)
async def test_only_document_change_notifications_accept_responses(database, kind):
    notification = await repository.create_notification(
        database,
        NotificationCreate(
            approval_id=1,
            type=kind,
            project_id=1,
            to_user_id=20,
            from_user_id=10,
            title="알림",
        ),
    )
    assert (
        await repository.respond_to_notification(
            database,
            notification_id=notification.notification_id,
            user_id=22,
            company_id=1,
            response="NEED_WORK",
        )
        is None
    )
    database.session.refresh(notification)
    assert notification.response is None
    assert notification.is_read == YN.N


@pytest.mark.asyncio
async def test_deleted_member_cannot_list_or_respond_to_notifications(database):
    notification = await repository.create_notification(
        database,
        NotificationCreate(
            approval_id=1,
            type=NotificationType.DOCUMENT_CHANGE,
            project_id=1,
            to_user_id=20,
            from_user_id=10,
            title="영향 알림",
        ),
    )
    database.session.get(ProjectMember, 20).is_deleted = YN.Y
    assert (
        await repository.list_notifications(
            database, user_id=22, company_id=1, unread_only=False, limit=20, offset=0
        )
        == []
    )
    assert (
        await repository.respond_to_notification(
            database,
            notification_id=notification.notification_id,
            user_id=22,
            company_id=1,
            response="NEED_WORK",
        )
        is None
    )


def notification_response():
    return NotificationResponse(
        notification_id=9,
        approval_id=8,
        version_id=1,
        type=NotificationType.APPROVAL_REQUEST,
        response=None,
        project_id=1,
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
    assert event["data"]["type"] == "APPROVAL_REQUEST"
    assert event["data"]["response"] is None
    assert event["data"]["version_id"] == 1
    sender.side_effect = OSError("closed")
    assert await service.send_notification(22, notification) == 0


@pytest.mark.asyncio
async def test_notification_creation_uses_approval_participants(monkeypatch):
    lookup = AsyncMock(return_value=22)
    create = AsyncMock(return_value=notification_response())
    monkeypatch.setattr(repository, "get_recipient_user_id", lookup)
    monkeypatch.setattr(repository, "create_notification", create)
    monkeypatch.setattr(repository, "get_version_project_id", AsyncMock(return_value=1))
    approval = SimpleNamespace(
        approval_id=8, version_id=1, to_user_id=20, from_user_id=10
    )
    recipient, notification = await service.create_approval_notification(
        object(), approval, "설계서"
    )
    assert recipient == 22
    body = create.call_args.args[1]
    assert (body.approval_id, body.to_user_id, body.from_user_id) == (8, 20, 10)
    assert body.type == NotificationType.APPROVAL_REQUEST
    assert "설계서" in body.content
    assert notification.notification_id == 9
    lookup.return_value = None
    with pytest.raises(NotFoundError):
        await service.create_approval_notification(object(), approval, "설계서")
    assert create.await_count == 1


def test_notification_api_authentication_validation_and_response_ownership(monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.add_exception_handler(AppError, app_error_handler)

    async def override_db():
        yield object()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as client:
        assert client.get("/api/v1/notifications").status_code == 401
        assert (
            client.post(
                "/api/v1/notifications/response/9", json={"response": "NEED_WORK"}
            ).status_code
            == 401
        )

        async def override_user():
            return SimpleNamespace(user_id=22, company_id=1)

        app.dependency_overrides[get_current_user] = override_user
        listing = AsyncMock(return_value=[notification_response()])
        monkeypatch.setattr(repository, "list_notifications", listing)
        result = client.get("/api/v1/notifications?unread_only=true&limit=10&offset=0")
        assert result.status_code == 200
        assert result.json()[0]["to_user_id"] == 20
        assert result.json()[0]["type"] == "APPROVAL_REQUEST"
        assert result.json()[0]["version_id"] == 1
        assert result.json()[0]["response"] is None
        assert listing.call_args.kwargs == {
            "user_id": 22,
            "company_id": 1,
            "unread_only": True,
            "limit": 10,
            "offset": 0,
        }
        assert client.get("/api/v1/notifications?limit=101").status_code == 422
        assert client.get("/api/v1/notifications?offset=-1").status_code == 422
        monkeypatch.setattr(
            repository, "respond_to_notification", AsyncMock(return_value=None)
        )
        # 읽음 API는 승인 결과 알림 전용이다. 남의 알림·다른 종류는 repository가 None을 돌려준다.
        read = AsyncMock(return_value=None)
        monkeypatch.setattr(repository, "mark_notification_read", read)
        assert client.post("/api/v1/notifications/9/read").status_code == 404
        assert read.call_args.kwargs == {
            "notification_id": 9,
            "user_id": 22,
            "company_id": 1,
        }
        assert client.patch("/api/v1/notifications/9/read").status_code == 405
        endpoint = "/api/v1/notifications/response/9"
        assert client.post(endpoint, json={"response": "NEED_WORK"}).status_code == 404
        for invalid in (None, "INVALID", "need_work", True):
            assert client.post(endpoint, json={"response": invalid}).status_code == 422
        assert client.post(endpoint, json={}).status_code == 422
        assert (
            client.post(
                "/api/v1/notifications/response/0", json={"response": "NEED_WORK"}
            ).status_code
            == 422
        )
        for value in ("NEED_WORK", "NOT_NEED"):
            response = notification_response().model_copy(
                update={
                    "is_read": YN.Y,
                    "type": NotificationType.DOCUMENT_CHANGE,
                    "response": value,
                }
            )
            update = AsyncMock(return_value=response)
            monkeypatch.setattr(repository, "respond_to_notification", update)
            # 응답이 저장되면 제출자에게 확인 현황 갱신 신호를 보낸다.
            submitter = AsyncMock(return_value=[11])
            refresh = AsyncMock()
            monkeypatch.setattr(service, "get_submitter_user_ids", submitter)
            monkeypatch.setattr(service, "send_updates", refresh)
            result = client.post(endpoint, json={"response": value})
            refresh.assert_awaited_once_with([11])
            assert result.status_code == 200
            assert result.json()["is_read"] == "Y"
            assert result.json()["response"] == value
            assert update.call_args.kwargs == {
                "notification_id": 9,
                "user_id": 22,
                "company_id": 1,
                "response": value,
            }


def test_impact_targets_are_loaded_from_version_and_validated():
    from app.core.exceptions import ConflictError

    targets = ImpactNotificationTargets(project_id=1, team_ids=[1], summary="변경 요약")
    version = SimpleNamespace(
        analysis_metadata={"notification_targets": targets.model_dump()}
    )
    assert service.load_impact_targets(version, 1) == targets
    with pytest.raises(ConflictError):
        service.load_impact_targets(version, 2)
    version.analysis_metadata["notification_targets"] = {"team_ids": "invalid"}
    with pytest.raises(ConflictError):
        service.load_impact_targets(version, 1)
    version.analysis_metadata = None
    assert service.load_impact_targets(version, 1).team_ids == []


@pytest.mark.asyncio
async def test_bulk_impact_notifications_filter_project_team_and_deleted_users(
    database,
):
    database.session.get(User, 33).is_deleted = YN.Y
    approval = database.session.get(DocumentApproval, 1)
    approval.status = ApprovalStatus.APPROVED
    approval.decided_at = datetime.now(UTC)
    targets = ImpactNotificationTargets(
        project_id=1, team_ids=[1, 1, 999], summary="요약"
    )
    version = SimpleNamespace(
        name="설계서", project_team_id=None, document_grade=DocumentGrade.PROJECT_PRIVATE
    )
    deliveries = await service.create_impact_notifications(
        database, approval, version, targets
    )
    # 제출자(member 10)는 영향 팀에 속해도 자기 문서의 변경 알림을 받지 않는다.
    assert {user_id for user_id, _ in deliveries} == {22}
    assert {n.to_user_id for _, n in deliveries} == {20}
    assert all(n.from_user_id == 20 and n.project_id == 1 for _, n in deliveries)
    assert all("요약" in n.content for _, n in deliveries)
    assert all(
        n.type == NotificationType.DOCUMENT_CHANGE and n.response is None
        for _, n in deliveries
    )
    assert all(n.version_id == 1 for _, n in deliveries)
    database.session.get(ProjectMember, 10).is_deleted = YN.Y
    assert [
        row.user_id for row in await repository.get_team_recipients(database, 1, [1])
    ] == [22]
    assert await repository.get_team_recipients(database, 2, [1]) == []
    targets.team_ids = []
    assert (
        await service.create_impact_notifications(database, approval, version, targets)
        == []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [ApprovalStatus.APPROVED, ApprovalStatus.REJECTED])
async def test_decision_notification_goes_back_to_submitter(database, status):
    approval = database.session.get(DocumentApproval, 1)
    approval.status = status
    approval.decided_at = datetime.now(UTC)
    approval.reject_reason = "수정 필요" if status == ApprovalStatus.REJECTED else None
    user_id, notification = await service.create_decision_notification(
        database, approval, 1, "설계서"
    )
    assert user_id == 11
    assert notification.to_user_id == 10
    assert notification.from_user_id == 20
    assert notification.type == NotificationType.APPROVAL_RESULT
    if status == ApprovalStatus.REJECTED:
        assert "수정 필요" in notification.content


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [ApprovalStatus.APPROVED, ApprovalStatus.REJECTED])
async def test_decision_notification_is_skipped_when_submitter_left(database, status):
    # 제출 뒤 제출자가 프로젝트에서 빠졌다 → 알림만 건너뛰고 오류로 결정을 되돌리지 않는다 (N1)
    database.session.get(ProjectMember, 10).is_deleted = YN.Y
    approval = database.session.get(DocumentApproval, 1)
    approval.status = status
    approval.decided_at = datetime.now(UTC)
    approval.reject_reason = "수정 필요" if status == ApprovalStatus.REJECTED else None

    assert (
        await service.create_decision_notification(database, approval, 1, "설계서")
        is None
    )


@pytest.mark.asyncio
async def test_approver_can_still_decide_after_submitter_left(database):
    # 같은 팀 PL(member 20)에게 요청한 뒤 제출자(member 10)가 빠졌다
    database.session.get(ProjectMember, 20).role = ProjectMemberRole.PL
    database.session.get(ProjectMember, 10).is_deleted = YN.Y
    database.session.flush()
    approver = SimpleNamespace(user_id=22, company_id=1)

    document, version, approval = await approval_state.load_pending_approval(
        database, 1, approver
    )
    assert (document.document_id, version.version_id, approval.approval_id) == (1, 1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_decision_commits_without_result_notification_when_submitter_left(
    tmp_path, monkeypatch, decision
):
    from fakeredis.aioredis import FakeRedis

    from app.storage.local import LocalStorage

    monkeypatch.setattr(workflow_state, "redis_client", FakeRedis(decode_responses=True))
    monkeypatch.setattr(workflow_state.doc_repo, "lock_upload_submission", AsyncMock())

    storage = LocalStorage(tmp_path)
    source = tmp_path / "company_1/temp/document.txt"
    source.parent.mkdir(parents=True)
    source.write_text("content", encoding="utf-8")
    monkeypatch.setattr(storage_service, "get_storage", lambda: storage)
    document = SimpleNamespace(document_id=1, project_id=1, head_version_id=None)
    version = SimpleNamespace(
        version_id=1, base_version_id=None, name="설계서",
        s3_path="company_1/temp/document.txt", version_number=None, file_hash=None,
        analysis_metadata={"notification_targets": {"project_id": 1, "team_ids": [], "summary": ""}},
    )
    approval = SimpleNamespace(approval_id=8, status=ApprovalStatus.PENDING)
    monkeypatch.setattr(
        approval_state, "load_pending_approval",
        AsyncMock(return_value=(document, version, approval)),
    )
    monkeypatch.setattr(workflow_state.doc_repo, "next_version_number", AsyncMock(return_value=1))
    monkeypatch.setattr(service, "create_decision_notification", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "create_impact_notifications", AsyncMock(return_value=[]))
    monkeypatch.setattr(service, "close_approval_request", AsyncMock(return_value=[]))
    monkeypatch.setattr(workflow_state, "send_task", AsyncMock())
    sent = AsyncMock()
    monkeypatch.setattr(service.manager, "send_to_user", sent)
    db = SimpleNamespace(flush=AsyncMock(), commit=AsyncMock(), rollback=AsyncMock())

    response = await (
        document_service.approve_document(db, 8, SimpleNamespace(company_id=1))
        if decision == "approve"
        else document_service.reject_document(db, 8, "수정 필요", SimpleNamespace(company_id=1))
    )

    assert response.status == (
        ApprovalStatus.APPROVED if decision == "approve" else ApprovalStatus.REJECTED
    )
    db.commit.assert_awaited_once()
    db.rollback.assert_not_awaited()
    sent.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "reject"])
@pytest.mark.parametrize("failure", [None, "save", "commit", "send"])
async def test_decision_transaction_order_and_file_recovery(
    tmp_path, monkeypatch, decision, failure
):
    events = []
    from fakeredis.aioredis import FakeRedis

    from app.storage.local import LocalStorage

    monkeypatch.setattr(workflow_state, "redis_client", FakeRedis(decode_responses=True))
    monkeypatch.setattr(workflow_state.doc_repo, "lock_upload_submission", AsyncMock())

    storage = LocalStorage(tmp_path)
    temp = tmp_path / "company_1/temp"
    temp.mkdir(parents=True)
    source = temp / "document.txt"
    source.write_text("content", encoding="utf-8")
    monkeypatch.setattr(storage_service, "get_storage", lambda: storage)
    document = SimpleNamespace(document_id=1, project_id=1, head_version_id=None)
    version = SimpleNamespace(
        version_id=1,
        base_version_id=None,
        name="설계서",
        s3_path="company_1/temp/document.txt",
        version_number=None,
        file_hash=None,
        analysis_metadata={
            "notification_targets": {
                "project_id": 1,
                "team_ids": [1],
                "summary": "요약",
            }
        },
    )
    approval = SimpleNamespace(approval_id=8, status=ApprovalStatus.PENDING)
    monkeypatch.setattr(
        approval_state,
        "load_pending_approval",
        AsyncMock(return_value=(document, version, approval)),
    )
    monkeypatch.setattr(
        workflow_state.doc_repo, "next_version_number", AsyncMock(return_value=1)
    )

    async def create(*args):
        events.append("save")
        if failure == "save":
            raise RuntimeError("save failed")
        return 11, notification_response()

    async def commit():
        events.append("commit")
        if failure == "commit":
            raise RuntimeError("commit failed")

    async def send(*args):
        events.append("send")
        assert events[:2] == ["save", "commit"]
        if failure == "send":
            raise OSError("disconnected")
        return 1

    monkeypatch.setattr(service, "create_decision_notification", create)
    impact = AsyncMock(return_value=[])
    monkeypatch.setattr(service, "create_impact_notifications", impact)
    monkeypatch.setattr(service, "close_approval_request", AsyncMock(return_value=[]))
    monkeypatch.setattr(service.manager, "send_to_user", AsyncMock(side_effect=send))
    monkeypatch.setattr(workflow_state, "send_task", AsyncMock())
    db = SimpleNamespace(
        flush=AsyncMock(), commit=AsyncMock(side_effect=commit), rollback=AsyncMock()
    )
    operation = (
        document_service.approve_document(db, 8, SimpleNamespace(company_id=1))
        if decision == "approve"
        else document_service.reject_document(
            db, 8, "수정 필요", SimpleNamespace(company_id=1)
        )
    )
    if failure in {"save", "commit"}:
        with pytest.raises(RuntimeError):
            await operation
        db.rollback.assert_awaited_once()
        assert source.is_file()
        assert "send" not in events
    else:
        response = await operation
        assert response.status == (
            ApprovalStatus.APPROVED
            if decision == "approve"
            else ApprovalStatus.REJECTED
        )
        assert events == ["save", "commit", "send"]
        db.rollback.assert_not_awaited()
        assert not source.exists()
        if decision == "approve":
            assert (tmp_path / "company_1/head/document.txt").is_file()
            impact.assert_awaited_once()
        else:
            assert list(temp.iterdir()) == []
            impact.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["new", "retry", "save_failure", "commit_failure"])
async def test_approval_request_notification_is_atomic_and_retry_does_not_duplicate(
    tmp_path, monkeypatch, mode
):
    from app.documents.schemas import ApprovalRequest
    from app.storage.local import LocalStorage

    storage = LocalStorage(tmp_path)
    source = tmp_path / "company_1/temp/document.txt"
    source.parent.mkdir(parents=True)
    source.write_text("content", encoding="utf-8")
    monkeypatch.setattr(storage_service, "get_storage", lambda: storage)
    monkeypatch.setattr(storage_service, "verify_file_hash", AsyncMock())
    body = ApprovalRequest(teams=["team"], excludeReason="", summaryOverride="요약")
    record = {
        "result": {"version_id": 100, "status": "COMPLETED"},
        "minor_policy_version": submission_service.MINOR_POLICY_VERSION,
        "impact": {"impactTeams": [{"name": "team"}], "summaryReady": True, "teamsReady": True},
        "file_path": "company_1/temp/document.txt",
        "file_size": 7,
        "original_filename": "document.txt",
        "project_id": 1,
        "project_team_id": 1,
        "to_user_id": 20,
        "document_id": None,
        "base_version_id": None,
        "name": "설계서",
        "file_hash": "a" * 64,
        "document_grade": "PROJECT_PRIVATE",
        "approval_request": body.model_dump(),
    }
    monkeypatch.setattr(
        workflow_state, "load_owned_analysis", AsyncMock(return_value=record)
    )
    monkeypatch.setattr(
        workflow_state, "save_analysis", AsyncMock(return_value=True)
    )
    document = SimpleNamespace(document_id=1, project_id=1, need_approval=YN.Y)
    version = SimpleNamespace(
        version_id=1, version_number=None, name="설계서", upload_user=10
    )
    approval = SimpleNamespace(
        approval_id=8,
        status=ApprovalStatus.PENDING,
        is_self_approval=YN.N,
        approval_mode=ApprovalMode.NORMAL,
    )
    member = SimpleNamespace(project_member_id=10)
    approver = SimpleNamespace(project_member_id=20)
    monkeypatch.setattr(
        workflow_state,
        "validate_submission",
        AsyncMock(return_value=(None, member, approver)),
    )
    project_repo = workflow_state.project_repo
    monkeypatch.setattr(project_repo, "get_project_member", AsyncMock(return_value=member))
    monkeypatch.setattr(
        project_repo, "get_project_teams", AsyncMock(return_value=[SimpleNamespace(name="team", project_team_id=3)])
    )
    repo = workflow_state.doc_repo
    for name, value in {
        "lock_analysis_submission": None,
        "get_submission_by_path": (document, version, approval)
        if mode == "retry"
        else None,
        "create_document": document,
        "create_document_version": version,
        "create_document_approval": approval,
    }.items():
        monkeypatch.setattr(repo, name, AsyncMock(return_value=value))
    events = []

    async def create(*args):
        events.append("save")
        if mode == "save_failure":
            raise RuntimeError("save failed")
        return 22, notification_response()

    async def commit():
        events.append("commit")
        if mode == "commit_failure":
            raise RuntimeError("commit failed")

    async def send(*args):
        events.append("send")

    monkeypatch.setattr(service, "create_approval_notification", create)
    monkeypatch.setattr(service.manager, "send_to_user", AsyncMock(side_effect=send))
    db = SimpleNamespace(commit=AsyncMock(side_effect=commit), rollback=AsyncMock())
    user = SimpleNamespace(user_id=11, company_id=1)
    if mode.endswith("failure"):
        with pytest.raises(RuntimeError):
            await document_service.request_document_approval(db, 100, body, user)
        db.rollback.assert_awaited_once()
        assert "send" not in events
    else:
        response = await document_service.request_document_approval(db, 100, body, user)
        assert response.approval_id == 8
        assert events == (["commit"] if mode == "retry" else ["save", "commit", "send"])
        if mode == "retry":
            repo.create_document_version.assert_not_awaited()
        else:
            snapshot = repo.create_document_version.call_args.kwargs[
                "analysis_metadata"
            ]
            assert snapshot["notification_targets"]["team_ids"] == [3]


def test_websocket_authentication_and_live_delivery(monkeypatch):
    from app.notifications import websocket

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    monkeypatch.setattr(websocket, "_authenticate", AsyncMock(return_value=22))
    with (
        TestClient(app) as client,
        client.websocket_connect("/api/v1/notifications/ws") as ws,
    ):
        assert ws.receive_json() == {"type": "connected"}
        assert (
            client.portal.call(service.send_notification, 22, notification_response())
            == 1
        )
        assert ws.receive_json()["data"]["notification_id"] == 9
    assert 22 not in service.manager._connections

    monkeypatch.setattr(websocket, "_authenticate", AsyncMock(return_value=None))
    from starlette.websockets import WebSocketDisconnect

    with (
        TestClient(app) as client,
        client.websocket_connect("/api/v1/notifications/ws") as ws,
    ):
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1008


async def _notify(database, recipient, kind, approval_id=1):
    return await repository.create_notification(
        database,
        NotificationCreate(
            approval_id=approval_id,
            type=kind,
            project_id=1,
            to_user_id=recipient,
            from_user_id=10,
            title="알림",
        ),
    )


@pytest.mark.asyncio
async def test_processed_approval_closes_only_its_request_notifications(database):
    request = await _notify(database, 20, NotificationType.APPROVAL_REQUEST)
    change = await _notify(database, 30, NotificationType.DOCUMENT_CHANGE)
    assert await service.close_approval_request(database, 1) == [22]
    database.session.expire_all()
    assert database.session.get(type(request), request.notification_id).is_read == YN.Y
    # 변경 알림은 응답 버튼으로만 읽음이 된다.
    assert database.session.get(type(change), change.notification_id).is_read == YN.N
    # 이미 닫힌 요청은 다시 갱신 대상이 아니다.
    assert await service.close_approval_request(database, 1) == []


@pytest.mark.asyncio
async def test_hidden_document_notifications_are_not_listed_read_or_answered(database):
    result = await _notify(database, 10, NotificationType.APPROVAL_RESULT)
    change = await _notify(database, 10, NotificationType.DOCUMENT_CHANGE)
    options = {"user_id": 11, "company_id": 1, "unread_only": False, "limit": 20, "offset": 0}
    assert len(await repository.list_notifications(database, **options)) == 2
    database.session.get(Document, 1).is_deleted = YN.Y
    database.session.flush()
    # 숨긴 문서의 알림은 목록에 안 나오고, 읽음·응답 처리도 되지 않는다 (행은 지우지 않는다)
    assert await repository.list_notifications(database, **options) == []
    member = SimpleNamespace(user_id=11, company_id=1)
    with pytest.raises(NotFoundError):
        await service.mark_notification_read(database, result.notification_id, member)
    assert (
        await repository.respond_to_notification(
            database,
            notification_id=change.notification_id,
            user_id=11,
            company_id=1,
            response="NOT_NEED",
        )
        is None
    )
    database.session.get(Document, 1).is_deleted = YN.N
    database.session.flush()
    assert len(await repository.list_notifications(database, **options)) == 2


@pytest.mark.asyncio
async def test_mark_read_only_for_own_approval_result(database):
    result = await _notify(database, 10, NotificationType.APPROVAL_RESULT)
    change = await _notify(database, 10, NotificationType.DOCUMENT_CHANGE)
    submitter = SimpleNamespace(user_id=11, company_id=1)
    other = SimpleNamespace(user_id=22, company_id=1)
    with pytest.raises(NotFoundError):
        await service.mark_notification_read(database, result.notification_id, other)
    with pytest.raises(NotFoundError):
        await service.mark_notification_read(database, change.notification_id, submitter)
    read = await service.mark_notification_read(
        database, result.notification_id, submitter
    )
    assert read.is_read == YN.Y


@pytest.mark.asyncio
async def test_sent_changes_count_team_responses_and_empty_teams(database):
    database.session.add(ProjectTeam(project_team_id=2, project_id=1, name="빈 팀"))
    approval = database.session.get(DocumentApproval, 1)
    approval.status = ApprovalStatus.APPROVED
    approval.decided_at = datetime.now(UTC)
    database.session.get(DocumentVersion, 1).analysis_metadata = {
        "notification_targets": {"project_id": 1, "team_ids": [1, 2], "summary": "요약"}
    }
    database.session.flush()
    first = await _notify(database, 20, NotificationType.DOCUMENT_CHANGE)
    await _notify(database, 30, NotificationType.DOCUMENT_CHANGE)
    await repository.respond_to_notification(
        database,
        notification_id=first.notification_id,
        user_id=22,
        company_id=1,
        response="NEED_WORK",
    )
    submitter = SimpleNamespace(user_id=11, company_id=1)
    [change] = await service.list_sent_changes(database, submitter, limit=20, offset=0)
    assert change.project_id == 1
    assert (change.approval_id, change.document_name, change.summary) == (1, "document", "요약")
    team, empty = change.teams
    assert (team.team_name, team.recipient_count, team.responded_count) == ("team", 2, 1)
    assert (team.need_work_count, team.responders) == (1, ["user 22"])
    assert (empty.team_name, empty.recipient_count, empty.responded_count) == ("빈 팀", 0, 0)
    # 다른 사람이 제출한 변경은 보이지 않는다.
    assert await service.list_sent_changes(
        database, SimpleNamespace(user_id=22, company_id=1), limit=20, offset=0
    ) == []
    assert await service.get_submitter_user_ids(database, 1) == [11]


@pytest.mark.asyncio
async def test_version_impact_matches_sent_counts_and_returns_my_notification(database):
    approval = database.session.get(DocumentApproval, 1)
    version = database.session.get(DocumentVersion, 1)
    version.analysis_metadata = {
        "notification_targets": {"project_id": 1, "team_ids": [1], "summary": "요약"}
    }
    database.session.flush()
    responder = SimpleNamespace(user_id=22, company_id=1)
    submitter = SimpleNamespace(user_id=11, company_id=1)
    # 변경 알림은 승인 시점에 나가므로 승인 전에는 빈 값이다.
    assert await service.get_version_impact(database, approval, version, 1, responder) == ([], None)

    approval.status = ApprovalStatus.APPROVED
    approval.decided_at = datetime.now(UTC)
    database.session.flush()
    first = await _notify(database, 20, NotificationType.DOCUMENT_CHANGE)
    await _notify(database, 30, NotificationType.DOCUMENT_CHANGE)
    await repository.respond_to_notification(
        database,
        notification_id=first.notification_id,
        user_id=22,
        company_id=1,
        response="NOT_NEED",
    )
    teams, mine = await service.get_version_impact(database, approval, version, 1, responder)
    [team] = teams
    assert (team.team_name, team.recipient_count, team.responded_count) == ("team", 2, 1)
    assert (team.need_work_count, team.responders) == (0, ["user 22"])
    assert (mine.notification_id, mine.response) == (first.notification_id, "NOT_NEED")
    # 버전 화면과 보낸 변경 목록은 같은 숫자를 보여 줘야 한다.
    [sent] = await service.list_sent_changes(database, submitter, limit=20, offset=0)
    assert sent.teams == teams
    # 알림을 받지 않은 사람(제출자)은 응답할 알림이 없다.
    assert (await service.get_version_impact(database, approval, version, 1, submitter))[1] is None


@pytest.mark.asyncio
async def test_sent_changes_page_skips_approvals_without_impact_teams(database):
    # 영향 팀 없는 승인이 더 최근이어도 limit 한 칸을 차지하지 않는다.
    now = datetime.now(UTC)
    database.session.get(DocumentVersion, 1).analysis_metadata = {
        "notification_targets": {"project_id": 1, "team_ids": [1], "summary": ""}
    }
    approval = database.session.get(DocumentApproval, 1)
    approval.status = ApprovalStatus.APPROVED
    approval.decided_at = now
    for version_id, metadata in ((2, {"notification_targets": {"project_id": 1, "team_ids": [], "summary": ""}}), (3, None)):
        database.session.add(
            DocumentVersion(
                version_id=version_id,
                document_id=1,
                project_team_id=1,
                name="no impact",
                upload_user=10,
                analysis_metadata=metadata,
            )
        )
        database.session.flush()
        database.session.add(
            DocumentApproval(
                approval_id=version_id,
                version_id=version_id,
                to_user_id=20,
                from_user_id=10,
                status=ApprovalStatus.APPROVED,
                decided_at=now.replace(year=now.year + 1),
            )
        )
    database.session.flush()
    submitter = SimpleNamespace(user_id=11, company_id=1)
    page = await service.list_sent_changes(database, submitter, limit=1, offset=0)
    assert [change.approval_id for change in page] == [1]


def _change_notification(database, notification_id, to_member, *, hours_ago, **extra):
    from app.notifications.models import Notification

    database.session.add(
        Notification(
            notification_id=notification_id,
            approval_id=1,
            project_id=1,
            to_user_id=to_member,
            from_user_id=10,
            title=f"변경 {notification_id}",
            type=extra.pop("type", NotificationType.DOCUMENT_CHANGE),
            created_at=REMINDER_NOW - timedelta(hours=hours_ago),
            **extra,
        )
    )
    database.session.flush()


REMINDER_NOW = datetime(2026, 12, 12, 12, 0)


@pytest.fixture
def reminder_db(database):
    from app.notifications.models import Notification

    async def commit():
        database.session.flush()

    database.commit = commit
    database.session.get(Document, 1).head_version_id = 1  # 알림이 걸린 버전이 현재 HEAD
    published = []

    async def publish(user_id, event):
        published.append((user_id, event))

    _change_notification(database, 101, 20, hours_ago=49)  # 대상
    _change_notification(database, 102, 20, hours_ago=50)  # 대상 (같은 사람 → 이벤트 1건, count 2)
    _change_notification(database, 103, 30, hours_ago=47)  # 아직 48시간 전
    _change_notification(database, 104, 30, hours_ago=72, response="NOT_NEED")  # 이미 응답
    _change_notification(database, 105, 30, hours_ago=72, type=NotificationType.APPROVAL_RESULT)
    _change_notification(database, 106, 30, hours_ago=72, reminded_at=REMINDER_NOW - timedelta(hours=1))
    return database, publish, published, Notification


@pytest.mark.asyncio
async def test_due_change_notifications_are_reminded_once_per_user(reminder_db):
    database, publish, published, Notification = reminder_db
    result = await service.send_due_reminders(database, publish, REMINDER_NOW)

    assert result == {"reminded": 2, "users": 1}
    assert published == [(22, {"type": "notification_reminder", "count": 2})]
    reminded = {
        n.notification_id
        for n in database.session.query(Notification).filter(Notification.reminded_at == REMINDER_NOW)
    }
    assert reminded == {101, 102}

    # 다음 실행에서는 다시 보내지 않는다.
    later = REMINDER_NOW + timedelta(minutes=30)
    assert await service.send_due_reminders(database, publish, later) == {"reminded": 0, "users": 0}
    assert len(published) == 1


@pytest.mark.asyncio
async def test_change_notifications_repeat_after_48_hours_until_answered(reminder_db):
    database, publish, published, Notification = reminder_db
    await service.send_due_reminders(database, publish, REMINDER_NOW)
    # 101은 응답했고, 103도 반복 주기 테스트에서는 제외한다.
    database.session.get(Notification, 101).response = "NEED_WORK"
    database.session.get(Notification, 103).response = "NOT_NEED"
    database.session.flush()
    # 이전 배포에서 이미 리마인드했던 106도 마지막 시각부터 48시간 뒤 다시 알린다.
    previous_due = REMINDER_NOW + timedelta(hours=47)
    assert await service.send_due_reminders(database, publish, previous_due) == {"reminded": 1, "users": 1}
    assert database.session.get(Notification, 106).reminded_at == previous_due
    before_due = REMINDER_NOW + timedelta(hours=48, seconds=-1)
    assert await service.send_due_reminders(database, publish, before_due) == {"reminded": 0, "users": 0}
    due = REMINDER_NOW + timedelta(hours=48)
    assert await service.send_due_reminders(database, publish, due) == {"reminded": 1, "users": 1}
    assert published[-1] == (22, {"type": "notification_reminder", "count": 1})
    assert database.session.get(Notification, 101).reminded_at == REMINDER_NOW
    assert database.session.get(Notification, 102).reminded_at == due
    assert await service.send_due_reminders(database, publish, due) == {"reminded": 0, "users": 0}
    assert await service.send_due_reminders(database, publish, due + timedelta(hours=48)) == {"reminded": 2, "users": 2}


@pytest.mark.asyncio
async def test_reminders_skip_inactive_recipients_and_keep_mark_when_publish_fails(reminder_db):
    database, _, _, Notification = reminder_db
    database.session.get(User, 33).is_deleted = YN.Y
    _change_notification(database, 107, 30, hours_ago=60)  # 삭제된 사용자

    async def failing_publish(user_id, event):
        raise ConnectionError("redis down")

    assert await service.send_due_reminders(database, failing_publish, REMINDER_NOW) == {
        "reminded": 2,
        "users": 1,
    }
    # 실시간 전송을 놓쳐도 표시는 남아 목록 맨 위에 보인다. 삭제된 사용자 알림은 건드리지 않는다.
    assert database.session.get(Notification, 101).reminded_at == REMINDER_NOW
    assert database.session.get(Notification, 107).reminded_at is None


@pytest.mark.asyncio
async def test_reminded_notification_is_listed_first(reminder_db):
    database, publish, _, _ = reminder_db
    await service.send_due_reminders(database, publish, REMINDER_NOW)
    _change_notification(database, 108, 20, hours_ago=1)  # 리마인드 시각보다 먼저 만든 새 알림
    items = await repository.list_notifications(
        database, user_id=22, company_id=1, unread_only=False, limit=10, offset=0
    )
    assert {n.notification_id for n in items[:2]} == {101, 102}


@pytest.mark.asyncio
async def test_relay_delivers_valid_messages_and_ignores_broken_ones(monkeypatch):
    from app.notifications import relay

    sent = AsyncMock(return_value=1)
    monkeypatch.setattr(relay.manager, "send_to_user", sent)
    await relay.deliver('{"user_id": 22, "event": {"type": "notification_reminder", "count": 1}}')
    await relay.deliver("not json")
    await relay.deliver('{"event": {}}')
    sent.assert_awaited_once_with(22, {"type": "notification_reminder", "count": 1})


@pytest.mark.asyncio
async def test_reminders_skip_notifications_of_hidden_documents(reminder_db):
    database, publish, published, Notification = reminder_db
    database.session.get(Document, 1).is_deleted = YN.Y
    database.session.flush()
    await service.send_due_reminders(database, publish, REMINDER_NOW)
    assert published == []
    assert database.session.get(Notification, 101).reminded_at is None


@pytest.mark.asyncio
async def test_reminders_skip_notifications_of_superseded_versions(reminder_db):
    database, publish, published, Notification = reminder_db
    # 같은 문서에 새 버전이 승인돼 HEAD가 바뀌면 예전 버전 알림은 리마인드하지 않는다.
    database.session.add(
        DocumentVersion(version_id=2, document_id=1, project_team_id=1, name="document v2", upload_user=10)
    )
    database.session.flush()
    database.session.get(Document, 1).head_version_id = 2
    database.session.flush()

    assert await service.send_due_reminders(database, publish, REMINDER_NOW) == {"reminded": 0, "users": 0}
    assert published == []
    assert database.session.get(Notification, 101).reminded_at is None
