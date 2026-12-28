"""실제 SQL 제약·파일 이동·프론트 multipart 계약을 함께 검증한다."""

import io
import json
import unicodedata
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import pytest
import pytest_asyncio
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_user
from app.core.enums import (
    YN,
    ApprovalMode,
    ApprovalStatus,
    DocumentGrade,
    NotificationType,
    ProjectMemberRole,
)
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    app_error_handler,
)
from app.db import models  # noqa: F401
from app.db.base import Base
from app.db.session import get_db
from app.documents import (
    analysis_service,
    approval_service,
    approval_state,
    service,
    storage_service,
    submission_service,
    version_service,
    workflow_state,
)
from app.documents.models import (
    Document,
    DocumentApproval,
    DocumentVersion,
    VersionTeamImpact,
)
from app.documents.router import router
from app.documents.schemas import (
    ApprovalApproverUpdateRequest,
    ApprovalRequest,
    DocumentAnalysisRequest,
    DocumentAnalysisResult,
    DocumentImpactResult,
    ImpactTeamsUpdateRequest,
)
from app.notifications import repository as notification_repo
from app.notifications import service as notification_service
from app.notifications.models import Notification
from app.notifications.schemas import NotificationResponseRequest
from app.organizations.models import Company, User
from app.projects.models import Project, ProjectMember, ProjectTeam
from app.storage.local import LocalStorage


class AsyncSessionAdapter:
    def __init__(self, session):
        self.session = session

    def add(self, row):
        self.session.add(row)

    def get_bind(self):
        return self.session.get_bind()

    async def get(self, model, identity):
        return self.session.get(model, identity)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def execute(self, statement):
        return self.session.execute(statement)

    async def flush(self):
        self.session.flush()

    async def refresh(self, row):
        self.session.refresh(row)

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.session.rollback()


@pytest_asyncio.fixture(params=["local", "s3"])
async def env(sqlite_schema, monkeypatch, tmp_path, request):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        session.add_all([Company(company_id=i, email_domain=f"company{i}.test") for i in (1, 2)])
        session.flush()
        session.add_all([User(user_id=i, company_id=2 if i == 7 else 1, name=f"user {i}",
                              email=f"{i}@company.test", password_hash="test") for i in range(1, 8)])
        session.flush()
        session.add_all([Project(project_id=1, company_id=1, name="project"),
                         Project(project_id=2, company_id=1, name="other project")])
        session.flush()
        session.add_all([ProjectTeam(project_team_id=t, project_id=2 if t == 30 else 1, name=f"team {t}")
                         for t in (10, 20, 30)])
        session.flush()
        for user_id, project_id, team_id, role in (
            (1, 1, None, ProjectMemberRole.PM),
            (2, 1, 10, ProjectMemberRole.PL),
            (3, 1, 10, ProjectMemberRole.MEMBER),
            (4, 1, 20, ProjectMemberRole.PL),
            (5, 2, None, ProjectMemberRole.PM),
        ):
            session.add(ProjectMember(project_member_id=100 + user_id, user_id=user_id,
                                      project_id=project_id, project_team_id=team_id, role=role))
        session.commit()
        storage = LocalStorage(tmp_path)
        if request.param == "s3":
            from storage_fakes import FakeS3Client

            from app.storage.s3 import S3Storage

            storage = S3Storage("test-bucket", client=FakeS3Client(), kms_key_id="", require_versioning=True)
        monkeypatch.setattr(storage_service, "get_storage", lambda: storage)
        monkeypatch.setattr(storage_service.settings, "STORAGE_BACKEND", request.param)
        monkeypatch.setattr(storage_service.settings, "PII_MASK_KEY", "test-only-fixed-key")
        redis = FakeRedis(decode_responses=True)
        monkeypatch.setattr(workflow_state, "redis_client", redis)
        sent = []

        async def fake_send_task(name, *args):
            """테스트에서는 Celery 브로커에 보내지 않고 등록만 기록한다."""
            sent.append((name, args))
            return True

        monkeypatch.setattr(workflow_state, "send_task", fake_send_task)
        unconnected_analysis = analysis_service._run_document_analysis

        async def completed_analysis(record):
            """승인 흐름 테스트에서만 향후 연결될 파이프라인의 완료 결과를 주입한다."""
            assert record["file_path"].startswith("company_1/temp/")
            assert storage.exists(record["file_path"])
            changed = record["base_version_id"] is not None
            record["minor_policy_version"] = submission_service.MINOR_POLICY_VERSION
            return DocumentAnalysisResult.model_validate({
                "version_id": 0, "status": "COMPLETED", "placeholder": False,
                "parser": {"name": "test-parser", "version": "1"},
                "pii": {"total": 0, "by_type": {}},
                "changes": [{"유형": "수정", "위치": "1", "항목": "본문",
                             "이전 값": "Original document", "이후 값": "Updated document content"}]
                if changed else [],
                "view": {"hunks": [{"skipped": 0, "paragraphs": [{
                    "id": "p1", "type": "modified", "before": "Original document",
                    "after": "Updated document content", "location": "1",
                }]}], "skipped_after": 0} if changed else None,
            })

        monkeypatch.setattr(analysis_service, "_run_document_analysis", completed_analysis)

        async def finished_impact(record):
            """워커가 판정·요약을 다 채운 상태. 판정 중 거절은 해당 테스트에서 record["impact"]를 되돌려 확인한다."""
            return DocumentImpactResult(summaryReady=True, teamsReady=True, placeholder=False)

        monkeypatch.setattr(analysis_service, "_judge_document_impact", finished_impact)
        yield SimpleNamespace(session=session, db=AsyncSessionAdapter(session), redis=redis,
                              user=lambda i: session.get(User, i), root=tmp_path, storage=storage,
                              unconnected_analysis=unconnected_analysis, sent=sent)
        await redis.aclose()
    engine.dispose()


async def analyzed(env, user_id, approver_id, team_id, document=None, **kwargs):
    return await service.start_document_analysis(env.db, DocumentAnalysisRequest(
        file=UploadFile(file=io.BytesIO(b"Updated document content\n"), filename="plan.txt"),
        project_id=1, project_team_id=team_id, to_user_id=approver_id,
        document_id=document.document_id if document else None,
        base_version_id=document.head_version_id if document else None,
        **kwargs,
    ), env.user(user_id))


BODY = ApprovalRequest(teams=[], excludeReason="", summaryOverride="")


@pytest.mark.asyncio
async def test_removed_member_cannot_read_or_submit_after_analysis(env):
    document = existing_document(env)
    user = env.user(3)
    started = await analyzed(env, 3, 102, 10, document)
    env.session.get(ProjectMember, 103).is_deleted = YN.Y
    env.session.commit()

    assert not await workflow_state.doc_repo.list_head_documents(env.db, user, 1)
    with pytest.raises(NotFoundError):
        await service.list_documents(env.db, user, 1)
    with pytest.raises(NotFoundError):
        await service.download_document(env.db, user, version_id=document.head_version_id)
    with pytest.raises(NotFoundError):
        await service.get_document_analysis_result(env.db, started.version_id, user)
    with pytest.raises(NotFoundError):
        await service.get_document_impact_result(env.db, started.version_id, user)
    with pytest.raises(ForbiddenError):
        await service.request_document_approval(env.db, started.version_id, BODY, user)
    with pytest.raises(ForbiddenError):
        await analyzed(env, 3, 102, 10)


@pytest.mark.asyncio
async def test_removed_pm_cannot_submit_or_approve(env):
    started = await analyzed(env, 3, 101, 10)
    request = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    pm = env.session.get(ProjectMember, 101)
    pm.is_deleted = YN.Y
    env.session.commit()

    project = env.session.get(Project, 1)
    assert not workflow_state.can_upload(project, pm, None)
    assert not workflow_state.can_approve(project, pm, env.session.get(ProjectMember, 103))
    with pytest.raises(ForbiddenError):
        await analyzed(env, 1, 101, None)
    with pytest.raises(NotFoundError):
        await analyzed(env, 3, 101, 10)
    with pytest.raises(ForbiddenError):
        await service.approve_document(env.db, request.approval_id, env.user(1))
    with pytest.raises(ForbiddenError):
        await service.reject_document(env.db, request.approval_id, "수정 필요", env.user(1))
    assert env.session.get(DocumentApproval, request.approval_id).status == ApprovalStatus.PENDING


@pytest.mark.asyncio
async def test_deleted_team_excluded_from_submission_and_impact_but_history_survives(env):
    document = existing_document(env)
    env.session.get(ProjectTeam, 10).is_deleted = YN.Y
    for member_id in (102, 103):
        env.session.get(ProjectMember, member_id).is_deleted = YN.Y
    env.session.commit()

    with pytest.raises(NotFoundError):
        await analyzed(env, 1, 101, 10)
    teams = await workflow_state.project_repo.get_project_teams(env.db, 1)
    assert [team.project_team_id for team in teams] == [20]
    assert not await workflow_state.doc_repo.list_team_head_versions(env.db, 1)
    assert await service.list_documents(env.db, env.user(1), 1)
    detail = await workflow_state.doc_repo.get_version_detail(env.db, document.head_version_id)
    assert (detail.submitter, detail.approver, detail.team) == ("user 2", "user 1", "team 10")


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_notification_flow_stores_and_delivers_to_correct_users(env, monkeypatch, decision):
    delivered = []

    async def send(user_id, event):
        # 상태와 알림을 저장한 commit이 끝난 후에만 웹소켓으로 전송한다.
        assert not env.session.in_transaction()
        delivered.append((user_id, event["data"]))
        return 1

    monkeypatch.setattr(notification_service.manager, "send_to_user", send)
    started = await analyzed(env, 3, 102, 10)
    body = ApprovalRequest(teams=["team 20"], excludeReason="", summaryOverride="작업 확인 요청")
    response = await service.request_document_approval(env.db, started.version_id, body, env.user(3))
    assert [(user_id, n["type"]) for user_id, n in delivered] == [(2, "APPROVAL_REQUEST")]
    assert delivered[0][1]["version_id"] == response.version_id
    assert delivered[0][1]["response"] is None
    retry = await service.request_document_approval(env.db, started.version_id, body, env.user(3))
    assert retry == response
    assert len(delivered) == 1

    # Redis의 분석/판정 정보 없이 DB 스냅샷만으로 영향 팀에게 보낸다.
    await env.redis.flushall()
    if decision == "approve":
        await service.approve_document(env.db, response.approval_id, env.user(2))
        assert {(user_id, n["type"]) for user_id, n in delivered[1:]} == {
            (3, "APPROVAL_RESULT"), (2, "APPROVAL_RESULT"), (4, "DOCUMENT_CHANGE")
        }
        impact = next(n for _, n in delivered if n["type"] == "DOCUMENT_CHANGE")
        assert "작업 확인 요청" in impact["content"]
        saved = await notification_service.respond_to_notification(
            env.db, impact["notification_id"],
            NotificationResponseRequest(response="NEED_WORK"), env.user(4),
        )
        await env.db.commit()
        assert saved.response == "NEED_WORK" and saved.is_read == YN.Y
        with pytest.raises(ConflictError):
            await service.approve_document(env.db, response.approval_id, env.user(2))
    else:
        await service.reject_document(env.db, response.approval_id, "수정 필요", env.user(2))
        assert [(user_id, n["type"]) for user_id, n in delivered[1:]] == [(3, "APPROVAL_RESULT")]
        assert "수정 필요" in delivered[-1][1]["content"]
    assert env.session.scalar(select(func.count()).select_from(Notification)) == len(delivered)
    for user_id, event in delivered:
        listed = await notification_repo.list_notifications(
            env.db, user_id=user_id, company_id=1, unread_only=False, limit=20, offset=0
        )
        stored = next(n for n in listed if n.notification_id == event["notification_id"])
        assert stored.version_id == response.version_id
        assert stored.type.value == event["type"]


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_target", [False, True])
async def test_owner_team_receives_approval_without_appearing_in_impact_teams(env, monkeypatch, legacy_target):
    started = await analyzed(env, 3, 102, 10)
    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=["team 10"], excludeReason="", summaryOverride="요약"), env.user(3),
    )
    detail = await service.get_version_analysis(env.db, response.version_id, env.user(2))
    assert detail.impact_target_teams == []

    changed = await service.update_approval_impact_teams(
        env.db, response.approval_id, ImpactTeamsUpdateRequest(teams=["team 10"]), env.user(2),
    )
    assert changed.teams == []

    if legacy_target:
        version = env.session.get(DocumentVersion, response.version_id)
        version.analysis_metadata = {
            **version.analysis_metadata,
            "notification_targets": {"project_id": 1, "team_ids": [10], "summary": "요약"},
        }
        env.session.commit()
        detail = await service.get_version_analysis(env.db, response.version_id, env.user(2))
        assert detail.impact_target_teams == []

    sender = AsyncMock(return_value=1)
    monkeypatch.setattr(notification_service.manager, "send_to_user", sender)
    await service.approve_document(env.db, response.approval_id, env.user(2))
    events = [(call.args[0], call.args[1]["data"])
              for call in sender.await_args_list if call.args[1]["type"] == "notification"]
    assert {(user_id, event["type"]) for user_id, event in events} == {
        (2, "APPROVAL_RESULT"), (3, "APPROVAL_RESULT")
    }
    assert len(events) == 2
    owner_event = next(event for user_id, event in events if user_id == 2)
    assert owner_event["title"] == "소유 문서 승인 완료"
    assert "요약" in owner_event["content"]
    detail = await service.get_version_analysis(env.db, response.version_id, env.user(2))
    assert detail.impact_target_teams == [] and detail.impact_teams == []
    changes = await notification_service.list_sent_changes(env.db, env.user(3), limit=20, offset=0)
    assert changes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["SELF", "SKIP"])
async def test_immediate_approval_notifies_owner_and_impact_teams(env, monkeypatch, mode):
    document = existing_document(env, skip=mode == "SKIP")
    user_id, approver_id = (2, 102) if mode == "SELF" else (3, 103)
    started = await analyzed(env, user_id, approver_id, 10, document)
    sender = AsyncMock(return_value=1)
    monkeypatch.setattr(notification_service.manager, "send_to_user", sender)
    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=["team 20"], excludeReason="", summaryOverride="요약"), env.user(user_id)
    )
    assert response.status == ApprovalStatus.APPROVED
    owner_recipient = 3 if mode == "SELF" else 2
    assert {(call.args[0], call.args[1]["data"]["type"]) for call in sender.await_args_list} == {
        (4, "DOCUMENT_CHANGE"), (owner_recipient, "APPROVAL_RESULT")
    }


async def mark_minor(env, analysis_id, is_minor=True):
    """워커가 저장한 경미 판단을 흉내 낸다 (판단 규칙 자체는 test_minor_change.py)."""
    record = json.loads(await env.redis.get(workflow_state.analysis_key(analysis_id)))
    record["result"]["minor"] = {"is_minor": is_minor, "reason": "테스트", "typos": 0}
    record["minor_policy_version"] = submission_service.MINOR_POLICY_VERSION
    await workflow_state.save_analysis(analysis_id, record)


@pytest.mark.asyncio
@pytest.mark.parametrize("skip", [False, True])
async def test_minor_change_goes_to_head_without_approval_or_notification(env, monkeypatch, skip):
    """경미한 변경: 문서 설정·승인권자와 관계없이 바로 HEAD, 승인 요청·영향 팀 알림 없음."""
    document = existing_document(env, skip=skip)
    started = await analyzed(env, 3, 103 if skip else 101, 10, document)
    await mark_minor(env, started.version_id)
    sender = AsyncMock(return_value=1)
    monkeypatch.setattr(notification_service.manager, "send_to_user", sender)
    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=["team 20"], excludeReason="", summaryOverride=""), env.user(3)
    )
    assert (response.status, response.version_number, response.approval_mode) == (
        ApprovalStatus.APPROVED, 2, ApprovalMode.MINOR,
    )
    sender.assert_not_awaited()
    assert env.session.scalar(select(func.count()).select_from(Notification)) == 0
    assert env.session.get(Document, response.document_id).head_version_id == response.version_id
    detail = await service.get_version_analysis(env.db, response.version_id, env.user(3))
    assert detail.approval_mode == ApprovalMode.MINOR and detail.minor.is_minor


async def start_named(env, user_id, approver_id, team_id, filename):
    return await service.start_document_analysis(env.db, DocumentAnalysisRequest(
        file=UploadFile(file=io.BytesIO(b"Updated document content\n"), filename=filename),
        project_id=1, project_team_id=team_id, to_user_id=approver_id,
    ), env.user(user_id))


@pytest.mark.asyncio
async def test_new_document_with_same_name_is_allowed(env):
    # 같은 이름 문서가 있어도 새 문서로 받는다. 화면이 경고하고 새 버전으로 올릴지는 사용자가 고른다
    name = "요구사항정의서.txt"
    nfd = unicodedata.normalize("NFD", name)
    assert nfd != name
    first = await start_named(env, 3, 102, 10, name)
    second = await start_named(env, 3, 102, 10, nfd)
    await service.request_document_approval(env.db, first.version_id, BODY, env.user(3))
    await service.request_document_approval(env.db, second.version_id, BODY, env.user(3))
    await start_named(env, 3, 102, 10, name.replace(".txt", ".TXT"))
    names = env.session.scalars(select(DocumentVersion.name)).all()
    assert len(names) == 2
    # macOS 파일명(NFD)도 NFC로 저장한다
    assert all(saved == unicodedata.normalize("NFC", saved) for saved in names)


async def upload_named(env, user_id, filename, content=b"Updated document content\n"):
    return await service.upload_document_file(
        env.db, UploadFile(file=io.BytesIO(content), filename=filename), 1, env.user(user_id)
    )


@pytest.mark.asyncio
async def test_upload_is_registered_for_cleanup_even_when_prepare_enqueue_fails(env, monkeypatch):
    from app.core.redis_keys import UPLOAD_REGISTRY, upload_key

    monkeypatch.setattr(workflow_state, "send_task", AsyncMock(return_value=False))
    uploaded = await upload_named(env, 3, "document.txt")
    record = json.loads(await env.redis.get(upload_key(uploaded.upload_id)))
    key = record["storage_key"]

    assert env.storage.exists(key)
    assert await env.redis.zscore(UPLOAD_REGISTRY, key) is not None


@pytest.mark.asyncio
async def test_upload_reports_same_file_and_same_name_documents(env):
    # 첫 승인 전(승인 대기)의 새 문서도 같은 이름으로 잡는다. 확장자는 비교하지 않는다
    first = await start_named(env, 3, 102, 10, "요구사항정의서.txt")
    await service.request_document_approval(env.db, first.version_id, BODY, env.user(3))

    same_name = await upload_named(env, 3, unicodedata.normalize("NFD", "요구사항정의서.MD"), b"other\n")
    [dup] = same_name.duplicates
    assert (dup.name, dup.reasons, dup.version_number, dup.pending, dup.project_team_id) == (
        "요구사항정의서.txt", ["SAME_NAME"], None, True, 10,
    )

    same_file = await upload_named(env, 3, "다른이름.txt")
    assert [d.reasons for d in same_file.duplicates] == [["SAME_FILE"]]

    both = await upload_named(env, 3, "요구사항정의서.txt")
    assert [d.reasons for d in both.duplicates] == [["SAME_FILE", "SAME_NAME"]]

    unrelated = await upload_named(env, 3, "회의록.txt", b"other\n")
    assert unrelated.duplicates == []


@pytest.mark.asyncio
async def test_upload_duplicates_hide_other_teams_private_documents(env):
    started = await service.start_document_analysis(env.db, DocumentAnalysisRequest(
        file=UploadFile(file=io.BytesIO(b"secret\n"), filename="내부계획.txt"),
        project_id=1, project_team_id=10, to_user_id=102,
        document_grade=DocumentGrade.TEAM_PRIVATE,
    ), env.user(3))
    await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    # 같은 팀 PL은 보이고, 다른 팀 PL은 이름·내용이 같아도 알 수 없다
    assert len((await upload_named(env, 2, "내부계획.txt", b"secret\n")).duplicates) == 1
    assert (await upload_named(env, 4, "내부계획.txt", b"secret\n")).duplicates == []


@pytest.mark.asyncio
async def test_new_document_is_never_minor_even_if_record_says_so(env):
    started = await analyzed(env, 3, 101, 10)
    await mark_minor(env, started.version_id)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    assert response.status == ApprovalStatus.PENDING and response.approval_mode == ApprovalMode.NORMAL


@pytest.mark.asyncio
@pytest.mark.parametrize("self_approval", [True, False])
async def test_changing_approver_delivers_request_or_immediate_impact(env, monkeypatch, self_approval):
    # 자기 승인: PL이 PM에게 요청한 뒤 본인으로 변경 → 즉시 승인·영향 팀 알림.
    # 일반: 팀원이 PM에게 요청한 뒤 같은 팀 PL로 변경 → 새 승인권자에게 요청 알림.
    submitter, new_approver = (2, 2) if self_approval else (3, 2)
    started = await analyzed(env, submitter, 101, 10)
    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=["team 20"], excludeReason="", summaryOverride="요약"), env.user(submitter)
    )
    sender = AsyncMock(return_value=1)
    monkeypatch.setattr(notification_service.manager, "send_to_user", sender)
    result = await service.update_approval_request_approver(
        env.db, response.approval_id,
        ApprovalApproverUpdateRequest(user_id=new_approver), env.user(submitter)
    )
    calls = [call.args for call in sender.await_args_list]
    notifications = [(user, event) for user, event in calls if event["type"] == "notification"]
    updates = [user for user, event in calls if event["type"] == "notification_update"]
    expected = {(4, "DOCUMENT_CHANGE"), (3, "APPROVAL_RESULT")} if self_approval else {(2, "APPROVAL_REQUEST")}
    assert {(user, event["data"]["type"]) for user, event in notifications} == expected
    assert result.status == (ApprovalStatus.APPROVED if self_approval else ApprovalStatus.PENDING)
    # 이전 승인권자(PM, user 1)의 요청 알림은 닫히고 목록 갱신 신호를 받는다.
    assert updates == [1]
    env.session.expire_all()
    requests = env.session.scalars(
        select(Notification).where(
            Notification.approval_id == response.approval_id,
            Notification.type == NotificationType.APPROVAL_REQUEST,
        )
    ).all()
    unread = [n.to_user_id for n in requests if n.is_read == YN.N]
    assert unread == ([] if self_approval else [102])


@pytest.mark.asyncio
async def test_changing_to_same_approver_is_rejected(env, monkeypatch):
    started = await analyzed(env, 3, 101, 10)
    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=["team 20"], excludeReason="", summaryOverride="요약"), env.user(3)
    )
    sender = AsyncMock(return_value=1)
    monkeypatch.setattr(notification_service.manager, "send_to_user", sender)
    with pytest.raises(ConflictError, match="이미 지정된 승인권자"):
        await service.update_approval_request_approver(
            env.db, response.approval_id, ApprovalApproverUpdateRequest(user_id=1), env.user(3)
        )
    sender.assert_not_awaited()


def existing_document(env, *, team_id=10, skip=False):
    document = Document(project_id=1, need_approval=YN.N if skip else YN.Y)
    env.session.add(document)
    env.session.flush()
    env.storage.save("company_1/head/original.txt", io.BytesIO(b"Original document\n"))
    version = DocumentVersion(document_id=document.document_id, project_team_id=team_id,
                              upload_user=101 if team_id is None else 102, version_number=1,
                              s3_path="company_1/head/original.txt", name="original.txt")
    env.session.add(version)
    env.session.flush()
    env.session.add(DocumentApproval(version_id=version.version_id, to_user_id=101,
                                     from_user_id=102, status=ApprovalStatus.APPROVED,
                                     decided_at=approval_service.datetime.now(approval_service.UTC)))
    document.head_version_id = version.version_id
    env.session.commit()
    return document


@pytest.mark.asyncio
async def test_head_soft_delete_preserves_storage_and_blocks_analysis_access(env):
    document = existing_document(env)
    started = await analyzed(env, 2, 102, 10, document)
    published = await service.request_document_approval(env.db, started.version_id, BODY, env.user(2))
    versions = env.session.scalars(select(DocumentVersion).where(
        DocumentVersion.document_id == document.document_id
    )).all()
    keys = [version.s3_path for version in versions]
    assert len(keys) == 2 and all(env.storage.exists(key) for key in keys)

    await service.delete_document(env.db, document.document_id, env.user(2))
    await env.db.commit()

    assert all(env.storage.exists(key) for key in keys)
    assert document.head_version_id == published.version_id
    assert not await service.list_documents(env.db, env.user(2), 1)
    assert not await workflow_state.doc_repo.list_team_head_versions(env.db, 1)
    for version in versions:
        with pytest.raises(NotFoundError):
            await service.resolve_document_download(env.db, env.user(2), version_id=version.version_id)
    with pytest.raises(NotFoundError):
        await service.get_document_analysis_result(env.db, started.version_id, env.user(2))
    with pytest.raises(NotFoundError):
        await service.get_document_impact_result(env.db, started.version_id, env.user(2))
    with pytest.raises(NotFoundError):
        await service.request_document_approval(env.db, started.version_id, BODY, env.user(2))


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id,team_id", [(1, None), (2, 10)])
async def test_pm_pl_self_approval_is_immediate(env, user_id, team_id):
    started = await analyzed(env, user_id, 100 + user_id, team_id)
    assert started.status == "COMPLETED"
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(user_id))
    assert (response.status, response.version_number, response.approval_mode) == (ApprovalStatus.APPROVED, 1, ApprovalMode.SELF)
    assert response.is_self_approval == YN.Y
    version = env.session.get(DocumentVersion, response.version_id)
    assert version.project_team_id == team_id
    assert env.session.get(Document, response.document_id).head_version_id == version.version_id
    approval = env.session.get(DocumentApproval, response.approval_id)
    env.session.expire(approval)
    assert approval.is_self_approval is YN.Y
    assert approval.approval_mode is ApprovalMode.SELF
    assert approval.to_user_id == approval.from_user_id == 100 + user_id
    assert approval.decided_at is not None
    assert env.storage.exists(version.s3_path)
    assert version.s3_path.startswith("company_1/head/")
    # Redis 응답 유실 후에도 HEAD 경로와 무관하게 analysis_id로 같은 제출을 찾는다.
    record = json.loads(await env.redis.get(workflow_state.analysis_key(started.version_id)))
    record.pop("approval_response")
    await workflow_state.save_analysis(started.version_id, record)
    retry = await service.request_document_approval(env.db, started.version_id, BODY, env.user(user_id))
    assert retry == response
    assert env.session.scalar(select(func.count()).select_from(DocumentApproval)) == 1
    listed = await service.list_documents(env.db, env.user(3), 1)
    assert listed[0].projectTeamId == team_id
    assert listed[0].team == ("PM 문서" if team_id is None else "team 10")


@pytest.mark.asyncio
async def test_member_self_assignment_is_rejected_but_db_skip_policy_is_honored(env):
    with pytest.raises(ForbiddenError):
        await analyzed(env, 3, 103, 10)
    document = existing_document(env, skip=True)
    started = await analyzed(env, 3, 103, 10, document)
    assert started.status == "COMPLETED"
    result = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    assert (result.status, result.version_number, result.approval_mode) == (ApprovalStatus.APPROVED, 2, ApprovalMode.SKIP)
    assert result.is_self_approval == YN.Y


@pytest.mark.asyncio
async def test_skip_policy_is_revalidated_at_final_submission(env):
    document = existing_document(env, skip=True)
    started = await analyzed(env, 3, 103, 10, document)
    document.need_approval = YN.Y
    env.session.commit()
    with pytest.raises(ForbiddenError):
        await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    assert env.session.scalar(select(func.count()).select_from(DocumentVersion)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("approver_id", [101, 102])
async def test_member_normal_approval_stays_pending_until_designated_approver(env, approver_id):
    started = await analyzed(env, 3, approver_id, 10)
    result = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    assert result.status == ApprovalStatus.PENDING and result.is_self_approval == YN.N
    assert result.approval_mode == ApprovalMode.NORMAL
    with pytest.raises(ForbiddenError):
        await service.approve_document(env.db, result.approval_id, env.user(4))
    approved = await service.approve_document(env.db, result.approval_id, env.user(approver_id - 100))
    assert approved.status == ApprovalStatus.APPROVED and approved.version_number == 1


@pytest.mark.asyncio
async def test_pm_can_update_team_document_without_changing_owner_team(env):
    document = existing_document(env)
    with pytest.raises(ForbiddenError):
        await analyzed(env, 1, 101, None, document)
    started = await analyzed(env, 1, 101, 10, document)
    result = await service.request_document_approval(env.db, started.version_id, BODY, env.user(1))
    assert result.version_number == 2
    assert env.session.get(DocumentVersion, result.version_id).project_team_id == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id,team_id,approver_id,error", [
    (3, None, 101, ForbiddenError), (3, 20, 101, ForbiddenError),
    (3, 10, 104, ForbiddenError), (3, 10, 105, NotFoundError),
    (1, 30, 101, NotFoundError), (6, None, 101, ForbiddenError),
    (7, None, 101, NotFoundError),
])
async def test_submission_permissions(env, user_id, team_id, approver_id, error):
    with pytest.raises(error):
        await analyzed(env, user_id, approver_id, team_id)


@pytest.mark.asyncio
async def test_teamless_pm_cannot_choose_team_private_scope(env):
    with pytest.raises(AppError, match="팀 내부"):
        await analyzed(env, 1, 101, None, document_grade=DocumentGrade.TEAM_PRIVATE)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["flush", "commit"])
async def test_direct_approval_failure_rolls_back_db_and_restores_file(env, monkeypatch, failure):
    started = await analyzed(env, 1, 101, None)
    record = json.loads(await env.redis.get(workflow_state.analysis_key(started.version_id)))
    original_flush = env.db.flush

    async def fail_after_file_move():
        if env.storage.exists(record["file_path"].replace("/temp/", "/head/", 1)):
            raise RuntimeError("save failed")
        await original_flush()

    with monkeypatch.context() as patch:
        patch.setattr(env.db, failure, AsyncMock(side_effect=(
            fail_after_file_move if failure == "flush" else RuntimeError("save failed")
        )))
        with pytest.raises(RuntimeError, match="save failed"):
            await service.request_document_approval(env.db, started.version_id, BODY, env.user(1))
    assert env.storage.exists(record["file_path"])
    assert env.session.scalar(select(func.count()).select_from(DocumentApproval)) == 0
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(1))
    assert response.status == ApprovalStatus.APPROVED


@pytest.mark.asyncio
async def test_postcommit_redis_failure_retries_without_duplicate_approval(env, monkeypatch):
    started = await analyzed(env, 1, 101, None)
    save = workflow_state.save_analysis

    async def fail_response(version_id, record, **kwargs):
        if "approval_response" in record:
            raise ServiceUnavailableError("Redis unavailable")
        return await save(version_id, record, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(workflow_state, "save_analysis", fail_response)
        with pytest.raises(ServiceUnavailableError):
            await service.request_document_approval(env.db, started.version_id, BODY, env.user(1))
    assert env.session.scalar(select(func.count()).select_from(DocumentApproval)) == 1
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(1))
    assert response.status == ApprovalStatus.APPROVED
    assert env.session.scalar(select(func.count()).select_from(DocumentApproval)) == 1


@pytest.mark.asyncio
async def test_sql_constraint_rejects_inconsistent_self_flag(env):
    document = existing_document(env)
    version = DocumentVersion(document_id=document.document_id, project_team_id=None,
                              upload_user=101, name="self.txt")
    env.session.add(version)
    env.session.flush()
    env.session.add(DocumentApproval(version_id=version.version_id, to_user_id=101,
                                     from_user_id=101, is_self_approval=YN.N))
    with pytest.raises(IntegrityError, match="ck_approval_self_flag"):
        env.session.flush()
    env.session.rollback()


@pytest.mark.asyncio
async def test_upload_document_contract(env):
    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(router, prefix="/api/v1")

    async def override_db():
        yield env.db

    actor = {"user_id": 1}
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: env.user(actor["user_id"])
    with TestClient(app) as client:
        uploaded = client.post("/api/v1/documents/upload-document", data={"project_id": 1},
                               files={"file": ("plan.txt", b"Document contents\n", "text/plain")})
        assert uploaded.status_code == 201, uploaded.text
        upload_id = uploaded.json()["upload_id"]
        actor["user_id"] = 2
        forbidden = client.post("/api/v1/documents/document-analysis", data={
            "upload_id": upload_id, "project_id": 1, "project_team_id": 10, "to_user_id": 102,
        })
        assert forbidden.status_code == 403
        actor["user_id"] = 1
        # PM의 multipart 요청에는 project_team_id 자체가 없다.
        started = client.post("/api/v1/documents/document-analysis", data={
            "upload_id": upload_id, "project_id": 1, "to_user_id": 101,
        })
        assert started.status_code == 202 and started.json()["status"] == "COMPLETED", started.text
        result = client.post(f'/api/v1/documents/approval-request/{started.json()["version_id"]}',
                             json=BODY.model_dump())
        assert result.status_code == 200 and result.json()["status"] == "APPROVED", result.text
        assert result.json()["is_self_approval"] == "Y"
        assert result.json()["approval_mode"] == "SELF"
        assert client.get("/api/v1/documents?project_id=1").json()[0]["projectTeamId"] is None
        policy = client.patch(f'/api/v1/documents/approval-policy/{result.json()["document_id"]}',
                              json={"policy": "SKIP"})
        assert policy.status_code == 204


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["NORMAL", "SELF", "SKIP"])
@pytest.mark.parametrize("override", ["", " \n최종 요약 1\n최종 요약 2\n최종 요약 3\n "])
async def test_analysis_snapshot_is_saved_with_submission(env, mode, override):
    document = existing_document(env, skip=mode == "SKIP")
    submitter_id = 2 if mode == "SELF" else 3
    approver_id = 103 if mode == "SKIP" else 102
    started = await analyzed(env, submitter_id, approver_id, 10, document)
    assert started.status == "COMPLETED"
    before = await service.get_document_analysis_result(env.db, started.version_id, env.user(submitter_id))
    assert before.view is not None and before.view.hunks
    record = json.loads(await env.redis.get(workflow_state.analysis_key(started.version_id)))
    record["impact"]["summary"] = ["AI 요약 1", "AI 요약 2", "AI 요약 3"]
    record["result"]["warnings"] = ["파싱 경고"]
    record["result"]["overwrite"] = {"count": 2, "message": "덮어쓰기 경고"}
    await workflow_state.save_analysis(started.version_id, record)
    body = ApprovalRequest(teams=["team 20"], excludeReason="제외 사유", summaryOverride=override)
    expected_summary = ["최종 요약 1", "최종 요약 2", "최종 요약 3"] if override.strip() else record["impact"]["summary"]
    response = await service.request_document_approval(env.db, started.version_id, body, env.user(submitter_id))
    env.session.expire_all()
    version = env.session.get(DocumentVersion, response.version_id)
    assert version.analysis_changes == record["result"]["changes"]
    assert version.change_view == record["result"]["view"]
    assert version.summary == expected_summary
    metadata = dict(version.analysis_metadata)
    if mode != "NORMAL":
        embedding = metadata.pop("embedding")
        assert embedding["status"] == "PENDING" and embedding["error"] is None
        assert datetime.fromisoformat(embedding["updated_at"])
    assert metadata == {
        "schema_version": service.ANALYSIS_SCHEMA_VERSION,
        "upload_id": record["upload_id"],
        "file_size": record["file_size"],
        "original_filename": record["original_filename"],
        **{key: record["result"][key] for key in ("parser", "overwrite", "warnings", "pii", "minor", "placeholder")},
        "content": None,
        "notification_targets": {
            "project_id": 1, "team_ids": [20], "summary": "\n".join(expected_summary)
        },
    }
    # Redis 유실/만료 후에도 제출자와 승인자는 동일한 DB 결과를 읽는다.
    await env.redis.flushall()
    result = await service.get_version_analysis(env.db, response.version_id, env.user(2))
    assert result.version_id == response.version_id
    assert result.analysis_version_id == started.version_id
    assert result.approval_status == response.status
    assert result.summary == expected_summary
    assert result.view.model_dump() == version.change_view
    assert result.warnings == ["파싱 경고"]
    assert result.overwrite.count == 2
    by_analysis_id = await service.get_document_analysis_result(env.db, started.version_id, env.user(submitter_id))
    assert by_analysis_id.version_id == started.version_id
    assert by_analysis_id.view == result.view
    if mode != "NORMAL":
        listed = await service.list_documents(env.db, env.user(submitter_id), 1)
        assert listed[0].changes == len(result.changes)
        assert listed[0].summary == "\n".join(expected_summary)


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "reject", "cancel"])
async def test_analysis_snapshot_survives_decisions_and_file_removal(env, decision):
    document = existing_document(env)
    started = await analyzed(env, 3, 102, 10, document)
    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=[], excludeReason="", summaryOverride="보관할 요약"), env.user(3),
    )
    snapshot = await service.get_version_analysis(env.db, response.version_id, env.user(2))
    if decision == "approve":
        await service.approve_document(env.db, response.approval_id, env.user(2))
    elif decision == "reject":
        await service.reject_document(env.db, response.approval_id, "수정 필요", env.user(2))
    else:
        await service.cancel_approval_request(env.db, response.approval_id, env.user(3))
    await env.redis.flushall()
    # 승인 파일마저 없어도 원본을 다시 파싱하지 않고 저장된 비교를 반환한다.
    version = env.session.get(DocumentVersion, response.version_id)
    if version.s3_path:
        env.storage.delete(version.s3_path)
    saved = await service.get_version_analysis(env.db, response.version_id, env.user(3))
    assert saved.changes == snapshot.changes and saved.view == snapshot.view
    assert saved.summary == ["보관할 요약"]
    assert saved.approval_status == {
        "approve": ApprovalStatus.APPROVED, "reject": ApprovalStatus.REJECTED, "cancel": ApprovalStatus.CANCELED,
    }[decision]


@pytest.mark.asyncio
async def test_new_empty_analysis_is_distinct_from_legacy_unsaved_analysis(env):
    legacy = existing_document(env)
    with pytest.raises(NotFoundError, match="저장된 분석"):
        await service.get_version_analysis(env.db, legacy.head_version_id, env.user(2))
    started = await analyzed(env, 1, 101, None)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(1))
    await env.redis.flushall()
    result = await service.get_version_analysis(env.db, response.version_id, env.user(4))
    assert result.changes == [] and result.view is None and result.summary == []
    assert not result.placeholder


@pytest.mark.asyncio
async def test_version_snapshot_does_not_follow_later_head_or_redis_edits(env):
    document = existing_document(env)
    first = await analyzed(env, 2, 102, 10, document)
    body = ApprovalRequest(teams=[], excludeReason="", summaryOverride="첫 요약")
    response = await service.request_document_approval(env.db, first.version_id, body, env.user(2))
    snapshot = await service.get_version_analysis(env.db, response.version_id, env.user(2))
    record = json.loads(await env.redis.get(workflow_state.analysis_key(first.version_id)))
    record["result"]["changes"] = []
    record["result"]["view"] = None
    await workflow_state.save_analysis(first.version_id, record)
    with pytest.raises(ConflictError):
        await service.request_document_approval(env.db, first.version_id,
            body.model_copy(update={"summaryOverride": "다른 요약"}), env.user(2))
    second = await analyzed(env, 2, 102, 10, document)
    await service.request_document_approval(env.db, second.version_id,
        body.model_copy(update={"summaryOverride": "두 번째 요약"}), env.user(2))
    await env.redis.flushall()
    saved = await service.get_version_analysis(env.db, response.version_id, env.user(2))
    assert saved.view == snapshot.view and saved.changes == snapshot.changes
    assert saved.summary == ["첫 요약"]
    assert document.head_version_id != saved.version_id


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id,error", [(1, ForbiddenError), (4, ForbiddenError), (5, NotFoundError), (6, NotFoundError), (7, NotFoundError)])
async def test_pending_analysis_is_scoped_to_participants_and_owner_team(env, user_id, error):
    started = await analyzed(env, 3, 102, 10)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    await env.redis.flushall()
    with pytest.raises(error):
        await service.get_version_analysis(env.db, response.version_id, env.user(user_id))
    with pytest.raises(error):
        await service.get_document_analysis_result(env.db, started.version_id, env.user(user_id))


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_target", [False, True])
async def test_team_private_analysis_stays_private_after_approval(env, monkeypatch, legacy_target):
    started = await analyzed(env, 3, 101, 10, document_grade=DocumentGrade.TEAM_PRIVATE)
    await _set_impact(env, started.version_id, summaryReady=True, teamsReady=False)
    body = ApprovalRequest(teams=["team 20"] if legacy_target else [], excludeReason="", summaryOverride="요약")
    response = await service.request_document_approval(env.db, started.version_id, body, env.user(3))
    version = env.session.get(DocumentVersion, response.version_id)
    assert version.analysis_metadata["notification_targets"]["team_ids"] == []
    updated = await service.update_approval_impact_teams(
        env.db, response.approval_id, ImpactTeamsUpdateRequest(teams=["team 20"]), env.user(1),
    )
    assert updated.teams == []
    if legacy_target:
        version.analysis_metadata = {
            **version.analysis_metadata,
            "notification_targets": {"project_id": 1, "team_ids": [20], "summary": "요약"},
        }
        env.session.commit()
    sender = AsyncMock(return_value=1)
    monkeypatch.setattr(notification_service.manager, "send_to_user", sender)
    await service.approve_document(env.db, response.approval_id, env.user(1))
    events = [(call.args[0], call.args[1]["data"]["type"])
              for call in sender.await_args_list if call.args[1]["type"] == "notification"]
    assert set(events) == {(2, "APPROVAL_RESULT"), (3, "APPROVAL_RESULT")}
    assert len(events) == 2
    assert version.analysis_metadata["notification_targets"]["team_ids"] == []
    with pytest.raises(ForbiddenError):
        await service.get_version_analysis(env.db, response.version_id, env.user(4))
    detail = await service.get_version_analysis(env.db, response.version_id, env.user(1))
    assert detail.approval_status == ApprovalStatus.APPROVED
    assert detail.impact_teams == [] and detail.impact_target_teams == []


@pytest.mark.asyncio
async def test_version_analysis_api_reads_db_without_redis(env, monkeypatch):
    document = existing_document(env)
    started = await analyzed(env, 2, 102, 10, document)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(2))
    # 저장 결과 조회에는 Redis가 완전히 중단되어도 영향이 없다.
    monkeypatch.setattr(workflow_state, "redis_client", SimpleNamespace(get=AsyncMock(side_effect=AssertionError("Redis accessed"))))
    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(router, prefix="/api/v1")

    async def override_db():
        yield env.db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: env.user(2)
    with TestClient(app) as client:
        saved = client.get(f"/api/v1/documents/document-version/{response.version_id}")
        assert saved.status_code == 200, saved.text
        payload = saved.json()
        assert payload["version_id"] == response.version_id and payload["view"]["hunks"]
        assert payload["changes"] and payload["parser"] and payload["pii"] is not None
        assert payload["approval_status"] == "APPROVED"
        assert payload["submitter_user_id"] == payload["approver_user_id"] == 2
        original = client.get(f"/api/v1/documents/document-analysis/result/{started.version_id}")
        assert original.status_code == 200 and original.json()["view"] == payload["view"]
        assert original.json()["version_id"] == started.version_id
        assert client.get("/api/v1/documents/document-version/0").status_code == 422
        assert client.get("/api/v1/documents/document-version/9999").status_code == 404
        del app.dependency_overrides[get_current_user]
        assert client.get(f"/api/v1/documents/document-version/{response.version_id}").status_code == 401


@pytest.mark.asyncio
async def test_retained_analysis_expires_after_approval_with_db_snapshot(env):
    import fakeredis

    from app.worker.tasks.maintenance import (
        RETAINED_ANALYSIS_TTL,
        expire_retained_analysis,
    )

    started = await analyzed(env, 3, 102, 10)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    key = workflow_state.analysis_key(started.version_id)
    redis = fakeredis.FakeRedis(decode_responses=True)
    redis.set(key, await env.redis.get(key))
    now = datetime.now(UTC)

    assert await expire_retained_analysis(env.db, redis, key, now) is None
    assert redis.ttl(key) == -1

    await service.approve_document(env.db, response.approval_id, env.user(2))
    assert await expire_retained_analysis(env.db, redis, key, now) == "settled"
    assert 0 < redis.ttl(key) <= RETAINED_ANALYSIS_TTL

    # TTL 만료 이후에도 DB의 승인 결과와 분석 내용은 조회할 수 있다.
    await env.redis.delete(key)
    result = await service.get_document_analysis_result(env.db, started.version_id, env.user(3))
    detail = await service.get_version_analysis(env.db, response.version_id, env.user(3))
    assert result.status == "COMPLETED"
    assert detail.approval_status == ApprovalStatus.APPROVED
    assert detail.version_number == 1


@pytest.mark.asyncio
async def test_version_identity_distinguishes_submitter_and_approver_with_same_name(env):
    env.user(2).name = env.user(3).name = "동명이인"
    env.session.commit()
    started = await analyzed(env, 3, 102, 10)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    detail = await service.get_version_analysis(env.db, response.version_id, env.user(2))
    assert detail.submitter == detail.approver == "동명이인"
    assert detail.submitter_user_id == 3
    assert detail.approver_user_id == 2


@pytest.mark.asyncio
async def test_download_uses_storage_permissions_and_keeps_temp_file_until_sent(env, monkeypatch):
    started = await analyzed(env, 3, 102, 10)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    version = env.session.get(DocumentVersion, response.version_id)
    assert version.s3_path.startswith("company_1/temp/")
    opened_paths = []
    original_open = env.storage.open

    @contextmanager
    def tracked_open(key):
        with original_open(key) as path:
            opened_paths.append(path)
            yield path

    monkeypatch.setattr(env.storage, "open", tracked_open)
    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(router, prefix="/api/v1")

    async def override_db():
        yield env.db

    actor = {"user_id": 3}
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: env.user(actor["user_id"])
    with TestClient(app) as client:
        downloaded = client.get("/api/v1/documents/download-document", params={"version_id": response.version_id})
        assert downloaded.status_code == 200
        assert downloaded.content == b"Updated document content\n"
        assert "plan.txt" in downloaded.headers["content-disposition"]
        if env.storage.name == "s3":
            assert opened_paths and not opened_paths[-1].exists()
        actor["user_id"] = 4
        assert client.get("/api/v1/documents/download-document", params={"version_id": response.version_id}).status_code == 403
        actor["user_id"] = 7
        assert client.get("/api/v1/documents/download-document", params={"filename": version.s3_path}).status_code == 400
        assert client.get("/api/v1/documents/download-document", params={"filename": version.s3_path.rsplit("/", 1)[-1]}).status_code == 404
        actor["user_id"] = 3
        assert client.get("/api/v1/documents/download-document", params={"filename": "../outside.txt"}).status_code == 400
        assert client.get("/api/v1/documents/download-document", params={"filename": "C:/outside.txt"}).status_code == 400
        del app.dependency_overrides[get_current_user]
        assert client.get("/api/v1/documents/download-document", params={"version_id": response.version_id}).status_code == 401


@pytest.mark.asyncio
async def test_legacy_keys_are_supported_only_by_local_storage(env):
    if env.storage.name != "local":
        with pytest.raises(AppError):
            storage_service.resolve_document_key("storage/head/original.txt", 1, area="head")
        return
    document = existing_document(env)
    version = env.session.get(DocumentVersion, document.head_version_id)
    env.storage.move(version.s3_path, "head/original.txt")
    version.s3_path = "storage/head/original.txt"
    env.session.commit()
    started = await analyzed(env, 2, 102, 10, document)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(2))
    assert response.status == ApprovalStatus.APPROVED
    assert env.session.get(DocumentVersion, response.version_id).s3_path.startswith("company_1/head/")


@pytest.mark.asyncio
async def test_original_is_saved_in_temp_once_before_analysis_and_stays_until_approval(env):
    uploaded = await service.upload_document_file(env.db,
        UploadFile(file=io.BytesIO(b"One original document\n"), filename="one.txt"), 1, env.user(3))
    upload_record = json.loads(await env.redis.get(f"documents:upload:{uploaded.upload_id}"))
    source = upload_record["storage_key"]
    assert source.startswith("company_1/temp/") and env.storage.exists(source)
    head = source.replace("/temp/", "/head/", 1)
    body = DocumentAnalysisRequest(upload_id=uploaded.upload_id, project_id=1, project_team_id=10, to_user_id=102)
    first = await service.start_document_analysis(env.db, body, env.user(3))
    second = await service.start_document_analysis(env.db, body, env.user(3))
    assert first.status == second.status == "COMPLETED"
    assert first.file_path == second.file_path == source
    assert env.storage.exists(source)
    assert not env.storage.exists(head)
    assert env.session.scalar(select(func.count()).select_from(DocumentVersion)) == 0
    if env.storage.name == "s3":
        assert len([call for call in env.storage.client.calls if call[0] == "put_object"]) == 1
        assert not [call for call in env.storage.client.calls if call[0] == "copy_object"]
    response = await service.request_document_approval(env.db, first.version_id, BODY, env.user(3))
    assert response.status == ApprovalStatus.PENDING
    assert env.storage.exists(source)
    assert env.session.get(DocumentVersion, response.version_id).s3_path == source
    if env.storage.name == "s3":
        assert not [call for call in env.storage.client.calls if call[0] == "copy_object"]
    assert (await service.request_document_approval(env.db, first.version_id, BODY, env.user(3))) == response
    with pytest.raises(ConflictError, match="이미"):
        await service.request_document_approval(env.db, second.version_id, BODY, env.user(3))
    with pytest.raises(ConflictError):
        await service.start_document_analysis(env.db, body, env.user(3))
    assert env.session.scalar(select(func.count()).select_from(DocumentApproval)) == 1
    await service.approve_document(env.db, response.approval_id, env.user(2))
    assert env.storage.exists(head)
    assert not env.storage.exists(source)
    if env.storage.name == "s3":
        assert len([call for call in env.storage.client.calls if call[0] == "put_object"]) == 1
        assert env.storage.client.objects[source] == []


@pytest.mark.asyncio
async def test_changed_original_is_rejected_before_approval_request(env):
    started = await analyzed(env, 3, 102, 10)
    source = started.file_path
    env.storage.delete(source)
    env.storage.save(source, io.BytesIO(b"Replaced after analysis\n"))
    with pytest.raises(ConflictError, match="원본이 다릅니다"):
        await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    assert env.storage.exists(source)
    assert not env.storage.exists(source.replace("/temp/", "/head/", 1))
    assert env.session.scalar(select(func.count()).select_from(DocumentVersion)) == 0


@pytest.mark.asyncio
async def test_request_commit_failure_keeps_unapproved_original_in_temp(env, monkeypatch):
    started = await analyzed(env, 3, 102, 10)
    source = started.file_path
    with monkeypatch.context() as patch:
        patch.setattr(env.db, "commit", AsyncMock(side_effect=RuntimeError("commit failed")))
        with pytest.raises(RuntimeError, match="commit failed"):
            await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    assert env.storage.exists(source)
    assert env.session.scalar(select(func.count()).select_from(DocumentVersion)) == 0
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    assert response.status == ApprovalStatus.PENDING
    assert env.storage.exists(source)


@pytest.mark.asyncio
async def test_failed_copy_does_not_create_submission_or_remove_original(env, monkeypatch):
    started = await analyzed(env, 1, 101, None)
    source = started.file_path
    with monkeypatch.context() as patch:
        patch.setattr(env.storage, "copy", lambda *args: (_ for _ in ()).throw(OSError("storage failed")))
        with pytest.raises(ServiceUnavailableError):
            await service.request_document_approval(env.db, started.version_id, BODY, env.user(1))
    assert env.storage.exists(source)
    assert env.session.scalar(select(func.count()).select_from(DocumentApproval)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("preuploaded", [False, True])
async def test_unconnected_pipeline_keeps_analysis_pending_after_first_temp_upload(env, monkeypatch, preuploaded):
    content = b"Original uploaded before parser\n"
    file = UploadFile(file=io.BytesIO(content), filename="before-parser.txt")
    payload = {"file": file}
    if preuploaded:
        uploaded = await service.upload_document_file(env.db, file, 1, env.user(3))
        payload = {"upload_id": uploaded.upload_id}
    observed = []

    async def unconnected_analysis(record):
        key = record["file_path"]
        assert key.startswith("company_1/temp/")
        with env.storage.open(key) as path:
            assert path.read_bytes() == content
        observed.append(key)
        return await env.unconnected_analysis(record)

    monkeypatch.setattr(analysis_service, "_run_document_analysis", unconnected_analysis)
    started = await service.start_document_analysis(env.db, DocumentAnalysisRequest(
        project_id=1, project_team_id=10, to_user_id=102, **payload,
    ), env.user(3))
    assert observed == [started.file_path]
    assert started.status == "PENDING" and not started.placeholder
    # 업로드 직후 미리 파싱, 분석 기록 저장 뒤 분석 작업이 등록된다 (워커가 result를 갱신)
    assert (service.PREPARE_TASK, (started.file_path, ANY)) in env.sent
    assert env.sent[-1] == (service.ANALYZE_TASK, (started.version_id,))
    record = json.loads(await env.redis.get(workflow_state.analysis_key(started.version_id)))
    assert 0 < await env.redis.ttl(workflow_state.analysis_key(started.version_id)) <= service.ANALYSIS_TTL
    assert "head" in record and record["base"] is None
    result = await service.get_document_analysis_result(env.db, started.version_id, env.user(3))
    assert result.status == "PENDING" and not result.placeholder
    assert result.parser is None and result.changes == [] and result.view is None
    with pytest.raises(ConflictError, match="분석이 완료"):
        await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    assert env.session.scalar(select(func.count()).select_from(DocumentVersion)) == 0
    assert env.storage.exists(started.file_path)
    if env.storage.name == "s3":
        writes = [kwargs["Key"] for operation, kwargs in env.storage.client.calls if operation == "put_object"]
        assert writes == [started.file_path]
        assert not [call for call in env.storage.client.calls if call[0] == "copy_object"]


@pytest.mark.asyncio
async def test_missing_temp_upload_cannot_start_pipeline(env, monkeypatch):
    uploaded = await service.upload_document_file(env.db,
        UploadFile(file=io.BytesIO(b"Uploaded file\n"), filename="missing.txt"), 1, env.user(3))
    upload = json.loads(await env.redis.get(f"documents:upload:{uploaded.upload_id}"))
    env.storage.delete(upload["storage_key"])
    runner = AsyncMock(side_effect=AssertionError("pipeline called without uploaded file"))
    monkeypatch.setattr(analysis_service, "_run_document_analysis", runner)
    with pytest.raises(NotFoundError):
        await service.start_document_analysis(env.db, DocumentAnalysisRequest(
            upload_id=uploaded.upload_id, project_id=1, project_team_id=10, to_user_id=102,
        ), env.user(3))
    runner.assert_not_awaited()


@pytest.mark.asyncio
async def test_analysis_records_head_and_fails_when_task_cannot_be_queued(env, monkeypatch):
    """수정본은 HEAD 파일 정보를 기록에 넣고, 분석 작업 등록에 실패하면 결과를 FAILED로 둔다."""
    monkeypatch.setattr(analysis_service, "_run_document_analysis", env.unconnected_analysis)

    async def broker_down(name, *args):
        return name != service.ANALYZE_TASK

    monkeypatch.setattr(workflow_state, "send_task", broker_down)
    document = existing_document(env)
    started = await analyzed(env, 3, 102, 10, document)
    assert started.status == "FAILED"

    record = json.loads(await env.redis.get(workflow_state.analysis_key(started.version_id)))
    head = env.session.get(DocumentVersion, record["base_version_id"])
    assert record["head"] == {
        "storage_key": head.s3_path, "file_hash": head.file_hash, "label": f"v{head.version_number}",
        "document_grade": head.document_grade.value,
    }
    result = await service.get_document_analysis_result(env.db, started.version_id, env.user(3))
    assert result.status == "FAILED" and result.error == service.ENQUEUE_FAILED_MESSAGE

    # 영향 팀 판정 재료: 프로젝트 팀 전부, 팀 소유 HEAD 문서 (바뀌는 문서 자신은 뺀다)
    impact_input = record["impact_input"]
    assert impact_input["owner_team_id"] == 10
    assert impact_input["document_team_private"] is False
    team_ids = {team.project_team_id for team in env.session.scalars(select(ProjectTeam).where(ProjectTeam.project_id == 1))}
    assert {team["team_id"] for team in impact_input["teams"]} == team_ids
    assert all(doc["name"] != head.name for doc in impact_input["team_documents"])


@pytest.mark.asyncio
async def test_exclude_reason_is_optional_even_when_ai_checked_team_is_dropped(env):
    started = await analyzed(env, 3, 102, 10)
    key = workflow_state.analysis_key(started.version_id)
    record = json.loads(await env.redis.get(key))
    record["impact"] = {
        "summary": [], "summaryReady": True, "teamsReady": True, "placeholder": False,
        "impactTeams": [
            {"name": "team 20", "checked": True, "confidence": "높음", "reason": "영향"},
        ],
    }
    await env.redis.set(key, json.dumps(record, ensure_ascii=False))

    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=[], excludeReason="", summaryOverride="요약"), env.user(3),
    )
    assert response.approval_id is not None


async def _set_impact(env, analysis_id, **impact):
    key = workflow_state.analysis_key(analysis_id)
    record = json.loads(await env.redis.get(key))
    record["impact"] = {"summary": [], "impactTeams": [], **impact}
    await env.redis.set(key, json.dumps(record, ensure_ascii=False))


@pytest.mark.asyncio
@pytest.mark.parametrize("override", ["", "직접 쓴 요약"])
async def test_approval_is_rejected_while_impact_teams_are_being_judged(env, override):
    # 판정 중에 보내면 영향 팀 0개로 확정되므로, 요약을 직접 썼어도 판정은 기다린다
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_impact(env, started.version_id, summaryReady=True, teamsReady=False, placeholder=True)
    before = env.session.query(DocumentApproval).count()

    with pytest.raises(ConflictError, match="영향 팀 판정"):
        await service.request_document_approval(
            env.db, started.version_id,
            ApprovalRequest(teams=[], excludeReason="", summaryOverride=override), env.user(3),
        )
    assert env.session.query(DocumentApproval).count() == before


@pytest.mark.asyncio
async def test_approval_waits_for_summary_unless_submitter_wrote_one(env):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_impact(env, started.version_id, summaryReady=False, teamsReady=True, placeholder=True)

    with pytest.raises(ConflictError, match="요약"):
        await service.request_document_approval(
            env.db, started.version_id,
            ApprovalRequest(teams=[], excludeReason="", summaryOverride="  \n "), env.user(3),
        )
    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=[], excludeReason="", summaryOverride="직접 쓴 요약"), env.user(3),
    )
    assert response.approval_id is not None


FAILED_IMPACT = {
    "summary": ["요약"], "summaryReady": True, "teamsReady": True, "teamsError": "failed", "placeholder": False,
    "impactTeams": [{"name": "team 20", "checked": False, "confidence": None, "reason": ""}],
}


@pytest.mark.asyncio
async def test_failed_judgment_needs_teams_or_explicit_no_impact(env):
    # 판정이 실패하면 AI 제안이 없다. 팀 0개로 보내려면 '영향 팀 없음'을 직접 확인해야 한다
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_impact(env, started.version_id, **FAILED_IMPACT)

    with pytest.raises(ConflictError, match="영향 팀 없음"):
        await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=[], excludeReason="", summaryOverride="", confirmNoImpact=True), env.user(3),
    )
    assert response.approval_id is not None


@pytest.mark.asyncio
async def test_failed_judgment_accepts_teams_chosen_by_submitter(env):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_impact(env, started.version_id, **FAILED_IMPACT)

    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=["team 20"], excludeReason="", summaryOverride=""), env.user(3),
    )
    assert response.approval_id is not None


@pytest.mark.asyncio
async def test_retry_failed_judgment_requeues_and_is_limited(env):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    key = workflow_state.analysis_key(started.version_id)
    await _set_impact(env, started.version_id, **FAILED_IMPACT)
    record = json.loads(await env.redis.get(key))
    record["impact_log"] = {"judge_error": "ValueError", "summary": {"calls": 1}}
    await env.redis.set(key, json.dumps(record, ensure_ascii=False))
    env.sent.clear()

    impact = await service.retry_document_impact(env.db, started.version_id, env.user(3))

    assert impact.teamsReady is False and impact.teamsError is None and impact.impactTeams == []
    assert impact.summary == ["요약"]  # 요약은 그대로 둔다
    assert env.sent == [("impact.judge", (started.version_id, 1))]
    record = json.loads(await env.redis.get(key))
    assert record["impact_retries"] == 1 and record["impact_retried_at"]
    assert record["impact_log"] == {"summary": {"calls": 1}}  # 지난 실패 표시는 지운다

    # 판정 중에는 다시 시도할 실패가 없다
    with pytest.raises(ConflictError, match="실패가 없습니다"):
        await service.retry_document_impact(env.db, started.version_id, env.user(3))

    # 상한(2번)을 넘으면 직접 고르게 한다
    await _set_impact(env, started.version_id, **FAILED_IMPACT)
    record = json.loads(await env.redis.get(key))
    record["impact_retries"] = service.IMPACT_RETRY_LIMIT
    await env.redis.set(key, json.dumps(record, ensure_ascii=False))
    with pytest.raises(ConflictError, match="직접 선택"):
        await service.retry_document_impact(env.db, started.version_id, env.user(3))


@pytest.mark.asyncio
async def test_retry_is_refused_when_llm_is_not_configured_or_after_request(env):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_impact(env, started.version_id, **{**FAILED_IMPACT, "teamsError": "not_configured"})
    with pytest.raises(ConflictError, match="설정되지 않아"):
        await service.retry_document_impact(env.db, started.version_id, env.user(3))

    await _set_impact(env, started.version_id, **FAILED_IMPACT)
    await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=["team 20"], excludeReason="", summaryOverride=""), env.user(3),
    )
    with pytest.raises(ConflictError, match="이미 승인 요청"):
        await service.retry_document_impact(env.db, started.version_id, env.user(3))


@pytest.mark.asyncio
async def test_retry_restores_failure_when_task_cannot_be_queued(env, monkeypatch):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_impact(env, started.version_id, **FAILED_IMPACT)

    async def broker_down(name, *args):
        return False

    monkeypatch.setattr(workflow_state, "send_task", broker_down)
    with pytest.raises(ServiceUnavailableError):
        await service.retry_document_impact(env.db, started.version_id, env.user(3))
    record = json.loads(await env.redis.get(workflow_state.analysis_key(started.version_id)))
    assert record["impact"]["teamsError"] == "failed" and "impact_retries" not in record


@pytest.mark.asyncio
async def test_retry_is_only_for_the_submitter(env):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_impact(env, started.version_id, **FAILED_IMPACT)
    with pytest.raises(ForbiddenError):
        await service.retry_document_impact(env.db, started.version_id, env.user(4))


async def _set_judged(env, analysis_id, *, affected=True, change_nos=(1,)):
    """워커가 team 20을 판정해 둔 상태 (impact + impact_log.judge.teams)."""
    await _set_impact(
        env, analysis_id, summary=["요약"], summaryReady=True, teamsReady=True, placeholder=False,
        impactTeams=[{"name": "team 20", "checked": affected, "confidence": "보통", "reason": "주문 API 영향"}],
    )
    key = workflow_state.analysis_key(analysis_id)
    record = json.loads(await env.redis.get(key))
    record["impact_log"] = {"judge": {
        "model": "gpt-test", "prompt_version": "judge_v1", "prompt_hash": "abcd1234",
        "judged_at": "2026-12-17T01:00:00+00:00", "change_locations": {"1": "4장 3번째 문단"},
        "teams": [{"team_id": 20, "affected": affected, "confidence": "보통", "reason": "주문 API 영향",
                   "evidence": {"change_nos": list(change_nos), "shared_entities": ["IF-008"], "reference_path": []},
                   "source": "llm"}],
    }}
    await env.redis.set(key, json.dumps(record, ensure_ascii=False))


def impact_rows(env, version_id):
    return env.session.scalars(
        select(VersionTeamImpact).where(VersionTeamImpact.version_id == version_id)
        .order_by(VersionTeamImpact.impact_id)
    ).all()


@pytest.mark.asyncio
async def test_approval_request_records_ai_judgment_and_submitter_choice(env):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_judged(env, started.version_id, affected=True)

    # AI는 team 20 '있음'인데 제출자가 뺐다 → 제외 기록
    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=[], excludeReason="이번엔 문구만 바뀜", summaryOverride=""), env.user(3),
    )
    [row] = impact_rows(env, response.version_id)
    assert (row.project_team_id, row.ai_affected, row.ai_confidence, row.final_affected) == (20, YN.Y, "보통", YN.N)
    assert row.decided_by == 103 and row.decided_at is not None
    assert row.exclude_reason == "이번엔 문구만 바뀜"
    assert (row.ai_model, row.ai_prompt_version, row.ai_prompt_hash, row.ai_source) == (
        "gpt-test", "judge_v1", "abcd1234", "llm",
    )
    assert row.ai_evidence["shared_entities"] == ["IF-008"]
    assert row.ai_evidence["change_locations"] == {"1": "4장 3번째 문단"}
    # 과거 기록용 변경 문장: 근거 1번 행 ("위치 항목: 바뀐 뒤 글")
    assert row.ai_evidence["change_text"] == "1 본문: Updated document content"


@pytest.mark.asyncio
async def test_failed_or_minor_judgment_records_no_impact_rows(env):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_impact(env, started.version_id, **FAILED_IMPACT)
    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=["team 20"], excludeReason="", summaryOverride=""), env.user(3),
    )
    assert impact_rows(env, response.version_id) == []  # 비교할 AI 제안이 없다


@pytest.mark.asyncio
async def test_approver_changes_impact_teams_before_approval(env, monkeypatch):
    sender = AsyncMock(return_value=1)
    monkeypatch.setattr(notification_service.manager, "send_to_user", sender)
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_judged(env, started.version_id, affected=True)
    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=[], excludeReason="", summaryOverride=""), env.user(3),
    )

    # 제출자·다른 사람은 못 바꾼다 (지정 승인권자만)
    for user_id in (3, 4):
        with pytest.raises(ForbiddenError):
            await service.update_approval_impact_teams(
                env.db, response.approval_id, ImpactTeamsUpdateRequest(teams=["team 20"]), env.user(user_id),
            )
    with pytest.raises(AppError):
        await service.update_approval_impact_teams(
            env.db, response.approval_id, ImpactTeamsUpdateRequest(teams=["없는 팀"]), env.user(2),
        )

    # 승인 전에도 승인권자 화면은 제출자가 고른 대상을 본다 (지금은 없음)
    detail = await service.get_version_analysis(env.db, response.version_id, env.user(2))
    assert detail.impact_target_teams == [] and detail.impact_teams == []

    changed = await service.update_approval_impact_teams(
        env.db, response.approval_id, ImpactTeamsUpdateRequest(teams=["team 20"]), env.user(2),
    )
    assert (changed.added, changed.removed) == (["team 20"], [])
    detail = await service.get_version_analysis(env.db, response.version_id, env.user(2))
    assert detail.impact_target_teams == ["team 20"]
    # 제출자의 선택(제외)은 남기고, 승인권자의 추가를 새 줄로 쌓는다
    submitter_row, approver_row = impact_rows(env, response.version_id)
    assert (submitter_row.final_affected, submitter_row.decided_by) == (YN.N, 103)
    assert (approver_row.final_affected, approver_row.decided_by) == (YN.Y, 102)
    assert approver_row.ai_affected == YN.Y and approver_row.ai_model == "gpt-test"

    # 승인하면 바뀐 대상(team 20 = user 4)에게 알림이 간다
    sender.reset_mock()
    await service.approve_document(env.db, response.approval_id, env.user(2))
    recipients = {call.args[0] for call in sender.call_args_list
                  if (call.args[1].get("data") or {}).get("type") == NotificationType.DOCUMENT_CHANGE.value}
    assert recipients == {4}

    # 승인 뒤에는 바꿀 수 없다
    with pytest.raises(ConflictError):
        await service.update_approval_impact_teams(
            env.db, response.approval_id, ImpactTeamsUpdateRequest(teams=[]), env.user(2),
        )


@pytest.mark.asyncio
async def test_minor_change_does_not_wait_for_impact(env):
    # 경미한 변경은 팀·요약을 쓰지 않으므로 판정 상태와 관계없이 바로 반영된다
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await mark_minor(env, started.version_id)
    await _set_impact(env, started.version_id, placeholder=True)

    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    assert response.approval_mode == "MINOR"


@pytest.mark.asyncio
async def test_change_text_falls_back_to_first_row_and_is_cut(env):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    key = workflow_state.analysis_key(started.version_id)
    record = json.loads(await env.redis.get(key))
    record["result"]["changes"] = [
        {"유형": "수정", "위치": "0", "항목": "", "이전 값": "", "이후 값": "노이즈", "노이즈": True},
        {"유형": "추가", "위치": "4. 배송", "항목": "", "이전 값": "", "이후 값": "가" * 300},
    ]
    await env.redis.set(key, json.dumps(record, ensure_ascii=False))
    # AI가 '없음'이라 근거 번호가 없다 → 사람이 추가한 기록에 쓸 문장은 첫 변경 행 (노이즈 행은 번호에서 빠진다)
    await _set_judged(env, started.version_id, affected=False, change_nos=())

    response = await service.request_document_approval(
        env.db, started.version_id,
        ApprovalRequest(teams=["team 20"], excludeReason="", summaryOverride=""), env.user(3),
    )
    [row] = impact_rows(env, response.version_id)
    assert (row.ai_affected, row.final_affected) == (YN.N, YN.Y)
    assert row.ai_evidence["change_text"] == ("4. 배송: " + "가" * 300)[:200]


@pytest.mark.asyncio
async def test_past_impacts_are_approved_disagreements_from_latest_row(env):
    from app.documents import repository as doc_repo

    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_judged(env, started.version_id, affected=True)
    # 제출자가 AI '있음'인 team 20을 뺐다 → 승인 전에는 과거 기록이 아니다
    response = await service.request_document_approval(
        env.db, started.version_id, ApprovalRequest(teams=[], excludeReason="범위 밖", summaryOverride=""), env.user(3),
    )
    assert await doc_repo.list_past_team_impacts(env.db, 1, {20}) == []

    await service.approve_document(env.db, response.approval_id, env.user(2))
    [(impact, name, submitter)] = await doc_repo.list_past_team_impacts(env.db, 1, {20})
    assert (impact.ai_affected, impact.final_affected, impact.decided_by, submitter) == (YN.Y, YN.N, 103, 103)
    assert name == env.session.get(DocumentVersion, response.version_id).name
    # 다른 프로젝트·다른 팀은 보지 않는다
    assert await doc_repo.list_past_team_impacts(env.db, 2, {20}) == []
    assert await doc_repo.list_past_team_impacts(env.db, 1, {10}) == []


@pytest.mark.asyncio
async def test_alert_history_reaches_impact_input_from_the_day_after_approval(env):
    from datetime import timedelta

    from app.documents import repository as doc_repo
    from app.documents.analysis_service import _impact_input

    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_judged(env, started.version_id, affected=True)
    response = await service.request_document_approval(
        env.db, started.version_id, ApprovalRequest(teams=[], excludeReason="범위 밖", summaryOverride=""), env.user(3),
    )
    assert await doc_repo.list_alert_history(env.db, 1) == []   # 승인 전은 확정이 아니다

    await service.approve_document(env.db, response.approval_id, env.user(2))
    [(version, approval, alerted)] = await doc_repo.list_alert_history(env.db, 1)
    assert version.version_id == response.version_id and alerted == {20: False}   # 사람이 확정한 값 (AI는 '있음')
    assert await doc_repo.list_alert_history(env.db, 2) == []

    async def history():
        info = await _impact_input(env.db, project_id=1, owner_team_id=10, document_id=None, document_name="새 문서",
                                   team_private=False, company_id=1)
        return info["alert_history"]

    assert await history() == []   # 오늘 승인된 것은 못 본 것으로 본다
    approval.decided_at -= timedelta(days=2)
    await env.db.flush()
    [item] = await history()
    assert (item["document"], item["days_ago"], item["alerted"], item["owner_team_id"]) == (version.name, 2, {20: False}, 10)
    assert item["rows"] == version.analysis_changes and item["rows"]


@pytest.mark.asyncio
async def test_approver_correction_back_to_ai_leaves_no_past_impact(env):
    from app.documents import repository as doc_repo

    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await _set_judged(env, started.version_id, affected=True)
    response = await service.request_document_approval(
        env.db, started.version_id, ApprovalRequest(teams=[], excludeReason="", summaryOverride=""), env.user(3),
    )
    # 승인권자가 AI 제안대로 되돌리면 최신 줄은 AI와 같다 → 추가·제외 기록이 아니다
    await service.update_approval_impact_teams(
        env.db, response.approval_id, ImpactTeamsUpdateRequest(teams=["team 20"]), env.user(2),
    )
    await service.approve_document(env.db, response.approval_id, env.user(2))
    assert await doc_repo.list_past_team_impacts(env.db, 1, {20}) == []


@pytest.mark.asyncio
async def test_approval_retries_after_copy_without_losing_temp(env):
    started = await analyzed(env, 3, 102, 10)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    source = started.file_path
    target = source.replace('/temp/', '/head/', 1)
    # 시뮬레이션: 복사 완료 직후 프로세스 종료, DB에는 아직 temp 경로가 남아 있다.
    env.storage.copy(source, target)
    assert env.storage.exists(source) and env.storage.exists(target)
    approved = await service.approve_document(env.db, response.approval_id, env.user(2))
    assert approved.status == ApprovalStatus.APPROVED
    assert env.storage.exists(target) and not env.storage.exists(source)
    assert (await service.get_version_analysis(env.db, response.version_id, env.user(2))).embedding_status == "PENDING"


@pytest.mark.asyncio
async def test_approval_rechecks_original_hash_after_request(env):
    started = await analyzed(env, 3, 102, 10)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    env.storage.delete(started.file_path)
    env.storage.save(started.file_path, io.BytesIO(b"tampered after submission"))
    with pytest.raises(ConflictError, match="원본이 다릅니다"):
        await service.approve_document(env.db, response.approval_id, env.user(2))
    assert env.session.get(DocumentApproval, response.approval_id).status == ApprovalStatus.PENDING


@pytest.mark.asyncio
async def test_old_minor_result_requires_fresh_analysis(env):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await mark_minor(env, started.version_id)
    record = json.loads(await env.redis.get(workflow_state.analysis_key(started.version_id)))
    record.pop("minor_policy_version")
    await workflow_state.save_analysis(started.version_id, record)
    with pytest.raises(ConflictError, match="다시 분석"):
        await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))


@pytest.mark.asyncio
async def test_approved_history_remains_embedding_eligible_before_first_index(env):
    from app.worker.tasks.embedding import _eligible_version

    document = existing_document(env)
    previous = document.head_version_id
    started = await analyzed(env, 2, 102, 10, document)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(2))
    query = select(DocumentVersion.version_id).join(Document, DocumentVersion.document_id == Document.document_id).where(_eligible_version())
    assert set(env.session.scalars(query)) == {previous, response.version_id}
    document.is_deleted = YN.Y
    env.session.flush()
    assert not list(env.session.scalars(query))


@pytest.mark.asyncio
async def test_approval_does_not_overwrite_or_register_unrelated_head_copy(env):
    started = await analyzed(env, 3, 102, 10)
    response = await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))
    target = started.file_path.replace('/temp/', '/head/', 1)
    env.storage.save(target, io.BytesIO(b"unrelated file"))
    with pytest.raises(ConflictError, match="원본이 다릅니다"):
        await service.approve_document(env.db, response.approval_id, env.user(2))
    assert env.storage.exists(started.file_path)
    assert await env.redis.hget(approval_state.PROMOTION_REGISTRY, target) is None
    with env.storage.open(target) as path:
        assert path.read_bytes() == b"unrelated file"


@pytest.mark.asyncio
async def test_enqueue_failure_does_not_overwrite_started_analysis(env, monkeypatch):
    monkeypatch.setattr(analysis_service, "_run_document_analysis", env.unconnected_analysis)

    async def broker_response_lost(name, *args):
        if name == service.ANALYZE_TASK:
            key = workflow_state.analysis_key(args[0])
            record = json.loads(await env.redis.get(key))
            record["result"]["status"] = "RUNNING"
            await env.redis.set(key, json.dumps(record), keepttl=True)
            return False
        return True

    monkeypatch.setattr(workflow_state, "send_task", broker_response_lost)
    started = await analyzed(env, 3, 102, 10)
    assert started.status == "RUNNING"
    assert json.loads(await env.redis.get(workflow_state.analysis_key(started.version_id)))["result"]["status"] == "RUNNING"


def test_embedding_status_does_not_change_legacy_snapshot_availability():
    from app.core.document_workflow import with_embedding_status

    assert version_service.has_analysis_snapshot(with_embedding_status({}, "READY"))
    assert not version_service.has_analysis_snapshot(with_embedding_status(None, "READY"))


@pytest.mark.asyncio
async def test_stale_general_analysis_requires_fresh_analysis(env):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    record = json.loads(await env.redis.get(workflow_state.analysis_key(started.version_id)))
    record["minor_policy_version"] = submission_service.MINOR_POLICY_VERSION - 1
    await workflow_state.save_analysis(started.version_id, record)
    with pytest.raises(ConflictError, match="다시 분석"):
        await service.request_document_approval(env.db, started.version_id, BODY, env.user(3))


@pytest.mark.asyncio
async def test_past_impacts_with_all_outcomes_keep_agreements_and_change_ids(env):
    # 판정기 수정 3: AI '있음'을 사람이 그대로 둔 줄도 기록이고, 승인 요청 때 바뀐 행의 ID가 같이 남는다
    from app.documents import repository as doc_repo

    started = await analyzed(env, 3, 102, 10, existing_document(env))
    key = workflow_state.analysis_key(started.version_id)
    record = json.loads(await env.redis.get(key))
    record["result"]["changes"] = [{"유형": "수정", "위치": "4. 배송 > SFR-101", "항목": "기준", "이전 값": "5만", "이후 값": "IF-021 7만"}]
    await env.redis.set(key, json.dumps(record, ensure_ascii=False))
    await _set_judged(env, started.version_id, affected=True)
    response = await service.request_document_approval(
        env.db, started.version_id, ApprovalRequest(teams=["team 20"], excludeReason="", summaryOverride=""), env.user(3),
    )
    await service.approve_document(env.db, response.approval_id, env.user(2))

    assert await doc_repo.list_past_team_impacts(env.db, 1, {20}) == []   # v_final: 고친 것만
    [(impact, _, _)] = await doc_repo.list_past_team_impacts(env.db, 1, {20}, all_outcomes=True)
    assert (impact.ai_affected, impact.final_affected) == (YN.Y, YN.Y)
    assert impact.ai_evidence["change_ids"] == ["IF-021", "SFR-101"]
