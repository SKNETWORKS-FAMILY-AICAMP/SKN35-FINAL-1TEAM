"""파일 저장소 Port. 구현체(local, s3 …)는 이 규격만 맞추면 된다.

키(key)는 저장소 안의 상대 경로다. 예: "temp/3f2a….pdf", "head/9c1b….docx"
- 슬래시(/)로 구분, 앞에 / 없음, "..", "." 같은 조각 없음
- 로컬이면 루트 폴더 아래 경로, S3면 버킷 안의 객체 키가 된다

FastAPI(비동기)와 Celery 워커(동기)가 함께 쓰므로 메서드는 동기로 둔다.
FastAPI에서는 anyio.to_thread.run_sync(...)로 감싸서 부른다.

사용:
    storage = get_storage()                       # app.storage
    storage.save("temp/abc.pdf", upload_stream)
    with storage.open("temp/abc.pdf") as path:     # 파서가 읽을 로컬 경로
        parser.parse(str(path))
    storage.move("temp/abc.pdf", "head/abc.pdf")
    storage.delete("head/abc.pdf")
"""

import hashlib
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import AbstractContextManager
from pathlib import Path, PurePosixPath
from typing import BinaryIO


class InvalidStorageKey(ValueError):
    """저장소 밖을 가리키거나 형식이 틀린 키"""


class StorageError(OSError):
    """저장소 연결·권한·설정 또는 객체 처리 실패."""


def validate_key(key: str) -> str:
    """키 형식을 검사하고 그대로 돌려준다. 틀리면 InvalidStorageKey."""
    if not isinstance(key, str) or not key or key.strip() != key:
        raise InvalidStorageKey(f"저장소 키가 비었거나 앞뒤에 공백이 있습니다: {key!r}")
    if "\\" in key or "\x00" in key or ":" in key:
        raise InvalidStorageKey(f"저장소 키에 쓸 수 없는 문자가 있습니다: {key!r}")
    if key.startswith("/") or key.endswith("/"):
        raise InvalidStorageKey(f"저장소 키는 /로 시작하거나 끝날 수 없습니다: {key!r}")
    parts = PurePosixPath(key).parts
    if any(part in {"", ".", ".."} for part in parts) or "/".join(parts) != key:
        raise InvalidStorageKey(f"저장소 키에 . 또는 .. 조각이 있습니다: {key!r}")
    return key


class FileStorage(ABC):
    """파일 저장소 규격"""

    name: str  # 예: "local", "s3"  → 로그·오류 문구용

    @abstractmethod
    def save(self, key: str, data: BinaryIO) -> int:
        """data(읽기용 바이너리 스트림)를 끝까지 읽어 key에 저장하고 저장한 바이트 수를 돌려준다.

        - key가 이미 있으면 FileExistsError (덮어쓰지 않음)
        - 저장 도중 실패하면 반쯤 쓴 파일을 남기지 않는다
        """

    @abstractmethod
    def open(self, key: str) -> AbstractContextManager[Path]:
        """key의 파일을 로컬 경로로 쓸 수 있게 한다 (파서·다운로드용).

        with 블록 안에서만 경로가 유효하다. 읽기 전용으로 쓴다 (경로의 파일을 고치지 않기).
        - 로컬: 실제 파일 경로를 그대로 준다
        - S3: 임시 파일로 내려받아 경로를 주고, 블록이 끝나면 지운다
        - key가 없으면 FileNotFoundError
        """

    @abstractmethod
    def move(self, src: str, dst: str) -> None:
        """src를 dst로 옮긴다 (예: 제출본 temp/ → 승인된 head/).

        - src가 없으면 FileNotFoundError, dst가 이미 있으면 FileExistsError
        """

    def copy(self, src: str, dst: str) -> None:
        """원본을 보존하면서 다른 키에 저장한다. 기존 대상은 덮어쓰지 않는다."""
        with self.open(src) as path, path.open("rb") as stream:
            self.save(dst, stream)

    @abstractmethod
    def delete(self, key: str) -> None:
        """key를 지운다. 없으면 조용히 넘어간다.

        S3는 버전 관리가 켜져 있으면 이전 버전까지 모두 지운다 (기획서 6-6 파기).
        """

    @abstractmethod
    def list_keys(self, prefix: str) -> list[str]:
        """지정한 디렉터리 아래의 정확한 키 목록. S3는 이전 객체 버전도 포함한다."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        """key가 있는지"""


def iter_chunks(data: BinaryIO, chunk_size: int = 1024 * 1024) -> Iterator[bytes]:
    """스트림을 chunk_size씩 읽는다 (구현체 공용 도우미)"""
    while chunk := data.read(chunk_size):
        yield chunk


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter_chunks(stream):
            digest.update(chunk)
    return digest.hexdigest()
