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
    "url, code, host",
    [
        ("sandbox:/mnt/data/private.txt", "https_required", None),
        ("/mnt/data/private.txt", "https_required", None),
        (
            "http://files.oaiusercontent.com/private?sig=secret",
            "https_required",
            "files.oaiusercontent.com",
        ),
        (
            "https://uploads.example.test/private?sig=secret",
            "host_not_allowed",
            "uploads.example.test",
        ),
        (
            "https://files.oaiusercontent.com:invalid/private?sig=secret",
            "invalid_url",
            None,
        ),
        (
            "https://user:password@files.oaiusercontent.com/private?sig=secret",
            "unsafe_url",
            "files.oaiusercontent.com",
        ),
        (
            "https://files.oaiusercontent.com/private#secret",
            "unsafe_url",
            "files.oaiusercontent.com",
        ),
        ("https://files.oaiusercontent.com/private\r\nsecret", "invalid_url", None),
    ],
)
def test_rejection_identifies_reason_without_leaking_file_url(url, code, host, caplog):
    with pytest.raises(attachments.AttachmentURLRejected) as caught:
        attachments.attachment_target(url)
    error = caught.value
    assert error.error_code == f"attachment_{code}"
    assert error.received_host == host
    diagnostic = error.detail + repr(error) + caplog.text
    assert "private" not in diagnostic
    assert "secret" not in diagnostic
    assert "password" not in diagnostic


def test_exact_configured_download_host_is_accepted(monkeypatch):
    monkeypatch.setattr(
        attachments.settings, "MCP_ATTACHMENT_DOWNLOAD_HOSTS", ["uploads.example.test"]
    )
    assert attachments.attachment_target(
        "https://uploads.example.test/original.txt?sig=secret"
    ) == ("uploads.example.test", "/original.txt?sig=secret")
    with pytest.raises(attachments.AttachmentURLRejected):
        attachments.attachment_target("https://uploads.example.test.evil.test/file")


@pytest.mark.parametrize(
    "host",
    [
        "files.oaiusercontent.com",
        "sdmntprcentralus.oaiusercontent.com",
        "sdmntprwestcentralus.oaiusercontent.com",
        "new.region.oaiusercontent.com",
        "SDMNTPRWESTCENTRALUS.OAIUSERCONTENT.COM",
    ],
)
def test_openai_subdomain_pattern_accepts_regional_hosts(monkeypatch, host):
    monkeypatch.setattr(
        attachments.settings, "MCP_ATTACHMENT_DOWNLOAD_HOSTS", ["*.oaiusercontent.com"]
    )
    assert attachments.attachment_target(f"https://{host}/file?sig=secret") == (
        host.lower(),
        "/file?sig=secret",
    )


@pytest.mark.parametrize(
    "host",
    [
        "oaiusercontent.com",
        "eviloaiusercontent.com",
        "oaiusercontent.com.evil.test",
        "files.oaiusercontent.com.evil.test",
        "sdmntprwestcentralus.oaiuse",
        "files..oaiusercontent.com",
        "-bad.oaiusercontent.com",
        "bad-.oaiusercontent.com",
        "files.oaiusercontent.com.",
        "127.0.0.1",
    ],
)
def test_openai_subdomain_pattern_rejects_lookalikes_and_invalid_hosts(
    monkeypatch, host
):
    monkeypatch.setattr(
        attachments.settings, "MCP_ATTACHMENT_DOWNLOAD_HOSTS", ["*.oaiusercontent.com"]
    )
    with pytest.raises(attachments.AttachmentURLRejected):
        attachments.attachment_target(f"https://{host}/file")


@pytest.mark.parametrize(
    "pattern", ["*", "*.com", "*oaiusercontent.com", "oaiusercontent.*", "*.*.com"]
)
def test_unsupported_host_patterns_do_not_expand_access(monkeypatch, pattern):
    monkeypatch.setattr(
        attachments.settings, "MCP_ATTACHMENT_DOWNLOAD_HOSTS", [pattern]
    )
    with pytest.raises(attachments.AttachmentURLRejected):
        attachments.attachment_target("https://files.oaiusercontent.com/file")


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


@pytest.mark.asyncio
async def test_inline_upload_preserves_bytes_and_closes_stream():
    import base64

    original = bytes(range(256))
    file = attachments.InlineAttachedFile(
        content_base64=base64.b64encode(original).decode("ascii"),
        file_name="original.xlsx",
    )
    async with attachments.inline_upload(file) as uploaded:
        assert await uploaded.read() == original
        stream = uploaded.file
    assert stream.closed


@pytest.mark.asyncio
async def test_inline_upload_rejects_decoded_size_over_limit(monkeypatch):
    import base64

    monkeypatch.setattr(attachments, "INLINE_FILE_MAX_BYTES", 2)
    file = attachments.InlineAttachedFile(
        content_base64=base64.b64encode(b"abc").decode("ascii"),
        file_name="a.txt",
    )
    with pytest.raises(attachments.ContentTooLargeError):
        async with attachments.inline_upload(file):
            pytest.fail("oversized file accepted")
