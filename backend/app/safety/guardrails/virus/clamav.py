"""ClamAV 구현체: 실행 중인 clamd 서버에 파일을 보내 검사받는다 (INSTREAM 방식)."""

import socket
from pathlib import Path

from app.core.exceptions import ServiceUnavailableError

# 파일을 나눠 보내는 조각 크기 (64KB)
CHUNK_SIZE = 64 * 1024
# 검사를 못 했을 때의 안내 문구
UNAVAILABLE_MESSAGE = "바이러스 검사를 할 수 없습니다. 잠시 후 다시 시도해 주세요."


class ClamAVScanner:
    """VirusScanner 규격을 따르는 ClamAV 검사기."""

    def __init__(self, host: str = "127.0.0.1", port: int = 3310, timeout: float = 60):
        self.address = (host, port)  # clamd 주소 (3310은 기본 TCP 포트)
        self.timeout = timeout  # 연결·전송·응답 대기 제한(초)

    def scan(self, path: Path) -> str | None:
        """깨끗하면 None, 감염이면 바이러스 이름. 검사하지 못하면 ServiceUnavailableError(503)."""
        try:
            reply = self._request(path)
        except OSError as exc:  # 연결 실패, 시간 초과, 전송 중 끊김, 파일 읽기 실패
            raise ServiceUnavailableError(UNAVAILABLE_MESSAGE) from exc

        # 정상 응답: "stream: OK"
        if reply == "stream: OK":
            return None
        # 감염 응답: "stream: <바이러스 이름> FOUND"
        if reply.startswith("stream: ") and reply.endswith(" FOUND"):
            return reply.removeprefix("stream: ").removesuffix(" FOUND")
        # 크기 초과 오류, 빈 응답 등은 통과시키지 않는다
        raise ServiceUnavailableError(UNAVAILABLE_MESSAGE)

    def _request(self, path: Path) -> str:
        """파일을 clamd에 보내고 응답 한 줄을 받는다."""
        with (
            socket.create_connection(self.address, self.timeout) as conn,
            path.open("rb") as file,
        ):
            conn.sendall(b"zINSTREAM\0")  # z: 명령과 응답을 널 문자로 끝낸다
            # 각 조각 앞에 길이 4바이트(빅 엔디언)를 붙여 보낸다
            while chunk := file.read(CHUNK_SIZE):
                conn.sendall(len(chunk).to_bytes(4, "big") + chunk)
            conn.sendall(bytes(4))  # 길이 0은 전송 끝이라는 뜻

            # 널 문자가 오거나 연결이 닫힐 때까지 응답을 모은다
            reply = b""
            while b"\0" not in reply and (part := conn.recv(1024)):
                reply += part
        return reply.split(b"\0")[0].decode("utf-8", errors="replace").strip()
