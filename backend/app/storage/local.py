"""로컬 폴더 저장소 (개발용). 루트 폴더 아래에 키 경로 그대로 저장한다.

기본 루트는 backend/storage
배포 Docker에서는 /app/storage 볼륨이 이 자리다.
"""

import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from app.storage.base import FileStorage, iter_chunks, validate_key

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "storage"


class LocalStorage(FileStorage):
    name = "local"

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root or DEFAULT_ROOT).resolve()

    def _path(self, key: str) -> Path:
        """키 → 실제 경로. 심볼릭 링크로 루트 밖을 가리키는 경우도 막는다."""
        path = (self.root / validate_key(key)).resolve()
        if not path.is_relative_to(self.root):
            raise PermissionError(f"저장소 루트 밖의 경로입니다: {key}")
        return path

    def save(self, key: str, data: BinaryIO) -> int:
        target = self._path(key)
        if target.exists():
            raise FileExistsError(f"이미 있는 파일입니다: {key}")
        target.parent.mkdir(parents=True, exist_ok=True)
        # 같은 폴더의 숨김 임시 파일에 다 쓴 뒤 한 번에 이름을 바꾼다 → 반쯤 쓴 파일이 키로 보이지 않음
        partial = target.with_name(f".{target.name}.{uuid4().hex}.partial")
        size = 0
        try:
            with partial.open("xb") as output:
                for chunk in iter_chunks(data):
                    output.write(chunk)
                    size += len(chunk)
            # link는 대상이 있으면 실패하므로 동시에 같은 키로 저장해도 덮어쓰지 않는다
            os.link(partial, target)
        except FileExistsError:
            raise FileExistsError(f"이미 있는 파일입니다: {key}") from None
        finally:
            partial.unlink(missing_ok=True)
        return size

    @contextmanager
    def open(self, key: str) -> Generator[Path]:
        path = self._path(key)
        if not path.is_file():
            raise FileNotFoundError(f"파일을 찾을 수 없습니다: {key}")
        yield path

    def move(self, src: str, dst: str) -> None:
        source, target = self._path(src), self._path(dst)
        if not source.is_file():
            raise FileNotFoundError(f"파일을 찾을 수 없습니다: {src}")
        target.parent.mkdir(parents=True, exist_ok=True)
        # rename은 macOS·Linux에서 대상을 덮어쓰므로 link → unlink로 옮긴다 (대상이 있으면 FileExistsError)
        try:
            os.link(source, target)
        except FileExistsError:
            raise FileExistsError(f"이미 있는 파일입니다: {dst}") from None
        source.unlink()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def list_keys(self, prefix: str) -> list[str]:
        directory = self._path(prefix)
        if not directory.is_dir():
            return []
        return sorted(
            f"{prefix}/{path.relative_to(directory).as_posix()}"
            for path in directory.rglob("*") if path.is_file()
        )

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()
