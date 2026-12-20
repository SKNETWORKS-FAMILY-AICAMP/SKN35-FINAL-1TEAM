"""S3 구현체. 영구 파일은 버킷에 저장하고 open() 동안만 임시 로컬 파일을 사용한다."""

import gc
import logging
import shutil
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from tempfile import SpooledTemporaryFile, mkdtemp
from typing import BinaryIO

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.storage.base import FileStorage, StorageError, iter_chunks, validate_key

logger = logging.getLogger(__name__)
_MISSING = {"404", "NoSuchKey", "NotFound", "NoSuchVersion"}


def _remove_download(directory: str) -> None:
    """open()이 내려받은 임시 폴더를 지운다.

    Windows는 열린 파일을 지우지 못한다. Camelot이 쓰는 playa는 close() 뒤에도 PDF의 mmap을
    GC 때까지 잡고 있어서 첫 삭제가 WinError 32로 거부될 수 있다 → GC로 풀고 한 번 더 지운다.
    그래도 남으면 이미 끝난 파싱 결과를 버리지 않도록 경고만 남긴다 (예외를 올리지 않는다).
    """
    try:
        shutil.rmtree(directory)
        return
    except FileNotFoundError:
        return
    except OSError:
        gc.collect()
    try:
        shutil.rmtree(directory)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("S3 임시 파일을 지우지 못해 남겨 둡니다 (원본 문서 사본): %s (%s)", directory, exc)


class S3Storage(FileStorage):
    name = "s3"

    def __init__(self, bucket: str | None = None, *, client=None, kms_key_id: str | None = None,
                 require_versioning: bool | None = None) -> None:
        from app.core.config import settings

        self.bucket = bucket or settings.S3_BUCKET
        if not self.bucket:
            raise StorageError("STORAGE_BACKEND=s3에는 S3_BUCKET 설정이 필요합니다.")
        self.kms_key_id = settings.S3_KMS_KEY_ID if kms_key_id is None else kms_key_id
        if client is None:
            credentials = {}
            if settings.AWS_ACCESS_KEY_ID or settings.AWS_SECRET_ACCESS_KEY:
                if not (settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY):
                    raise StorageError("AWS 접근 키와 비밀 키를 함께 설정해주세요.")
                credentials = {"aws_access_key_id": settings.AWS_ACCESS_KEY_ID,
                               "aws_secret_access_key": settings.AWS_SECRET_ACCESS_KEY}
                if settings.AWS_SESSION_TOKEN:
                    credentials["aws_session_token"] = settings.AWS_SESSION_TOKEN
            client = boto3.client("s3", region_name=settings.AWS_REGION or None,
                                  config=Config(connect_timeout=5, read_timeout=60,
                                                retries={"mode": "standard", "max_attempts": 3}),
                                  **credentials)
        self.client = client
        required = settings.S3_REQUIRE_VERSIONING if require_versioning is None else require_versioning
        if required and self._call("get_bucket_versioning").get("Status") != "Enabled":
            raise StorageError("S3 버킷의 버전 관리를 Enabled로 설정해주세요.")

    def _call(self, operation: str, **kwargs):
        try:
            return getattr(self.client, operation)(Bucket=self.bucket, **kwargs)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            key = kwargs.get("Key", "")
            if code in _MISSING:
                raise FileNotFoundError(key) from exc
            if code in {"PreconditionFailed", "412"}:
                raise FileExistsError(key) from exc
            raise StorageError(f"S3 {operation} 실패 ({code})") from exc
        except BotoCoreError as exc:
            raise StorageError(f"S3 {operation} 연결 실패") from exc

    def _encryption(self) -> dict:
        if self.kms_key_id:
            return {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": self.kms_key_id}
        return {"ServerSideEncryption": "AES256"}

    def save(self, key: str, data: BinaryIO) -> int:
        key = validate_key(key)
        # non-seekable 스트림도 수용하고 큰 파일은 메모리 대신 OS 임시 파일로 넘긴다.
        with SpooledTemporaryFile(max_size=8 * 1024 * 1024) as prepared:
            size = 0
            for chunk in iter_chunks(data):
                prepared.write(chunk)
                size += len(chunk)
            prepared.seek(0)
            self._call("put_object", Key=key, Body=prepared, ContentLength=size,
                       IfNoneMatch="*", **self._encryption())
        return size

    @contextmanager
    def open(self, key: str) -> Generator[Path]:
        key = validate_key(key)
        response = self._call("get_object", Key=key)
        body = response["Body"]
        try:
            directory = mkdtemp(prefix="document-s3-")
            try:
                path = Path(directory) / PurePosixPath(key).name
                with path.open("xb") as output:
                    for chunk in iter_chunks(body):
                        output.write(chunk)
                yield path
            finally:
                _remove_download(directory)
        except BotoCoreError as exc:
            raise StorageError("S3 파일 다운로드 실패") from exc
        finally:
            body.close()

    def _copy(self, src: str, dst: str) -> tuple[dict, dict]:
        src, dst = validate_key(src), validate_key(dst)
        if src == dst:
            if not self.exists(src):
                raise FileNotFoundError(src)
            raise FileExistsError(dst)
        source = self._call("head_object", Key=src)
        copy_source = {"Bucket": self.bucket, "Key": src}
        if source.get("VersionId"):
            copy_source["VersionId"] = source["VersionId"]
        result = self._call("copy_object", Key=dst, CopySource=copy_source,
                            CopySourceIfMatch=source["ETag"], IfNoneMatch="*", **self._encryption())
        return source, result

    def copy(self, src: str, dst: str) -> None:
        self._copy(src, dst)

    def move(self, src: str, dst: str) -> None:
        source, result = self._copy(src, dst)
        try:
            self.delete(src)
        except OSError:
            # 복사본을 보존하면서 가능하면 이동 전 상태로 복구한다.
            try:
                if not self.exists(src):
                    with self.open(dst) as path, path.open("rb") as stream:
                        self.save(src, stream)
                if self._call("head_object", Key=src)["ETag"] == source["ETag"]:
                    version = result.get("VersionId")
                    if version:
                        self._call("delete_object", Key=dst, VersionId=version)
                    else:
                        self.delete(dst)
            except OSError:
                logger.exception("S3 이동 복구 실패: src=%s dst=%s (복사본 보존)", src, dst)
            raise

    def delete(self, key: str) -> None:
        key = validate_key(key)
        # Prefix는 유사한 이름도 포함하므로 정확히 같은 키만 삭제한다.
        objects = []
        paginator = self.client.get_paginator("list_object_versions")
        try:
            for page in paginator.paginate(Bucket=self.bucket, Prefix=key):
                objects.extend({"Key": key, "VersionId": item["VersionId"]}
                               for item in page.get("Versions", []) + page.get("DeleteMarkers", [])
                               if item["Key"] == key)
        except (ClientError, BotoCoreError) as exc:
            raise StorageError("S3 파일 버전 목록 조회 실패") from exc
        for start in range(0, len(objects), 1000):
            result = self._call("delete_objects", Delete={"Objects": objects[start:start + 1000], "Quiet": True})
            if result.get("Errors"):
                raise StorageError("S3 파일 버전 일부를 삭제하지 못했습니다.")

    def exists(self, key: str) -> bool:
        key = validate_key(key)
        try:
            self._call("head_object", Key=key)
        except FileNotFoundError:
            return False
        return True

    def list_keys(self, prefix: str) -> list[str]:
        prefix = validate_key(prefix) + "/"
        keys = set()
        try:
            paginator = self.client.get_paginator("list_object_versions")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                keys.update(item["Key"] for item in page.get("Versions", []) + page.get("DeleteMarkers", [])
                            if item["Key"].startswith(prefix))
        except (ClientError, BotoCoreError) as exc:
            raise StorageError("S3 디렉터리 파일 버전 목록 조회 실패") from exc
        return sorted(keys)
