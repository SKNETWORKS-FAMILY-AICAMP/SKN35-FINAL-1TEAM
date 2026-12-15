"""실제 MCP → 전송 URL → 기존 문서 서비스 → 저장소를 검증한다."""

import io
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fakeredis.aioredis import FakeRedis
from sqlalchemy import JSON, func, select, text, update

from app.core.enums import YN, ApprovalStatus, DocumentGrade
from app.db.base import Base
from app.documents import service
from app.documents.models import Document, DocumentApproval, DocumentVersion
from app.mcp import attachments, transfers
from app.mcp.tests.test_server import rpc
from app.mcp_auth.models import MCPAuth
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


def source_ref(name="새문서.txt", **overrides):
    return {
        "file_id": "file-test-original",
        "download_url": "https://files.oaiusercontent.com/file-test?sig=private-signature",
        "file_name": name,
        "mime_type": "text/plain",
        **overrides,
    }


@pytest.fixture
def source(monkeypatch):
    monkeypatch.setattr(
        attachments.settings,
        "MCP_ATTACHMENT_DOWNLOAD_HOSTS",
        ["files.oaiusercontent.com"],
    )
    state = SimpleNamespace(
        body=b"New document\n",
        status=200,
        headers={},
        requests=[],
        connections=[],
        responses=[],
        after=None,
    )

    class Reply:
        def __init__(self):
            self.status = state.status
            self.data = io.BytesIO(state.body)
            self.headers = {"content-length": str(len(state.body)), **state.headers}
            self.closed = False
            state.responses.append(self)

        def getheader(self, name, default=None):
            return self.headers.get(name.lower(), default)

        def read(self, size):
            return self.data.read(size)

        read1 = read

        def close(self):
            self.closed = True
            self.data.close()

    class Connection:
        def __init__(self, host, address, timeout):
            self.host, self.address, self.timeout = host, address, timeout
            self.sock = SimpleNamespace(settimeout=lambda value: None)
            self.closed = False
            state.connections.append(self)

        def request(self, method, target, headers):
            state.requests.append((method, target, headers))

        def getresponse(self):
            if state.after:
                state.after()
            return Reply()

        def close(self):
            self.closed = True

        def begin_deadline(self, seconds):
            pass

        def end_deadline(self):
            pass

    monkeypatch.setattr(attachments, "PinnedHTTPSConnection", Connection)
    monkeypatch.setattr(attachments, "public_addresses", lambda host: ["93.184.216.34"])
    return state


def upload(files, **arguments):
    return call(
        files.connection,
        "upload_document",
        project_id=10,
        file=source_ref(),
        **arguments,
    )


def download_link(files):
    result = call(files.connection, "download_document", version_id=files.version_id)
    assert not result.get("isError")
    link = result["structuredContent"]["download_url"]
    assert link.startswith("http://127.0.0.1:8000/mcp/files/downloads/")
    assert result["content"][1]["type"] == "resource_link"
    assert result["content"][1]["uri"] == link
    return link


def test_direct_upload_saves_exact_original_with_oauth_without_ticket(files, source):
    result = upload(files, filename="ignored.exe")
    assert not result.get("isError"), result
    body = result["structuredContent"]
    assert body["status"] == "uploaded" and body["original_filename"] == "새문서.txt"
    record = json.loads(
        files.portal.call(files.redis.get, f"documents:upload:{body['upload_id']}")
    )
    assert (record["company_id"], record["user_id"], record["project_id"]) == (3, 7, 10)
    with files.storage.open(record["storage_key"]) as path:
        assert path.read_bytes() == source.body
    assert (
        files.connection.database.session.scalar(
            select(func.count()).select_from(DocumentVersion)
        )
        == 1
    )
    assert files.portal.call(files.redis.keys, "mcp:transfer:upload:*") == []
    assert "upload_url" not in body and "transfer_id" not in body
    assert "private-signature" not in json.dumps(result)
    assert "storage_key" not in json.dumps(result)
    assert files.connection.token not in json.dumps(result)
    assert source.requests == [
        ("GET", "/file-test?sig=private-signature", {"Accept-Encoding": "identity"})
    ]
    assert all(item.closed for item in source.connections + source.responses)
    service._send_task.assert_awaited_once()


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("list_documents", {"project_id": 10}),
        ("upload_document", {"project_id": 10, "file": source_ref()}),
        ("download_document", {"version_id": 1}),
    ],
)
def test_scopes_are_enforced_before_service_and_network_access(
    files, source, tool, arguments
):
    files.connection.token, _ = files.connection.database.issue_token()
    result = call(files.connection, tool, **arguments)
    assert (
        result["isError"] is True and result["structuredContent"]["status_code"] == 403
    )
    assert source.requests == []


@pytest.mark.parametrize("state", ["revoked", "expired"])
def test_oauth_is_checked_before_attachment_fetch(files, source, state):
    values = (
        {"revoked_at": datetime.now(UTC)}
        if state == "revoked"
        else {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
    )
    files.connection.database.session.execute(update(MCPAuth).values(**values))
    files.connection.database.session.commit()
    response = rpc(
        files.connection,
        "tools/call",
        {
            "name": "upload_document",
            "arguments": {"project_id": 10, "file": source_ref()},
        },
    )
    assert response.status_code == 401
    assert source.requests == []


def test_foreign_project_cannot_fetch_or_store_file(files, source):
    result = call(files.connection, "upload_document", project_id=20, file=source_ref())
    assert (
        result["isError"] is True and result["structuredContent"]["status_code"] == 404
    )
    assert source.requests == []


@pytest.mark.parametrize(
    "change", ["revoked", "expired", "rotated", "deleted", "company", "scope", "member"]
)
def test_account_and_permissions_are_rechecked_after_receiving_attachment(
    files, source, change
):
    database = files.connection.database

    def change_access():
        if change in {"revoked", "expired", "rotated", "scope"}:
            values = {
                "revoked": {"revoked_at": datetime.now(UTC)},
                "expired": {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
                "rotated": {"rotated_at": datetime.now(UTC)},
                "scope": {"scopes": ["mcp:connect"]},
            }[change]
            statement = (
                update(MCPAuth)
                .where(MCPAuth.token_id == files.connection.token_id)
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
        database.session.execute(statement)
        database.session.commit()

    source.after = change_access
    result = upload(files)
    assert result["isError"] is True
    assert result["structuredContent"]["status_code"] in {401, 403}
    assert files.portal.call(files.redis.keys, "documents:upload:*") == []
    assert all(item.closed for item in source.connections + source.responses)


@pytest.mark.parametrize(
    "name,content", [("../bad.txt", b"x"), ("bad.exe", b"x"), ("empty.txt", b"")]
)
def test_original_document_validation_still_applies(files, source, name, content):
    source.body = content
    result = call(
        files.connection, "upload_document", project_id=10, file=source_ref(name)
    )
    assert result["isError"] is True
    assert result["structuredContent"]["status_code"] == 400
    assert files.portal.call(files.redis.keys, "documents:upload:*") == []


@pytest.mark.parametrize("content_length", ["9999", None])
def test_oversize_file_is_blocked_with_or_without_content_length(
    files, source, monkeypatch, content_length
):
    monkeypatch.setattr(service, "MAX_FILE_SIZE", 4)
    source.body = b"12345"
    source.headers["content-length"] = content_length
    result = upload(files)
    assert (
        result["isError"] is True and result["structuredContent"]["status_code"] == 413
    )
    assert files.portal.call(files.redis.keys, "documents:upload:*") == []


@pytest.mark.parametrize("status", [302, 403, 404, 500])
def test_failed_or_redirecting_attachment_does_not_upload(files, source, status):
    source.status = status
    source.headers["location"] = "http://127.0.0.1/private"
    result = upload(files)
    assert result["isError"] is True
    assert len(source.requests) == 1
    assert "private-signature" not in json.dumps(result)
    assert files.portal.call(files.redis.keys, "documents:upload:*") == []


def test_host_may_omit_optional_file_fields_and_supply_header_filename(files, source):
    source.headers["content-disposition"] = "attachment; filename*=UTF-8''header.txt"
    ref = source_ref()
    ref.pop("file_name")
    ref.pop("mime_type")
    result = call(files.connection, "upload_document", project_id=10, file=ref)
    assert result["structuredContent"]["original_filename"] == "header.txt"


def test_filename_can_be_supplied_when_host_omits_it(files, source):
    ref = source_ref()
    ref.pop("file_name")
    result = call(
        files.connection,
        "upload_document",
        project_id=10,
        file=ref,
        filename="original.txt",
    )
    assert result["structuredContent"]["original_filename"] == "original.txt"


def test_missing_filename_reports_actionable_error(files, source):
    result = call(
        files.connection, "upload_document", project_id=10, file=source_ref("")
    )
    assert (
        result["isError"] is True and result["structuredContent"]["status_code"] == 400
    )
    assert files.portal.call(files.redis.keys, "documents:upload:*") == []


def test_old_upload_page_and_upload_tools_are_removed(files):
    assert (
        files.connection.client.get("/mcp/files/uploads/old-ticket").status_code == 404
    )
    assert (
        files.connection.client.post(
            "/mcp/files/uploads/old-ticket", files={"file": ("x.txt", b"x")}
        ).status_code
        == 404
    )
    for name in ("prepare_document_upload", "get_document_upload_status"):
        assert call(files.connection, name).get("isError", False) is True


def test_list_then_download_returns_exact_original_without_oauth_header(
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
    assert (
        result["structuredContent"]["documents"][0]["headVersionId"] == files.version_id
    )
    link = download_link(files)
    response = files.connection.client.get(link)
    assert response.status_code == 200 and response.content == b"Original document\n"
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"
    assert (
        files.connection.client.get(link, headers={"Range": "bytes=0-3"}).content
        == b"Orig"
    )
    if files.storage.name == "s3":
        assert opened and all(not path.exists() for path in opened)


@pytest.mark.parametrize(
    "change", ["revoked", "expired", "deleted", "company", "scope", "member"]
)
def test_download_transfer_rechecks_live_identity_and_access(files, change):
    connection, db = files.connection, files.connection.database
    link = download_link(files)
    if change in {"revoked", "expired", "scope"}:
        values = {
            "revoked": {"revoked_at": datetime.now(UTC)},
            "expired": {"expires_at": datetime.now(UTC) - timedelta(seconds=1)},
            "scope": {"scopes": ["mcp:connect"]},
        }[change]
        statement = (
            update(MCPAuth)
            .where(MCPAuth.token_id == connection.token_id)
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
    assert connection.client.get(link).status_code in {401, 403, 404}


def test_download_rechecks_team_grade_and_deleted_document(files):
    link = download_link(files)
    db = files.connection.database
    db.session.execute(
        update(DocumentApproval).values(to_user_id=81, is_self_approval=YN.Y)
    )
    db.session.execute(
        update(DocumentVersion).values(document_grade=DocumentGrade.TEAM_PRIVATE)
    )
    db.session.commit()
    assert files.connection.client.get(link).status_code == 403
    db.session.execute(update(Document).values(is_deleted=YN.Y))
    db.session.commit()
    assert files.connection.client.get(link).status_code == 404


def test_expired_and_invalid_download_links_cannot_transfer(files):
    link = download_link(files)
    ticket = link.rsplit("/", 1)[1]
    key = transfers.transfer_key("download", ticket)
    assert 0 < files.portal.call(files.redis.ttl, key) <= 300
    files.portal.call(files.redis.delete, key)
    for url in (link, "/mcp/files/downloads/not-a-ticket"):
        assert files.connection.client.get(url).status_code == 404


def test_changed_server_access_policy_blocks_issued_link(files, monkeypatch):
    from app.mcp.auth import MCPAccessPolicy
    from app.mcp.server import mcp_app

    link = download_link(files)
    monkeypatch.setattr(
        mcp_app, "policy", MCPAccessPolicy(allowed_user_ids=frozenset())
    )
    assert files.connection.client.get(link).status_code == 403
