"""문서 저장소 호출, 키 검증 및 원본 무결성 검증."""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

import anyio

from app.core.config import settings
from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.storage import InvalidStorageKey, get_storage
from app.storage.base import file_sha256
from app.storage.keys import document_key

logger = logging.getLogger(__name__)


def resolve_document_key(key: str, company_id: int, *, area: str | None = None) -> str:
    try:
        return document_key(
            key,
            company_id,
            area=area,
            legacy_local=(settings.STORAGE_BACKEND or "local").strip().lower()
            == "local",
        )
    except InvalidStorageKey as exc:
        raise AppError("허용되지 않은 문서 저장 경로입니다.") from exc


async def storage_call(method: str, *args):
    try:
        return await anyio.to_thread.run_sync(
            lambda: getattr(get_storage(), method)(*args)
        )
    except FileNotFoundError as exc:
        raise NotFoundError("저장된 문서 파일을 찾을 수 없습니다.") from exc
    except FileExistsError as exc:
        raise ConflictError("동일한 저장 파일이 이미 존재합니다.") from exc
    except (OSError, RuntimeError) as exc:
        logger.exception("파일 저장소 처리 실패: %s", method)
        raise ServiceUnavailableError("파일 저장소를 사용할 수 없습니다.") from exc


@asynccontextmanager
async def open_storage(key: str):
    try:
        context = await anyio.to_thread.run_sync(lambda: get_storage().open(key))
        path = await anyio.to_thread.run_sync(context.__enter__)
    except FileNotFoundError as exc:
        raise NotFoundError("저장된 문서 파일을 찾을 수 없습니다.") from exc
    except (OSError, RuntimeError) as exc:
        raise ServiceUnavailableError("문서 파일을 읽을 수 없습니다.") from exc
    try:
        yield path
    finally:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(lambda: context.__exit__(None, None, None))


async def verify_file_hash(path: Path, expected_hash: str) -> None:
    try:
        actual = await anyio.to_thread.run_sync(file_sha256, path)
    except FileNotFoundError as exc:
        raise NotFoundError("분석할 업로드 파일을 찾을 수 없습니다.") from exc
    except OSError as exc:
        raise ServiceUnavailableError("업로드 파일을 확인할 수 없습니다.") from exc
    if actual != expected_hash:
        raise ConflictError(
            "분석한 파일과 업로드 원본이 다릅니다. 다시 업로드해주세요."
        )
