"""파일 저장소. .env의 STORAGE_BACKEND로 구현체를 고른다.

    STORAGE_BACKEND=local (기본, 비어 있어도 local) → LocalStorage (LOCAL_STORAGE_DIR, 비면 backend/storage)
    STORAGE_BACKEND=s3                             → S3Storage (S3_BUCKET, AWS_REGION)

서비스 코드와 Celery 작업은 구현체를 직접 만들지 말고 get_storage()만 쓴다.
"""

from functools import lru_cache

from app.storage.base import FileStorage, InvalidStorageKey, StorageError, validate_key

__all__ = ["FileStorage", "InvalidStorageKey", "StorageError", "get_storage", "validate_key"]


@lru_cache(maxsize=1)
def get_storage() -> FileStorage:
    from app.core.config import settings

    backend = (settings.STORAGE_BACKEND or "local").strip().lower()
    if backend == "local":
        from app.storage.local import LocalStorage

        return LocalStorage(settings.LOCAL_STORAGE_DIR or None)
    if backend == "s3":
        try:
            from app.storage.s3 import S3Storage
        except ModuleNotFoundError as exc:
            raise RuntimeError(
                "STORAGE_BACKEND=s3 이지만 app/storage/s3.py(S3Storage)나 boto3가 없습니다."
            ) from exc
        return S3Storage()
    raise RuntimeError(f"알 수 없는 STORAGE_BACKEND 값입니다: {backend!r} (local 또는 s3)")
