"""감사 로그: 문서 API에 붙인 @audited 기록과 조회 API."""

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_submission_approval import BODY, analyzed, existing_document, mark_minor
from test_submission_approval import env as submission_env

from app.audit import service as audit_service
from app.audit.models import AuditLog
from app.audit.router import document_router as audit_document_router
from app.audit.router import router as audit_router
from app.auth.dependencies import get_current_user
from app.core.enums import ApprovalMode, AuditAction, AuditChannel, DocumentGrade
from app.core.exceptions import AppError, app_error_handler
from app.db.session import get_db
from app.documents.models import DocumentVersion
from app.documents.router import router as documents_router
from app.projects.models import ProjectMemberRole

env = submission_env


@pytest.fixture
def client(env):
    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(documents_router, prefix="/api/v1")
    app.include_router(audit_router, prefix="/api/v1")
    app.include_router(audit_document_router, prefix="/api/v1")

    async def override_db():
        yield env.db

    actor = {"user_id": 3}
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: env.user(actor["user_id"])
    with TestClient(app) as test_client:
        test_client.actor = actor
        yield test_client


def logs(env):
    return list(env.session.scalars(select(AuditLog).order_by(AuditLog.audit_log_id)))


def submit(client, analysis_id, user_id):
    client.actor["user_id"] = user_id
    response = client.post(
        f"/api/v1/documents/approval-request/{analysis_id}", json=BODY.model_dump()
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_normal_flow_records_upload_approve_view_download(env, client):
    document = existing_document(env)
    started = await analyzed(env, 3, 102, 10, document)
    submitted = submit(client, started.version_id, 3)

    client.actor["user_id"] = 2
    approved = client.post(
        "/api/v1/documents/approve-document", json={"approval_id": submitted["approval_id"]}
    )
    assert approved.status_code == 200, approved.text

    client.actor["user_id"] = 3
    for _ in range(2):  # 같은 사람·버전은 10분 안에 한 번만
        viewed = client.get(f"/api/v1/documents/document-version/{submitted['version_id']}")
        assert viewed.status_code == 200, viewed.text
    downloaded = client.get(
        "/api/v1/documents/download-document", params={"version_id": submitted["version_id"]}
    )
    assert downloaded.status_code == 200
    # 실패한 요청은 남기지 않는다 (다른 회사 사용자)
    client.actor["user_id"] = 7
    assert client.get(
        "/api/v1/documents/download-document", params={"version_id": submitted["version_id"]}
    ).status_code == 404

    rows = logs(env)
    assert [(r.action, r.actor_user_id, r.actor_role) for r in rows] == [
        (AuditAction.UPLOAD, 3, ProjectMemberRole.MEMBER),
        (AuditAction.APPROVE, 2, ProjectMemberRole.PL),
        (AuditAction.VIEW, 3, ProjectMemberRole.MEMBER),
        (AuditAction.DOWNLOAD, 3, ProjectMemberRole.MEMBER),
    ]
    upload, approve, view, download = rows
    assert all(
        (r.company_id, r.project_id, r.document_id, r.version_id, r.target_name, r.channel)
        == (1, 1, document.document_id, submitted["version_id"], "plan.txt", AuditChannel.WEB)
        for r in rows
    )
    assert upload.actor_name == "user 3"
    assert upload.detail == {
        "approval_id": submitted["approval_id"],
        "approval_mode": "NORMAL",
        "base_version_number": 1,
        "approver_name": "user 2",
        "filename": "plan.txt",
        "file_size": len(b"Updated document content\n"),
    }
    assert approve.detail == {
        "approval_id": submitted["approval_id"], "approval_mode": "NORMAL", "version_number": 2,
    }
    assert view.detail == {"version_number": 2}
    assert download.detail["filename"] == "plan.txt"


@pytest.mark.asyncio
async def test_pending_version_view_is_not_recorded(env, client):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    submitted = submit(client, started.version_id, 3)
    client.actor["user_id"] = 2
    assert client.get(
        f"/api/v1/documents/document-version/{submitted['version_id']}"
    ).status_code == 200
    assert [r.action for r in logs(env)] == [AuditAction.UPLOAD]


@pytest.mark.asyncio
async def test_reject_keeps_reason_and_version_after_file_is_removed(env, client):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    submitted = submit(client, started.version_id, 3)
    client.actor["user_id"] = 2
    rejected = client.post(
        "/api/v1/documents/reject-document",
        json={"approval_id": submitted["approval_id"], "reject_reason": "FR-012 누락"},
    )
    assert rejected.status_code == 200, rejected.text
    reject = logs(env)[-1]
    assert (reject.action, reject.version_id, reject.target_name) == (
        AuditAction.REJECT, submitted["version_id"], "plan.txt",
    )
    assert reject.detail == {"approval_id": submitted["approval_id"], "reject_reason": "FR-012 누락"}


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id,role", [(1, ProjectMemberRole.PM), (2, ProjectMemberRole.PL)])
async def test_head_delete_records_actor_and_version_once(env, client, user_id, role):
    document = existing_document(env)
    url = f"/api/v1/documents/{document.document_id}"
    version_id = document.head_version_id

    for unauthorized_user in (3, 4, 5, 7):
        client.actor["user_id"] = unauthorized_user
        assert client.delete(url).status_code in (403, 404)
    assert logs(env) == []

    client.actor["user_id"] = user_id
    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 404
    rows = logs(env)
    assert len(rows) == 1
    deleted = rows[0]
    assert (deleted.action, deleted.actor_user_id, deleted.actor_role) == (AuditAction.DELETE, user_id, role)
    assert (deleted.document_id, deleted.version_id, deleted.target_name) == (
        document.document_id, version_id, "original.txt",
    )
    assert deleted.detail == {"version_number": 1, "deletion_mode": "SOFT"}
    assert deleted.created_at is not None

    audit_url = "/api/v1/projects/1/audit-logs"
    items = client.get(audit_url, params={"category": "SUBMISSION"}).json()
    assert len(items) == 1
    assert (items[0]["actor"], items[0]["action"], items[0]["target"]) == (
        f"user {user_id}", "삭제", "original.txt v1",
    )
    assert items[0]["detail"] == f"{role.value} 권한으로 논리 삭제 · 원본 파일 30일 보존 후 영구 삭제 대상"
    assert client.get(audit_url).json() == items
    assert client.get(audit_url, params={"category": "ACCESS"}).json() == []


@pytest.mark.asyncio
async def test_self_approval_records_upload_and_approve_once(env, client):
    started = await analyzed(env, 2, 102, 10)
    first = submit(client, started.version_id, 2)
    assert first["approval_mode"] == "SELF"
    submit(client, started.version_id, 2)  # 재시도는 같은 응답 → 중복 기록 없음
    rows = logs(env)
    assert [(r.action, r.detail["approval_mode"]) for r in rows] == [
        (AuditAction.UPLOAD, "SELF"), (AuditAction.APPROVE, "SELF"),
    ]
    assert "base_version_number" not in rows[0].detail  # 새 문서 (None은 저장하지 않음)
    assert "approver_name" not in rows[0].detail
    assert rows[1].detail["version_number"] == 1


@pytest.mark.asyncio
async def test_skip_policy_records_upload_and_approve(env, client):
    document = existing_document(env, skip=True)
    started = await analyzed(env, 3, 102, 10, document)
    assert submit(client, started.version_id, 3)["approval_mode"] == "SKIP"
    assert [(r.action, r.detail["approval_mode"]) for r in logs(env)] == [
        (AuditAction.UPLOAD, "SKIP"), (AuditAction.APPROVE, "SKIP"),
    ]


@pytest.mark.asyncio
async def test_minor_change_records_upload_only(env, client):
    started = await analyzed(env, 3, 102, 10, existing_document(env))
    await mark_minor(env, started.version_id)
    assert submit(client, started.version_id, 3)["approval_mode"] == "MINOR"
    assert [(r.action, r.detail["approval_mode"]) for r in logs(env)] == [
        (AuditAction.UPLOAD, "MINOR"),
    ]


@pytest.mark.asyncio
async def test_changing_approver_to_self_records_self_approval(env, client):
    started = await analyzed(env, 2, 101, 10)  # PL이 PM에게 요청했다가
    submitted = submit(client, started.version_id, 2)
    changed = client.patch(
        f"/api/v1/documents/approval-request/{submitted['approval_id']}", json={"user_id": 2}
    )
    assert changed.status_code == 200, changed.text
    assert [(r.action, r.actor_user_id, r.detail["approval_mode"]) for r in logs(env)] == [
        (AuditAction.UPLOAD, 2, "NORMAL"), (AuditAction.APPROVE, 2, "SELF"),
    ]


@pytest.mark.asyncio
async def test_list_api_permission_filter_and_cursor(env, client):
    document = existing_document(env)
    first = submit(client, (await analyzed(env, 3, 102, 10, document)).version_id, 3)
    client.actor["user_id"] = 2
    client.post("/api/v1/documents/approve-document", json={"approval_id": first["approval_id"]})
    client.get(f"/api/v1/documents/document-version/{first['version_id']}")
    second = submit(client, (await analyzed(env, 3, 102, 10, document)).version_id, 3)
    client.actor["user_id"] = 2
    client.post(
        "/api/v1/documents/reject-document",
        json={"approval_id": second["approval_id"], "reject_reason": "형식 오류"},
    )

    client.actor["user_id"] = 3  # MEMBER는 볼 수 없다
    assert client.get("/api/v1/projects/1/audit-logs").status_code == 403
    client.actor["user_id"] = 5  # 다른 프로젝트 PM
    assert client.get("/api/v1/projects/1/audit-logs").status_code == 404

    client.actor["user_id"] = 2
    items = client.get("/api/v1/projects/1/audit-logs").json()
    assert [i["action"] for i in items] == ["반려", "업로드", "열람", "승인", "업로드"]
    assert items[0] == {
        "id": items[0]["id"], "at": items[0]["at"], "actor": "user 2", "category": "SUBMISSION",
        "action": "반려", "target": "plan.txt", "detail": "사유: 형식 오류", "flag": None,
        "channel": "WEB", "ai": None,
    }
    assert items[1]["target"] == "plan.txt (v2 기준)"
    assert items[2]["target"] == "plan.txt v2"
    assert items[3]["target"] == "plan.txt v2"
    assert items[4]["target"] == "plan.txt (v1 기준)"
    assert items[4]["detail"].startswith("승인권자 user 2 지정")

    access = client.get("/api/v1/projects/1/audit-logs", params={"category": "ACCESS"}).json()
    assert [i["action"] for i in access] == ["열람"]
    found = client.get("/api/v1/projects/1/audit-logs", params={"q": "형식"}).json()
    assert [i["action"] for i in found] == ["반려"]
    page = client.get(
        "/api/v1/projects/1/audit-logs", params={"before_id": items[0]["id"], "limit": 1}
    ).json()
    assert [i["action"] for i in page] == ["업로드"]


@pytest.mark.asyncio
async def test_document_history_lists_view_and_download_of_that_document(env, client):
    document = existing_document(env)
    submitted = submit(client, (await analyzed(env, 3, 102, 10, document)).version_id, 3)
    client.actor["user_id"] = 2
    client.post("/api/v1/documents/approve-document", json={"approval_id": submitted["approval_id"]})
    head = submitted["version_id"]
    other = make_log(AuditAction.VIEW)  # 다른 문서 기록은 빠진다
    other.audit_log_id, other.document_id = None, document.document_id + 1
    env.session.add(other)
    env.session.commit()

    client.actor["user_id"] = 4  # 다른 팀 PL: 승인된 프로젝트 내부 문서는 볼 수 있다
    assert client.get(f"/api/v1/documents/document-version/{head}").status_code == 200
    downloaded = client.get("/api/v1/documents/download-document", params={"version_id": head})
    assert downloaded.status_code == 200

    url = f"/api/v1/documents/{document.document_id}/history"
    items = client.get(url).json()  # 업로드·승인은 빠진다
    assert [(i["action"], i["actor"], i["version_number"]) for i in items] == [
        ("DOWNLOAD", "user 4", 2), ("VIEW", "user 4", 2),
    ]
    assert items[0] == {
        "id": items[0]["id"], "at": items[0]["at"], "actor": "user 4", "action": "DOWNLOAD",
        "version_id": head, "version_number": 2, "file": items[0]["file"], "channel": "WEB",
    }
    assert items[0]["file"].startswith("plan.txt (")
    assert items[1]["file"] is None
    assert [i["action"] for i in client.get(url, params={"action": "VIEW"}).json()] == ["VIEW"]
    page = client.get(url, params={"before_id": items[0]["id"], "limit": 1}).json()
    assert [i["action"] for i in page] == ["VIEW"]

    for user_id in (5, 7):  # 다른 프로젝트·다른 회사
        client.actor["user_id"] = user_id
        assert client.get(url).status_code == 404
    client.actor["user_id"] = 4
    assert client.get("/api/v1/documents/999/history").status_code == 404
    env.session.get(DocumentVersion, head).document_grade = DocumentGrade.TEAM_PRIVATE
    env.session.commit()
    assert client.get(url).status_code == 403  # 팀 내부 문서는 다른 팀이 못 본다


def make_log(action, **detail):
    return AuditLog(
        audit_log_id=1, company_id=1, project_id=1, actor_user_id=1, actor_name="김민준",
        actor_role=ProjectMemberRole.PM, action=action, channel=AuditChannel.WEB,
        document_id=1, version_id=1, target_name="기능 목록", detail=detail,
        created_at=datetime(2026, 12, 15, tzinfo=UTC),
    )


def test_audit_action_filters_all_six_tabs_with_search_and_cursor(env, client):
    # 각 행위가 섞인 기록에서 필터가 페이지 크기보다 먼저 적용되어야 한다.
    for action in AuditAction:
        for name in ("기능 목록", "기능 명세서"):
            log = make_log(action, version_number=1)
            log.audit_log_id = None
            log.target_name = name
            env.session.add(log)
    env.session.commit()

    client.actor["user_id"] = 1
    url = "/api/v1/projects/1/audit-logs"
    labels = {
        AuditAction.UPLOAD: "업로드", AuditAction.APPROVE: "승인",
        AuditAction.REJECT: "반려", AuditAction.DELETE: "삭제",
        AuditAction.VIEW: "열람", AuditAction.DOWNLOAD: "다운로드",
    }
    assert len(client.get(url).json()) == 12
    for action, label in labels.items():
        params = {"action": action.value, "limit": 1}
        page = client.get(url, params=params).json()
        assert [row["action"] for row in page] == [label]
        assert "기능 명세서" in page[0]["target"]
        next_page = client.get(url, params={**params, "before_id": page[0]["id"]}).json()
        assert [row["action"] for row in next_page] == [label]
        assert "기능 목록" in next_page[0]["target"]
        found = client.get(url, params={"action": action.value, "q": "목록"}).json()
        assert [row["action"] for row in found] == [label]
        assert "기능 목록" in found[0]["target"]

    assert client.get(url, params={"category": "ACCESS", "action": "DELETE"}).json() == []
    assert len(client.get(url, params={"category": "SUBMISSION", "action": "DELETE"}).json()) == 2
    assert client.get(url, params={"action": "INVALID"}).status_code == 422
    client.actor["user_id"] = 3
    assert client.get(url, params={"action": "DELETE"}).status_code == 403


@pytest.mark.parametrize(
    "log,target,detail,flag",
    [
        (make_log(AuditAction.APPROVE, approval_mode="SELF", version_number=5),
         "기능 목록 v5", "본인 제출 문서", "자기 승인"),
        (make_log(AuditAction.APPROVE, approval_mode="SKIP", version_number=5, overwrite_count=2),
         "기능 목록 v5", "승인 생략 문서 · 덮어쓰기 경고(사라진 문단 2곳)를 확인하고 반영",
         "승인 없는 덮어쓰기"),
        (make_log(AuditAction.APPROVE, approval_mode="SKIP", version_number=5),
         "기능 목록 v5", "승인 생략 문서", None),
        (make_log(AuditAction.UPLOAD, approval_mode="MINOR", filename="a.docx", file_size=1234),
         "기능 목록 (새 문서)", "경미한 변경으로 자동 반영 · a.docx (1,234 B)", None),
        (make_log(AuditAction.DOWNLOAD, version_number=3, filename="a.docx"),
         "기능 목록 v3", "a.docx", None),
    ],
)
def test_to_item_texts_and_flags(log, target, detail, flag):
    item = audit_service.to_item(log)
    assert (item.target, item.detail, item.flag) == (target, detail, flag)


def test_search_finds_every_text_shown_on_screen(env, client):
    """화면에 보이는 문구(대상·상세·배지·행위)로 검색하면 그 기록이 나와야 한다."""
    env.session.add_all(samples := [
        make_log(AuditAction.UPLOAD, approval_mode="SELF"),
        make_log(AuditAction.UPLOAD, approval_mode="SKIP", base_version_number=4),
        make_log(AuditAction.UPLOAD, approval_mode="MINOR", base_version_number=4),
        make_log(AuditAction.UPLOAD, approval_mode="NORMAL", approver_name="최유진", filename="a.docx"),
        make_log(AuditAction.APPROVE, approval_mode="NORMAL", version_number=5),
        make_log(AuditAction.APPROVE, approval_mode="SELF", version_number=5),
        make_log(AuditAction.APPROVE, approval_mode="SKIP", version_number=5, overwrite_count=2),
        make_log(AuditAction.REJECT, approval_mode="NORMAL", reject_reason="형식 오류"),
        make_log(AuditAction.DELETE, version_number=5),
        make_log(AuditAction.VIEW, version_number=5),
        make_log(AuditAction.DOWNLOAD, version_number=5, filename="a.docx"),
    ])
    for index, log in enumerate(samples, 1):
        log.audit_log_id = index
    samples[-1].channel = next(c for c in AuditChannel if c != AuditChannel.WEB)
    env.session.commit()
    client.actor["user_id"] = 1

    def search(keyword):
        rows = client.get("/api/v1/projects/1/audit-logs", params={"q": keyword}).json()
        return {int(row["id"]) for row in rows}

    for log in samples:
        item = audit_service.to_item(log)
        for text in filter(None, [item.target, item.action, item.flag, *item.detail.split(" · ")]):
            assert log.audit_log_id in search(text), text

    assert search("승인 생략") == {2, 7}
    assert search("자기 승인") == {1, 6}
    assert search("승인 없는 덮어쓰기") == {7}
    assert search("없는 문구") == set()


def test_mode_values_match_approval_mode():
    assert set(audit_service.UPLOAD_MODE_TEXT) <= {m.value for m in ApprovalMode}
