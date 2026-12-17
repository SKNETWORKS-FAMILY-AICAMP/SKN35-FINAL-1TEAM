import io

import boto3
import pytest
from botocore.stub import ANY, Stubber
from storage_fakes import FakeS3Client

from app.storage import StorageError
from app.storage import s3 as s3_module
from app.storage.base import InvalidStorageKey
from app.storage.keys import company_key, document_key
from app.storage.s3 import S3Storage


@pytest.fixture
def storage():
    return S3Storage("test-bucket", client=FakeS3Client(), kms_key_id="", require_versioning=True)


def test_save_open_move_and_cleanup(storage):
    key = "company_1/temp/document.txt"
    assert storage.save(key, io.BytesIO(b"hello")) == 5
    with storage.open(key) as path:
        assert path.suffix == ".txt" and path.read_bytes() == b"hello"
    assert not path.exists()
    storage.move(key, "company_1/head/document.txt")
    assert not storage.exists(key)
    assert storage.exists("company_1/head/document.txt")
    storage.delete("company_1/head/document.txt")
    storage.delete("company_1/head/document.txt")
    assert not storage.exists("company_1/head/document.txt")


def test_existing_destination_is_never_overwritten(storage):
    storage.save("temp/a.txt", io.BytesIO(b"first"))
    storage.save("head/a.txt", io.BytesIO(b"second"))
    with pytest.raises(FileExistsError):
        storage.save("temp/a.txt", io.BytesIO(b"replacement"))
    with pytest.raises(FileExistsError):
        storage.move("temp/a.txt", "head/a.txt")
    with storage.open("temp/a.txt") as path:
        assert path.read_bytes() == b"first"
    with storage.open("head/a.txt") as path:
        assert path.read_bytes() == b"second"


def test_delete_purges_versions_and_markers_but_not_prefix_neighbors(storage):
    for content in (b"one", b"two", b"three"):
        storage.save("temp/a.txt", io.BytesIO(content))
        storage.client.delete_object(Bucket=storage.bucket, Key="temp/a.txt")
    storage.save("temp/a.txt.backup", io.BytesIO(b"keep"))
    storage.delete("temp/a.txt")
    assert storage.client.objects["temp/a.txt"] == []
    assert storage.exists("temp/a.txt.backup")


def test_move_delete_failure_preserves_original(storage):
    storage.save("temp/a.txt", io.BytesIO(b"content"))
    storage.client.delete_failure = True
    with pytest.raises(StorageError):
        storage.move("temp/a.txt", "head/a.txt")
    assert storage.exists("temp/a.txt")
    assert not storage.exists("head/a.txt")


def test_open_removes_download_after_parser_exception(storage):
    storage.save("temp/a.pdf", io.BytesIO(b"content"))
    with pytest.raises(RuntimeError), storage.open("temp/a.pdf") as path:
        raise RuntimeError("parser failed")
    assert not path.exists()


def test_open_retries_cleanup_after_gc_when_file_is_locked(storage, monkeypatch):
    # Windows: PDF 라이브러리의 mmap이 남아 첫 삭제가 WinError 32로 거부되는 경우
    real_rmtree, calls = s3_module.shutil.rmtree, []

    def locked_once(directory, *args, **kwargs):
        calls.append(directory)
        if len(calls) == 1:
            raise PermissionError(32, "다른 프로세스가 파일을 사용 중")
        real_rmtree(directory, *args, **kwargs)

    collected = []
    monkeypatch.setattr(s3_module.shutil, "rmtree", locked_once)
    monkeypatch.setattr(s3_module.gc, "collect", lambda: collected.append(True))
    storage.save("temp/a.pdf", io.BytesIO(b"content"))
    with storage.open("temp/a.pdf") as path:
        pass
    assert len(calls) == 2 and collected and not path.exists()


def test_open_keeps_result_when_cleanup_keeps_failing(storage, monkeypatch, caplog):
    def always_locked(directory, *args, **kwargs):
        raise PermissionError(32, "다른 프로세스가 파일을 사용 중")

    storage.save("temp/a.pdf", io.BytesIO(b"content"))
    with monkeypatch.context() as patch:
        patch.setattr(s3_module.shutil, "rmtree", always_locked)
        with storage.open("temp/a.pdf") as path:
            parsed = path.read_bytes()      # 정리 실패가 파싱 결과를 버리지 않는다
    assert parsed == b"content"
    assert "임시 파일을 지우지 못해" in caplog.text
    s3_module.shutil.rmtree(path.parent)


@pytest.mark.parametrize("key",["../other", "/absolute", "C:/absolute", "a\\b", "a/./b", "a//b", "a/../b", "a\x00b"])
def test_invalid_keys_are_rejected_before_s3_access(storage, key):
    with pytest.raises(InvalidStorageKey):
        storage.save(key, io.BytesIO(b"data"))
    assert storage.client.calls == []


def test_versioning_is_required():
    client = FakeS3Client()
    client.versioning = "Suspended"
    with pytest.raises(StorageError, match="버전 관리"):
        S3Storage("test-bucket", client=client, require_versioning=True)


def test_aws_errors_are_not_reported_as_missing(storage, monkeypatch):
    monkeypatch.setattr(storage.client, "head_object", lambda **kw: FakeS3Client.error("AccessDenied", "HeadObject"))
    with pytest.raises(StorageError):
        storage.exists("temp/a.txt")
    with pytest.raises(FileNotFoundError):
        storage.open("temp/missing.txt").__enter__()


def test_boto3_conditional_put_copy_and_encryption_parameters():
    client = boto3.client("s3", region_name="ap-northeast-2", aws_access_key_id="test", aws_secret_access_key="test")
    with Stubber(client) as stub:
        stub.add_response("get_bucket_versioning", {"Status": "Enabled"}, {"Bucket": "test-bucket"})
        storage = S3Storage("test-bucket", client=client, kms_key_id="kms-test-key", require_versioning=True)
        stub.add_response("put_object", {"VersionId": "v1"}, {
            "Bucket": "test-bucket", "Key": "temp/a.txt", "Body": ANY, "ContentLength": 4,
            "IfNoneMatch": "*", "ServerSideEncryption": "aws:kms", "SSEKMSKeyId": "kms-test-key",
        })
        assert storage.save("temp/a.txt", io.BytesIO(b"test")) == 4
        stub.add_response("head_object", {"ETag": '"etag"', "VersionId": "v1"}, {"Bucket": "test-bucket", "Key": "temp/a.txt"})
        stub.add_response("copy_object", {"VersionId": "v2"}, {
            "Bucket": "test-bucket", "Key": "head/a.txt", "CopySource": {"Bucket": "test-bucket", "Key": "temp/a.txt", "VersionId": "v1"},
            "CopySourceIfMatch": '"etag"', "IfNoneMatch": "*", "ServerSideEncryption": "aws:kms", "SSEKMSKeyId": "kms-test-key",
        })
        stub.add_response("list_object_versions", {"Versions": [{"Key": "temp/a.txt", "VersionId": "v1"}]}, {"Bucket": "test-bucket", "Prefix": "temp/a.txt"})
        stub.add_response("delete_objects", {}, {"Bucket": "test-bucket", "Delete": {"Objects": [{"Key": "temp/a.txt", "VersionId": "v1"}], "Quiet": True}})
        storage.move("temp/a.txt", "head/a.txt")
        stub.assert_no_pending_responses()


def test_company_scope_and_legacy_local_keys():
    assert company_key(7, "temp", "a.pdf") == "company_7/temp/a.pdf"
    with pytest.raises(InvalidStorageKey):
        company_key(7, "uploads", "a.pdf")
    with pytest.raises(InvalidStorageKey):
        document_key("company_7/uploads/a.pdf", 7, area="uploads")
    assert document_key("storage/head/a.pdf", 7, legacy_local=True) == "head/a.pdf"
    for key in ("company_8/temp/a.pdf", "company_7/head/a.pdf", "storage/temp/a.pdf", "company_7/uploads/a.pdf"):
        with pytest.raises(InvalidStorageKey):
            document_key(key, 7, area="temp")
