import io
import os

import pytest

from app.storage.base import InvalidStorageKey, validate_key
from app.storage.local import LocalStorage


@pytest.fixture
def storage(tmp_path):
    return LocalStorage(tmp_path / "root")


def test_save_open_roundtrip(storage):
    size = storage.save("temp/a.pdf", io.BytesIO(b"hello"))
    assert size == 5
    assert storage.exists("temp/a.pdf")
    with storage.open("temp/a.pdf") as path:
        assert path.read_bytes() == b"hello"
        assert path.is_relative_to(storage.root)


def test_save_large_stream_in_chunks(storage):
    data = os.urandom(3 * 1024 * 1024 + 7)
    assert storage.save("temp/big.bin", io.BytesIO(data)) == len(data)
    with storage.open("temp/big.bin") as path:
        assert path.read_bytes() == data


def test_save_does_not_overwrite(storage):
    storage.save("temp/a.pdf", io.BytesIO(b"first"))
    with pytest.raises(FileExistsError):
        storage.save("temp/a.pdf", io.BytesIO(b"second"))
    with storage.open("temp/a.pdf") as path:
        assert path.read_bytes() == b"first"


def test_failed_save_leaves_nothing(storage):
    class Broken(io.BytesIO):
        def read(self, *args):
            raise OSError("끊김")

    with pytest.raises(OSError):
        storage.save("temp/a.pdf", Broken())
    assert not storage.exists("temp/a.pdf")
    assert list((storage.root / "temp").iterdir()) == []


def test_open_missing(storage):
    with pytest.raises(FileNotFoundError), storage.open("temp/none.pdf"):
        pass


def test_move(storage):
    storage.save("temp/a.pdf", io.BytesIO(b"x"))
    storage.move("temp/a.pdf", "head/a.pdf")
    assert not storage.exists("temp/a.pdf")
    assert storage.exists("head/a.pdf")


def test_move_refuses_existing_target(storage):
    storage.save("temp/a.pdf", io.BytesIO(b"new"))
    storage.save("head/a.pdf", io.BytesIO(b"old"))
    with pytest.raises(FileExistsError):
        storage.move("temp/a.pdf", "head/a.pdf")
    assert storage.exists("temp/a.pdf")
    with storage.open("head/a.pdf") as path:
        assert path.read_bytes() == b"old"


def test_move_missing_source(storage):
    with pytest.raises(FileNotFoundError):
        storage.move("temp/none.pdf", "head/none.pdf")


def test_delete_is_idempotent(storage):
    storage.save("temp/a.pdf", io.BytesIO(b"x"))
    storage.delete("temp/a.pdf")
    storage.delete("temp/a.pdf")
    assert not storage.exists("temp/a.pdf")


@pytest.mark.parametrize(
    "key",
    ["", "/abs.pdf", "../up.pdf", "temp/../../up.pdf", "temp/./a.pdf", "temp//a.pdf",
     "temp\\a.pdf", "temp/", " temp/a.pdf"],
)
def test_invalid_keys_rejected(storage, key):
    with pytest.raises(InvalidStorageKey):
        validate_key(key)
    with pytest.raises(InvalidStorageKey):
        storage.exists(key)


def test_symlink_escape_rejected(storage, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    storage.root.mkdir(parents=True, exist_ok=True)
    try:
        (storage.root / "link").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows 실행 계정에 심볼릭 링크 생성 권한이 없음")
        raise
    with pytest.raises(PermissionError), storage.open("link/secret.txt"):
        pass
