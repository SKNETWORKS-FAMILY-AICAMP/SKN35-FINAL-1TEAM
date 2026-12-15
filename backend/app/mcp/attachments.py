"""AI 호스트가 전달한 첨부파일 참조를 원본 바이트로 읽는 어댑터."""

import http.client
import ipaddress
import socket
import ssl
import threading
import time
from contextlib import asynccontextmanager
from email.message import Message
from pathlib import Path
from tempfile import SpooledTemporaryFile
from urllib.parse import urlsplit

import anyio
from fastapi import UploadFile
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers

from app.core.config import settings
from app.core.exceptions import AppError, ContentTooLargeError, ServiceUnavailableError
from app.documents import service


class AttachedFile(BaseModel):
    """OpenAI fileParams 규격. 네 속성은 모두 string, 필수는 download_url/file_id만이다."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    download_url: str = Field(min_length=1, max_length=8192, repr=False)
    file_id: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(default="", max_length=255)
    file_name: str = Field(default="", max_length=255)


def checked_filename(name: str) -> str:
    if (
        not name
        or len(name) > 255
        or name in {".", ".."}
        or Path(name).name != name
        or any(char in name for char in ("\\", "/", ":"))
        or any(ord(char) < 32 for char in name)
    ):
        raise AppError("첨부파일의 올바른 원본 파일명을 전달해주세요.")
    return name


def attachment_target(url: str) -> tuple[str, str]:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        allowed = {
            item.strip().lower() for item in settings.MCP_ATTACHMENT_DOWNLOAD_HOSTS
        }
        valid = (
            url.isascii()
            and not any(ord(char) <= 32 for char in url)
            and parts.scheme == "https"
            and host in allowed
            and parts.port in {None, 443}
            and not parts.username
            and not parts.password
            and not parts.fragment
        )
        if host:
            try:
                ipaddress.ip_address(host)
                valid = False
            except ValueError:
                pass
    except ValueError:
        valid = False
    if not valid:
        raise AppError("허용된 AI 첨부파일의 HTTPS 다운로드 링크가 필요합니다.")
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
            if int(length) > service.MAX_FILE_SIZE:
                raise ContentTooLargeError("파일 크기는 50MB를 초과할 수 없습니다.")
        if not filename:
            header = Message()
            header["Content-Disposition"] = response.getheader(
                "Content-Disposition", ""
            )
            filename = checked_filename(header.get_filename() or "")
        size = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            if connection.sock is not None:
                connection.sock.settimeout(min(15, remaining))
            chunk = response.read1(service.CHUNK_SIZE)
            if not chunk:
                break
            size += len(chunk)
            if size > service.MAX_FILE_SIZE:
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
        name = checked_filename(name)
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
