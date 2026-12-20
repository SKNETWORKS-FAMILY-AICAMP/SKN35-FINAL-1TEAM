"""원본 업로드, 가드레일 및 중복 문서 확인."""

import hashlib
import json
import logging
import time
import unicodedata
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import anyio
from fastapi import UploadFile
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    ConflictError,
    ContentTooLargeError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.core.redis_keys import UPLOAD_REGISTRY, upload_key
from app.documents import repository as doc_repo
from app.documents import storage_service, workflow_state
from app.documents.schemas import (
    DocumentUploadResponse,
    DuplicateDocument,
)
from app.organizations.models import User
from app.projects import repository as project_repo
from app.safety.guardrails.doc_guard.file_guard import (
    MAX_FILE_SIZE,
    check_file,
    check_filename,
)
from app.safety.guardrails.virus import make_scanner
from app.storage.keys import company_key

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024
UPLOAD_TTL = 24 * 60 * 60


def normalize_nfc(name: str) -> str:
    # macOS는 파일명을 자모가 풀린 NFD로 보내 같은 이름도 다른 문자열이 된다. 저장·비교는 NFC로 맞춘다
    return unicodedata.normalize("NFC", name)


def _name_key(name: str) -> str:
    # 같은 이름 판정: 확장자를 빼고(docx를 pdf로 바꿔 올리는 경우) NFC·대소문자를 맞춘다
    return normalize_nfc(Path(name).stem).casefold().strip()


async def _find_duplicates(
    db: AsyncSession, project_id: int, current_user: User, filename: str, file_hash: str
) -> list[DuplicateDocument]:
    """같은 파일(바이트 해시)이나 같은 이름의 문서를 찾는다. 경고용이라 막지 않는다."""
    target = _name_key(filename)
    found: dict[int, DuplicateDocument] = {}
    rows = await doc_repo.list_duplicate_candidates(db, current_user, project_id)
    for document, version, team_name, is_pending in rows:
        reasons = []
        if version.file_hash and version.file_hash == file_hash:
            reasons.append("SAME_FILE")
        # 이름은 문서의 현재 이름으로 본다: HEAD가 있으면 HEAD, 첫 승인 전이면 승인 대기 버전
        is_head = document.head_version_id == version.version_id
        if (is_head or document.head_version_id is None) and _name_key(version.name) == target:
            reasons.append("SAME_NAME")
        if not reasons:
            continue
        item = found.get(document.document_id)
        if item is None:
            found[document.document_id] = DuplicateDocument(
                document_id=document.document_id,
                name=version.name,
                team=team_name or "PM 문서",
                project_team_id=version.project_team_id,
                version_number=version.version_number if is_head else None,
                pending=bool(is_pending),
                reasons=reasons,
            )
            continue
        # 같은 문서의 HEAD와 승인 대기 버전이 둘 다 걸리면 하나로 합친다
        item.reasons = sorted(set(item.reasons) | set(reasons))
        item.pending = item.pending or bool(is_pending)
        if is_head:
            item.name = version.name
            item.version_number = version.version_number
    return list(found.values())


async def _safe_duplicates(*args) -> list[DuplicateDocument]:
    # 경고용 조회라 실패해도 업로드는 그대로 성공시킨다
    try:
        return await _find_duplicates(*args)
    except Exception:
        logger.exception("중복 문서 조회 실패")
        return []


async def _save_uploaded_file(
    file: UploadFile, key: str, filename: str
) -> tuple[int, str]:
    """OS 임시 파일에서 크기·가드레일 검사 후 FileStorage로 영구 저장한다."""
    await file.seek(0)

    def save():
        with TemporaryDirectory(prefix="document-upload-") as directory:
            path = Path(directory) / f"upload{Path(filename).suffix.lower()}"
            size = 0
            digest = hashlib.sha256()
            with path.open("xb") as output:
                while chunk := file.file.read(CHUNK_SIZE):
                    size += len(chunk)
                    if size > MAX_FILE_SIZE:
                        raise ContentTooLargeError(
                            "파일 크기는 50MB를 초과할 수 없습니다."
                        )
                    digest.update(chunk)
                    output.write(chunk)
            scanner = make_scanner(
                settings.CLAMAV_ENABLED, settings.CLAMAV_HOST, settings.CLAMAV_PORT
            )
            check_file(path, filename, scanner, max_size=MAX_FILE_SIZE)
            with path.open("rb") as stream:
                storage_service.get_storage().save(key, stream)
            return size, digest.hexdigest()

    try:
        return await anyio.to_thread.run_sync(save)
    except FileExistsError as exc:
        raise ConflictError("동일한 저장 파일이 이미 존재합니다.") from exc
    except (OSError, RuntimeError) as exc:
        raise ServiceUnavailableError("문서 파일을 저장할 수 없습니다.") from exc


async def validate_document_upload(
    db: AsyncSession, project_id: int, current_user: User
) -> None:
    """파일 수신 전 준비 단계와 실제 저장 단계에서 같은 업로드 권한을 검사한다."""
    project = await project_repo.get_company_project(
        db, project_id, current_user.company_id
    )
    if project is None:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")
    if await project_repo.get_project_member(db, project_id, current_user.user_id) is None:
        raise ForbiddenError("프로젝트 멤버만 문서를 업로드할 수 있습니다.")


async def upload_document_file(
    db: AsyncSession,
    file: UploadFile,
    project_id: int,
    current_user: User,
    *,
    upload_id: str | None = None,
) -> DocumentUploadResponse:
    """웹·MCP 공통 업로드. temp 저장을 확인한 뒤에만 업로드 ID와 파싱 작업을 등록한다."""
    saved_key = None
    try:
        await validate_document_upload(db, project_id, current_user)
        filename = check_filename(normalize_nfc(file.filename or ""))
        upload_id = upload_id or uuid4().hex
        stored_filename = f"{upload_id}{Path(filename).suffix.lower()}"
        key = company_key(current_user.company_id, "temp", stored_filename)
        # 파싱 작업 전송에 실패하거나 저장 직후 서버가 중단되어도 정리 대상에서 빠지지 않는다.
        try:
            await workflow_state.redis_client.zadd(UPLOAD_REGISTRY, {key: time.time()}, nx=True)
        except RedisError as exc:
            raise ServiceUnavailableError("업로드 정리 정보를 저장할 수 없습니다.") from exc
        size, file_hash = await _save_uploaded_file(file, key, filename)
        saved_key = key
        # attached_upload의 임시 스트림이 닫힌 뒤에도 워커가 같은 저장 키로 원본을 읽어야 한다.
        # S3 모드에서는 put_object 완료 후 head_object로 확인하며, 저장 실패 시 작업을 보내지 않는다.
        if not await storage_service.storage_call("exists", key):
            raise ServiceUnavailableError("업로드 원본의 저장을 확인하지 못했습니다. 다시 업로드해주세요.")
        logger.info(
            "문서 업로드 저장 완료: backend=%s upload_id=%s storage_key=%s bytes=%s",
            storage_service.get_storage().name, upload_id, key, size,
        )
        record = {
            "user_id": current_user.user_id,
            "company_id": current_user.company_id,
            "project_id": project_id,
            "filename": filename,
            "stored_filename": stored_filename,
            "storage_key": key,
            "file_hash": file_hash,
            "file_size": size,
        }
        try:
            await workflow_state.redis_client.set(
                upload_key(upload_id), json.dumps(record), ex=UPLOAD_TTL
            )
        except RedisError as exc:
            raise ServiceUnavailableError("업로드 정보를 저장할 수 없습니다.") from exc
        # 사용자가 문서·승인자를 고르는 동안 미리 파싱한다. 최적화라 등록에 실패해도 분석 때 워커가 다시 한다
        await workflow_state.send_task(workflow_state.PREPARE_TASK, key, file_hash)
        return DocumentUploadResponse(
            upload_id=upload_id,
            original_filename=filename,
            file_size=size,
            duplicates=await _safe_duplicates(
                db, project_id, current_user, filename, file_hash
            ),
        )
    except Exception:
        if saved_key is not None:
            await storage_service.storage_call("delete", saved_key)
        raise
    finally:
        await file.close()


async def load_uploaded_file(
    upload_id: str, project_id: int, current_user: User
) -> dict:
    """분석 시 원본을 복제하지 않고 본인 업로드의 저장 키와 메타데이터를 읽는다."""
    try:
        raw = await workflow_state.redis_client.get(upload_key(upload_id))
    except RedisError as exc:
        raise ServiceUnavailableError("업로드 정보를 조회할 수 없습니다.") from exc
    if raw is None:
        raise NotFoundError("업로드 파일이 없거나 만료되었습니다. 다시 업로드해주세요.")
    record = json.loads(raw)
    if (
        record["company_id"] != current_user.company_id
        or record["project_id"] != project_id
    ):
        raise NotFoundError("업로드 파일을 찾을 수 없습니다.")
    if record["user_id"] != current_user.user_id:
        raise ForbiddenError("본인이 업로드한 파일만 제출할 수 있습니다.")
    record["storage_key"] = storage_service.resolve_document_key(
        record["storage_key"], current_user.company_id, area="temp"
    )
    return record


async def get_uploaded_document_info(
    db: AsyncSession, upload_id: str, project_id: int, current_user: User
) -> DocumentUploadResponse:
    """분석 재개 시 현재 프로젝트 권한과 업로드 소유권 및 원본 존재 여부를 검사한다."""
    await validate_document_upload(db, project_id, current_user)
    record = await load_uploaded_file(upload_id, project_id, current_user)
    if not await storage_service.storage_call("exists", record["storage_key"]):
        raise NotFoundError("분석할 업로드 파일을 찾을 수 없습니다. 다시 업로드해주세요.")
    return DocumentUploadResponse(
        upload_id=upload_id,
        original_filename=record["filename"],
        file_size=record["file_size"],
    )
