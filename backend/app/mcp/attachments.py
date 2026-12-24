"""AI 호스트가 전달한 첨부파일 참조를 원본 바이트로 읽는 어댑터."""

import base64
import binascii
import http.client
import ipaddress
import logging
import re
import socket
import ssl
import threading
import time
from contextlib import asynccontextmanager
from email.message import Message
from tempfile import SpooledTemporaryFile
from urllib.parse import urlsplit

import anyio
from fastapi import UploadFile
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers

from app.core.config import settings
from app.core.exceptions import AppError, ContentTooLargeError, ServiceUnavailableError
from app.documents import upload_service
from app.safety.guardrails.doc_guard.file_guard import check_filename

logger = logging.getLogger(__name__)


class AttachmentURLRejected(AppError):
    """서명 URL을 노출하지 않고 입력 형식 오류와 서버 호스트 설정 오류를 구분한다."""

    def __init__(self, reason: str, host: str | None = None):
        self.error_code = f"attachment_{reason}"
        # URL의 경로·쿼리·사용자 정보는 진단 응답이나 로그에 넣지 않는다.
        self.received_host = (
            host if host and re.fullmatch(r"[a-z0-9.-]{1,253}", host) else None
        )
        messages = {
            "invalid_url": "첨부파일 다운로드 URL 형식이 올바르지 않습니다. 클라이언트의 파일 전송 연동을 확인해주세요.",
            "https_required": "AI 클라이언트가 HTTPS 다운로드 링크를 전달하지 않았습니다. 첨부파일 전송 연동을 확인해주세요.",
            "host_not_allowed": "첨부파일 다운로드 호스트가 서버 허용 목록에 없습니다. 관리자가 MCP_ATTACHMENT_DOWNLOAD_HOSTS 설정을 확인해야 합니다.",
            "unsafe_url": "첨부파일 링크는 IP 주소·사용자 정보·프래그먼트 없이 HTTPS/443을 사용해야 합니다.",
        }
        super().__init__(messages[reason])
        logger.warning(
            "MCP 첨부파일 URL 거절: error_code=%s host=%s",
            self.error_code,
            self.received_host,
        )


class AttachedFile(BaseModel):
    """OpenAI fileParams 규격. 네 속성은 모두 string, 필수는 download_url/file_id만이다."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    download_url: str = Field(min_length=1, max_length=8192, repr=False)
    file_id: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(default="", max_length=255)
    file_name: str = Field(default="", max_length=255)


def _allowed_attachment_host(host: str) -> bool:
    """정확한 DNS 이름 또는 *.domain의 하위 도메인만 허용한다. 루트 도메인은 별도 지정한다."""

    def valid_dns_name(name: str) -> bool:
        return len(name) <= 253 and all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in name.split(".")
        )

    if not valid_dns_name(host):
        return False
    for entry in settings.MCP_ATTACHMENT_DOWNLOAD_HOSTS:
        pattern = entry.strip().lower()
        if pattern.startswith("*."):
            domain = pattern[2:]
            if "." in domain and valid_dns_name(domain) and host.endswith("." + domain):
                return True
        elif host == pattern:
            return True
    return False


def attachment_target(url: str) -> tuple[str, str]:
    if not url.isascii() or any(ord(char) <= 32 for char in url):
        raise AttachmentURLRejected("invalid_url")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise AttachmentURLRejected("invalid_url") from None
    if parts.scheme != "https":
        raise AttachmentURLRejected("https_required", host)
    if not host:
        raise AttachmentURLRejected("invalid_url")
    if port not in {None, 443} or parts.username or parts.password or parts.fragment:
        raise AttachmentURLRejected("unsafe_url", host)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise AttachmentURLRejected("unsafe_url", host)
    if not _allowed_attachment_host(host):
        raise AttachmentURLRejected("host_not_allowed", host)
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    return host, target


def public_addresses(host: str, *, resolver=socket.getaddrinfo) -> list[str]:
    addresses = list(
        dict.fromkeys(
            item[4][0] for item in resolver(host, 443, type=socket.SOCK_STREAM)
        )
    )
    if not addresses or any(
        not ipaddress.ip_address(value).is_global
        or ipaddress.ip_address(value).is_multicast
        for value in addresses
    ):
        raise AppError("첨부파일 링크의 네트워크 주소를 사용할 수 없습니다.")
    return addresses[:8]


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """검증한 IP에 직접 연결하고 원래 호스트명으로 TLS 인증서/SNI를 검증한다."""

    def __init__(self, host: str, address: str, timeout: float):
        super().__init__(host, timeout=timeout, context=ssl.create_default_context())
        self.address = address
        self._expired = False
        self._deadline_timer = None
        self._abort_socket = None

    def begin_deadline(self, seconds: float):
        self._deadline_timer = threading.Timer(seconds, self._expire)
        self._deadline_timer.daemon = True
        self._deadline_timer.start()

    def _expire(self):
        self._expired = True
        if self._abort_socket is not None:
            try:
                self._abort_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def end_deadline(self):
        if self._deadline_timer is not None:
            self._deadline_timer.cancel()
        if self._abort_socket is not None:
            self._abort_socket.close()

    def connect(self):
        sock = socket.create_connection((self.address, 443), timeout=self.timeout)
        try:
            # HTTP Connection: close 이후에도 본문을 읽는 소켓을 중단할 수 있게 FD를 보관한다.
            self._abort_socket = sock.dup()
            if self._expired:
                raise TimeoutError
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            if self._abort_socket is not None:
                self._abort_socket.close()
            raise


def _fetch(file: AttachedFile, filename: str, output) -> tuple[str, str]:
    host, target = attachment_target(file.download_url)
    deadline = time.monotonic() + settings.MCP_ATTACHMENT_DOWNLOAD_TIMEOUT_SECONDS
    connection = None
    response = None
    try:
        addresses = public_addresses(host)
        for address in addresses:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            connection = PinnedHTTPSConnection(host, address, min(10, remaining))
            connection.begin_deadline(remaining)
            try:
                # 사용자 OAuth/PAT/쿠키·환경 프록시를 첨부파일 호스트에 전달하지 않는다.
                connection.request(
                    "GET", target, headers={"Accept-Encoding": "identity"}
                )
                response = connection.getresponse()
                break
            except (OSError, http.client.HTTPException):
                connection.close()
                connection.end_deadline()
                connection = None
        if response is None:
            raise ServiceUnavailableError(
                "첨부파일을 가져올 수 없습니다. 파일을 다시 첨부해주세요."
            )
        if response.status != 200:
            # 리다이렉트는 따라가지 않는다. 임시 URL을 오류 응답/로그에 넣지 않는다.
            raise AppError(
                "첨부파일 링크가 만료되었거나 파일을 받을 수 없습니다. 다시 첨부해주세요."
            )
        if response.getheader("Content-Encoding", "identity").lower() not in {
            "",
            "identity",
        }:
            raise AppError("첨부파일의 압축된 HTTP 응답을 처리할 수 없습니다.")
        length = response.getheader("Content-Length")
        if length is not None:
            if not length.isascii() or not length.isdigit() or len(length) > 20:
                raise AppError("첨부파일 크기 정보가 올바르지 않습니다.")
            if int(length) > upload_service.MAX_FILE_SIZE:
                raise ContentTooLargeError("파일 크기는 50MB를 초과할 수 없습니다.")
        if not filename:
            header = Message()
            header["Content-Disposition"] = response.getheader(
                "Content-Disposition", ""
            )
            filename = check_filename(header.get_filename() or "")
        size = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            if connection.sock is not None:
                connection.sock.settimeout(min(15, remaining))
            chunk = response.read1(upload_service.CHUNK_SIZE)
            if not chunk:
                break
            size += len(chunk)
            if size > upload_service.MAX_FILE_SIZE:
                raise ContentTooLargeError("파일 크기는 50MB를 초과할 수 없습니다.")
            output.write(chunk)
        if length is not None and size != int(length):
            raise AppError("첨부파일을 모두 받지 못했습니다. 다시 첨부해주세요.")
        output.seek(0)
        mime = file.mime_type or response.getheader(
            "Content-Type", "application/octet-stream"
        )
        if not mime.isascii() or any(ord(char) < 32 for char in mime):
            mime = "application/octet-stream"
        return filename, mime
    except (OSError, http.client.HTTPException):
        raise ServiceUnavailableError(
            "첨부파일을 가져올 수 없습니다. 잠시 후 다시 시도해주세요."
        ) from None
    finally:
        if response is not None:
            response.close()
        if connection is not None:
            connection.close()
            connection.end_deadline()


@asynccontextmanager
async def attached_upload(file: AttachedFile, filename: str = ""):
    name = file.file_name or filename
    if name:
        name = check_filename(name)
    # 메모리 사용을 제한하고 큰 첨부파일은 OS 임시 파일로 넘긴다.
    with SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode="w+b") as stream:
        try:
            name, mime = await anyio.to_thread.run_sync(
                lambda: _fetch(file, name, stream)
            )
            yield UploadFile(
                file=stream, filename=name, headers=Headers({"content-type": mime})
            )
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(stream.close)


# JSON 도구 인자의 크기를 제한한다. 더 큰 파일은 URL 기반 전송이 필요하다.
INLINE_FILE_MAX_BYTES = 2 * 1024 * 1024


class InlineAttachedFile(BaseModel):
    """파일을 읽을 수 있는 클라이언트가 원본 바이트를 Base64로 전달한다."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    content_base64: str = Field(
        min_length=1, max_length=4 * ((INLINE_FILE_MAX_BYTES + 2) // 3), repr=False
    )
    file_name: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(default="application/octet-stream", max_length=255)


@asynccontextmanager
async def inline_upload(file: InlineAttachedFile):
    name = check_filename(file.file_name)
    try:
        content = base64.b64decode(file.content_base64, validate=True)
    except (ValueError, binascii.Error):
        raise AppError(
            "원본 파일을 표준 Base64로 인코딩해 전달해주세요. 파일 경로·추출 텍스트는 사용할 수 없습니다."
        ) from None
    if not content:
        raise AppError("빈 파일은 업로드할 수 없습니다.")
    if len(content) > INLINE_FILE_MAX_BYTES:
        raise ContentTooLargeError("Base64 업로드는 원본 2MiB까지 지원합니다.")
    with SpooledTemporaryFile(max_size=INLINE_FILE_MAX_BYTES, mode="w+b") as stream:
        stream.write(content)
        stream.seek(0)
        yield UploadFile(
            file=stream,
            filename=name,
            headers=Headers({"content-type": file.mime_type}),
        )
