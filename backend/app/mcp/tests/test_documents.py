"""실제 MCP → 전송 URL → 기존 문서 서비스 → 저장소를 검증한다."""

import io
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fakeredis.aioredis import FakeRedis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import JSON, func, select, text, update

from app.core.enums import YN, ApprovalStatus, DocumentGrade
from app.db.base import Base
from app.documents import service
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.mcp import transfers
from app.mcp.tests.test_server import rpc
from app.mcp_tokens.models import MCPPersonalToken
from app.organizations.models import User
from app.projects.models import Project, ProjectMember, ProjectMemberRole, ProjectTeam
from app.storage.local import LocalStorage


def call(connection, name, **arguments):
    response = rpc(connection, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200
    return response.json()["result"]


@pytest.fixture(params=["local", "s3"])
def files(connection, monkeypatch, tmp_path, request):
    db = connection.database
    monkeypatch.setattr(ProjectTeam.__table__.c.keywords, "type", JSON())
    for index in ProjectMember.__table__.indexes:
        if index.name == "uq_project_member_pm":
            monkeypatch.setitem(
                index.dialect_options["sqlite"], "where", text("role = 'PM'")
            )
    Base.metadata.create_all(
        db.engine,
        tables=[
            Project.__table__,
            ProjectTeam.__table__,
            ProjectMember.__table__,
            Document.__table__,
            DocumentVersion.__table__,
            DocumentApproval.__table__,
        ],
    )
    db.session.add_all(
        [
            Project(project_id=10, company_id=3, name="my project"),
            Project(project_id=20, company_id=4, name="foreign project"),
        ]
    )
    db.session.flush()
    db.session.add_all(
        [
            ProjectTeam(project_team_id=11, project_id=10, name="team 1"),
            ProjectTeam(project_team_id=12, project_id=10, name="team 2"),
        ]
    )
    db.session.flush()
    db.session.add_all(
        [
            ProjectMember(
                project_member_id=71,
                project_id=10,
                user_id=7,
                project_team_id=11,
                role=ProjectMemberRole.MEMBER,
            ),
            ProjectMember(
                project_member_id=81,
                project_id=10,
                user_id=8,
                project_team_id=12,
                role=ProjectMemberRole.PL,
            ),
        ]
    )
    db.session.flush()
    document = Document(project_id=10)
    db.session.add(document)
    db.session.flush()
    version = DocumentVersion(
        document_id=document.document_id,
        project_team_id=12,
        upload_user=81,
        version_number=1,
        name="요구사항.txt",
        s3_path="company_3/head/document.txt",
        document_grade=DocumentGrade.PROJECT_PRIVATE,
    )
    db.session.add(version)
    db.session.flush()
    db.session.add(
        DocumentApproval(
            version_id=version.version_id,
            from_user_id=81,
            to_user_id=71,
            status=ApprovalStatus.APPROVED,
            decided_at=datetime.now(UTC),
        )
    )
    document.head_version_id = version.version_id
    db.session.commit()
    storage = LocalStorage(tmp_path)
    if request.param == "s3":
        monkeypatch.syspath_prepend(
            str(Path(__file__).resolve().parents[3] / "tests" / "unit")
        )
        from storage_fakes import FakeS3Client

        from app.storage.s3 import S3Storage

        storage = S3Storage(
            "test-bucket", client=FakeS3Client(), kms_key_id="", require_versioning=True
        )
    storage.save(version.s3_path, io.BytesIO(b"Original document\n"))
    monkeypatch.setattr(service, "get_storage", lambda: storage)
    monkeypatch.setattr(service.settings, "STORAGE_BACKEND", request.param)
    monkeypatch.setattr(service.settings, "CLAMAV_ENABLED", False)
    monkeypatch.setattr(service, "_send_task", AsyncMock(return_value=True))
    redis = FakeRedis(decode_responses=True)
    monkeypatch.setattr(service, "redis_client", redis)
    monkeypatch.setattr(transfers, "redis_client", redis)
    connection.token, connection.token_id = db.issue_token(
        scopes=[
            "mcp:connect",
            "documents:read",
            "documents:upload",
        ]
    )
    yield SimpleNamespace(
        connection=connection,
        redis=redis,
        storage=storage,
        version_id=version.version_id,
        portal=connection.client.portal,
    )
    connection.client.portal.call(redis.aclose)


def prepare(files):
    result = call(files.connection, "prepare_document_upload", project_id=10)
    assert not result.get("isError")
    assert result["structuredContent"]["upload_url"].startswith(
        "http://127.0.0.1:8000/mcp/files/uploads/"
    )
    assert (
        result["structuredContent"]["upload_page_url"]
        == result["structuredContent"]["upload_url"]
    )
    return result["structuredContent"]


def download_link(files):
    result = call(files.connection, "download_document", version_id=files.version_id)
    assert not result.get("isError")
    link = result["structuredContent"]["download_url"]
    assert link.startswith("http://127.0.0.1:8000/mcp/files/downloads/")
    assert result["content"][1]["type"] == "resource_link"
    assert result["content"][1]["uri"] == link
    return link


def test_mcp_upload_saves_original_and_owned_metadata(files):
    connection = files.connection
    prepared = prepare(files)
    assert prepared["status"] == "awaiting_upload"
    assert prepared["authorization_required"] is False
    assert files.storage.exists("company_3/head/document.txt")
    response = connection.client.post(
        prepared["upload_url"],
        files={"file": ("새문서.txt", b"New document\n", "text/plain")},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "uploaded"
    assert body["original_filename"] == "새문서.txt"
    record = json.loads(
        files.portal.call(files.redis.get, f"documents:upload:{body['upload_id']}")
    )
    assert (record["company_id"], record["user_id"], record["project_id"]) == (3, 7, 10)
    with files.storage.open(record["storage_key"]) as path:
        assert path.read_bytes() == b"New document\n"
    assert (
        connection.database.session.scalar(
            select(func.count()).select_from(DocumentVersion)
        )
        == 1
    )
    assert response.headers["cache-control"] == "no-store"
    service._send_task.assert_awaited_once()
    assert connection.token not in response.text
    replay = connection.client.post(
        prepared["upload_url"], files={"file": ("x.txt", b"x")}
    )
    assert replay.status_code == 404


def test_list_then_download_returns_exact_original_without_pat_header(
    files, monkeypatch
):
    opened = []
    original_open = files.storage.open

    @contextmanager
    def track_open(key):
        with original_open(key) as path:
            opened.append(path)
            yield path

    monkeypatch.setattr(files.storage, "open", track_open)
    result = call(files.connection, "list_documents", project_id=10)
    assert not result.get("isError")
    assert (
        result["structuredContent"]["documents"][0]["headVersionId"] == files.version_id
    )
    link = download_link(files)
    response = files.connection.client.get(link)
    assert response.status_code == 200
    assert response.content == b"Original document\n"
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"
    assert (
        files.connection.client.get(link, headers={"Range": "bytes=0-3"}).content
        == b"Orig"
    )
    if files.storage.name == "s3":
        assert opened and all(not path.exists() for path in opened)


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("list_documents", {"project_id": 10}),
        ("prepare_document_upload", {"project_id": 10}),
        ("download_document", {"version_id": 1}),
    ],
)
def test_scopes_are_enforced_before_service_access(files, tool, arguments):
    connection = files.connection
    connection.token, _ = connection.database.issue_token()
    result = call(connection, tool, **arguments)
    assert result["isError"] is True
    assert result["structuredContent"]["status_code"] == 403


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("prepare_document_upload", {"project_id": 20}),
        ("list_documents", {"project_id": 20}),
        ("download_document", {"version_id": 99999}),
    ],
)
def test_foreign_project_and_missing_version_are_rejected(files, tool, arguments):
    result = call(files.connection, tool, **arguments)
    assert result["isError"] is True
    assert result["structuredContent"]["status_code"] == 404


@pytest.mark.parametrize(
    "change", ["revoked", "expired", "deleted", "company", "scope", "member"]
)
@pytest.mark.parametrize("direction", ["upload", "download"])
def test_transfer_rechecks_live_identity_and_project_access(files, change, direction):
    connection, db = files.connection, files.connection.database
    url = (
        prepare(files)["upload_url"] if direction == "upload" else download_link(files)
    )
    if change in {"revoked", "expired", "scope"}:
        values = {
            "revoked": {"revoked_at": datetime.now(UTC)},
            "expired": {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
            "scope": {"scopes": ["mcp:connect"]},
        }[change]
        statement = (
            update(MCPPersonalToken)
            .where(MCPPersonalToken.token_id == connection.token_id)
            .values(**values)
        )
    elif change == "member":
        statement = (
            update(ProjectMember)
            .where(ProjectMember.user_id == 7)
            .values(is_deleted=YN.Y)
        )
    else:
        values = {"is_deleted": YN.Y} if change == "deleted" else {"company_id": 4}
        statement = update(User).where(User.user_id == 7).values(**values)
    db.session.execute(statement)
    db.session.commit()
    response = (
        connection.client.post(url, files={"file": ("x.txt", b"x")})
        if direction == "upload"
        else connection.client.get(url)
    )
    assert response.status_code in {401, 403, 404}
    assert response.content != b"Original document\n"
    assert files.portal.call(files.redis.keys, "documents:upload:*") == []


def test_download_rechecks_team_grade_and_deleted_document(files):
    url = download_link(files)
    db = files.connection.database
    # 원래 승인 참여자는 열람 가능하므로 승인자를 같은 팀의 다른 멤버로 바꾼다.
    db.session.execute(
        update(DocumentApproval).values(to_user_id=81, is_self_approval=YN.Y)
    )
    db.session.execute(
        update(DocumentVersion).values(document_grade=DocumentGrade.TEAM_PRIVATE)
    )
    db.session.commit()
    assert files.connection.client.get(url).status_code == 403
    db.session.execute(update(Document).values(is_deleted=YN.Y))
    db.session.commit()
    assert files.connection.client.get(url).status_code == 404


@pytest.mark.parametrize("direction", ["upload", "download"])
def test_expired_and_invalid_links_cannot_transfer(files, direction):
    url = (
        prepare(files)["upload_url"] if direction == "upload" else download_link(files)
    )
    ticket = url.rsplit("/", 1)[1]
    key = transfers.transfer_key(direction, ticket)
    assert 0 < files.portal.call(files.redis.ttl, key) <= 300
    files.portal.call(files.redis.delete, key)
    for target in (url, f"/mcp/files/{direction}s/not-a-ticket"):
        response = (
            files.connection.client.post(target, files={"file": ("x.txt", b"x")})
            if direction == "upload"
            else files.connection.client.get(target)
        )
        assert response.status_code == 404


@pytest.mark.parametrize(
    "filename,content", [("../bad.txt", b"x"), ("bad.exe", b"x"), ("empty.txt", b"")]
)
def test_upload_uses_existing_filename_type_and_empty_file_validation(
    files, filename, content
):
    response = files.connection.client.post(
        prepare(files)["upload_url"], files={"file": (filename, content)}
    )
    assert response.status_code == 400


def test_upload_rejects_oversize_and_invalid_multipart(files, monkeypatch):
    monkeypatch.setattr(service, "MAX_FILE_SIZE", 4)
    response = files.connection.client.post(
        prepare(files)["upload_url"], files={"file": ("x.txt", b"12345")}
    )
    assert response.status_code == 413
    assert (
        files.connection.client.post(prepare(files)["upload_url"], json={}).status_code
        == 400
    )


def test_redis_failure_is_safe_tool_error(files, monkeypatch):
    monkeypatch.setattr(
        transfers.redis_client,
        "pipeline",
        Mock(side_effect=RedisConnectionError("private-data")),
    )
    result = call(files.connection, "prepare_document_upload", project_id=10)
    assert result["isError"] is True
    assert result["structuredContent"]["status_code"] == 503
    assert "private-data" not in json.dumps(result)


def test_no_transfer_link_accepts_a_pat_as_ticket(files):
    response = files.connection.client.get(
        f"/mcp/files/downloads/{files.connection.token}"
    )
    assert response.status_code == 404


def test_browser_upload_then_mcp_status_confirms_actual_completion(files):
    prepared = prepare(files)
    connection = files.connection
    before = call(
        connection, "get_document_upload_status", transfer_id=prepared["transfer_id"]
    )
    assert before["structuredContent"]["status"] == "awaiting_upload"
    page = connection.client.get(prepared["upload_page_url"])
    assert page.status_code == 200
    assert 'type="file"' in page.text
    assert "form-action 'self'" in page.headers["content-security-policy"]
    # GET 페이지 열람은 업로드 전송권을 소모하지 않는다.
    assert connection.client.get(prepared["upload_page_url"]).status_code == 200
    response = connection.client.post(
        prepared["upload_url"],
        headers={"Accept": "text/html"},
        files={"file": ("browser.txt", b"Browser upload\n")},
    )
    assert response.status_code == 201
    assert "text/html" in response.headers["content-type"]
    after = call(
        connection, "get_document_upload_status", transfer_id=prepared["transfer_id"]
    )
    assert after["structuredContent"]["status"] == "uploaded"
    assert after["structuredContent"]["original_filename"] == "browser.txt"
    assert "storage_key" not in json.dumps(after)
    assert "token_id" not in json.dumps(after)


def test_upload_status_is_private_to_owner(files):
    prepared = prepare(files)
    files.connection.token, _ = files.connection.database.issue_token(
        user_id=8, scopes=["mcp:connect", "documents:upload"]
    )
    result = call(
        files.connection,
        "get_document_upload_status",
        transfer_id=prepared["transfer_id"],
    )
    assert result["isError"] is True
    assert result["structuredContent"]["status_code"] == 404


def test_failed_transfer_does_not_report_upload_success(files):
    prepared = prepare(files)
    response = files.connection.client.post(
        prepared["upload_url"], files={"file": ("bad.exe", b"bad")}
    )
    assert response.status_code == 400
    result = call(
        files.connection,
        "get_document_upload_status",
        transfer_id=prepared["transfer_id"],
    )
    assert result["structuredContent"]["status"] == "not_completed"
    assert "upload_id" not in result["structuredContent"]


def test_changed_server_access_policy_blocks_issued_link(files, monkeypatch):
    from app.mcp.auth import MCPAccessPolicy
    from app.mcp.server import mcp_app

    link = download_link(files)
    monkeypatch.setattr(
        mcp_app, "policy", MCPAccessPolicy(allowed_user_ids=frozenset())
    )
    assert files.connection.client.get(link).status_code == 403
