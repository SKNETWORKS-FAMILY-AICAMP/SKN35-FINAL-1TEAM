"""서명 파일 URL의 외부 수신 경계와 임시 원본 정리를 검증한다."""

import io
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.exceptions import AppError, ServiceUnavailableError
from app.mcp import attachments
from app.mcp.attachments import AttachedFile
from app.mcp.tests.test_documents import source as source  # noqa: PLC0414 - 공통 HTTP fixture
from app.mcp.tests.test_documents import source_ref


@pytest.fixture(autouse=True)
def attachment_settings(monkeypatch):
    monkeypatch.setattr(
        attachments.settings,
        "MCP_ATTACHMENT_DOWNLOAD_HOSTS",
        ["files.oaiusercontent.com"],
    )
    monkeypatch.setattr(
        attachments.settings, "MCP_ATTACHMENT_DOWNLOAD_TIMEOUT_SECONDS", 90
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://files.oaiusercontent.com/file",
        "file:///etc/passwd",
        "https://127.0.0.1/file",
        "https://[::1]/file",
        "https://169.254.169.254/latest/meta-data",
        "https://files.oaiusercontent.com.evil.example/file",
        "https://evil.example/file",
        "https://user:secret@files.oaiusercontent.com/file",
        "https://files.oaiusercontent.com:8443/file",
        "https://files.oaiusercontent.com:invalid/file",
        "https://files.oaiusercontent.com/file#fragment",
        "https://files.oaiusercontent.com/file\r\nInjected: value",
    ],
)
def test_untrusted_attachment_urls_are_rejected(url):
    with pytest.raises(AppError):
        attachments.attachment_target(url)


@pytest.mark.parametrize(
    "addresses",
    [
        ["127.0.0.1"],
        ["10.0.0.1"],
        ["169.254.169.254"],
        ["::1"],
        ["fc00::1"],
        ["::ffff:127.0.0.1"],
        ["224.0.0.1"],
        ["ff02::1"],
        ["93.184.216.34", "192.168.0.1"],
        [],
    ],
)
def test_private_or_mixed_dns_addresses_are_rejected(addresses):
    resolver = lambda *args, **kwargs: [
        (None, None, None, None, (address, 443)) for address in addresses
    ]
    with pytest.raises(AppError):
        attachments.public_addresses("files.oaiusercontent.com", resolver=resolver)


def test_connection_uses_validated_ip_and_original_tls_hostname(monkeypatch):
    socket = Mock()
    tls_socket = Mock()
    context = Mock()
    context.wrap_socket.return_value = tls_socket
    connect = Mock(return_value=socket)
    monkeypatch.setattr(
        attachments, "socket", SimpleNamespace(create_connection=connect)
    )
    monkeypatch.setattr(
        attachments, "ssl", SimpleNamespace(create_default_context=lambda: context)
    )
    connection = attachments.PinnedHTTPSConnection(
        "files.oaiusercontent.com", "93.184.216.34", 5
    )
    connection.connect()
    connect.assert_called_once_with(("93.184.216.34", 443), timeout=5)
    context.wrap_socket.assert_called_once_with(
        socket, server_hostname="files.oaiusercontent.com"
    )
    assert connection.sock is tls_socket
    connection.close()
    connection.end_deadline()


def test_deadline_shuts_down_socket_even_when_http_connection_has_closed():
    connection = attachments.PinnedHTTPSConnection(
        "files.oaiusercontent.com", "93.184.216.34", 5
    )
    connection.sock = None
    connection._abort_socket = Mock()
    connection._expire()
    assert connection._expired is True
    connection._abort_socket.shutdown.assert_called_once_with(
        attachments.socket.SHUT_RDWR
    )
    connection.end_deadline()
    connection._abort_socket.close.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 403])
async def test_temporary_original_is_closed_after_success_and_failure(
    source, monkeypatch, status
):
    created = []
    factory = attachments.SpooledTemporaryFile

    def tracked(**kwargs):
        stream = factory(**kwargs)
        created.append(stream)
        return stream

    monkeypatch.setattr(attachments, "SpooledTemporaryFile", tracked)
    source.status = status
    if status == 200:
        async with attachments.attached_upload(AttachedFile(**source_ref())) as file:
            assert await file.read() == source.body
    else:
        with pytest.raises(AppError):
            async with attachments.attached_upload(AttachedFile(**source_ref())):
                pytest.fail("실패한 다운로드가 파일로 전달됨")
    assert created and all(stream.closed for stream in created)


@pytest.mark.parametrize(
    "headers",
    [
        {"content-encoding": "gzip"},
        {"content-length": "bad"},
        {"content-length": "999"},
    ],
)
def test_encoded_malformed_or_truncated_files_are_rejected(source, headers):
    source.headers = headers
    with pytest.raises(AppError):
        attachments._fetch(AttachedFile(**source_ref()), "x.txt", io.BytesIO())
    assert all(item.closed for item in source.connections + source.responses)


def test_attachment_download_has_total_time_budget(source, monkeypatch):
    monkeypatch.setattr(
        attachments, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 0, 91]))
    )
    with pytest.raises(ServiceUnavailableError):
        attachments._fetch(AttachedFile(**source_ref()), "x.txt", io.BytesIO())
    assert all(item.closed for item in source.connections + source.responses)


def test_signed_url_is_not_in_file_repr():
    file = AttachedFile(**source_ref())
    assert "private-signature" not in repr(file)
