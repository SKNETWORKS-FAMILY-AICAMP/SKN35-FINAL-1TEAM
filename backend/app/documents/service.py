import hashlib
import json
import logging
import secrets
import time
import unicodedata
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from uuid import uuid4

import anyio
from fastapi import UploadFile
from fastapi.responses import FileResponse
from redis.exceptions import RedisError, WatchError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.core.config import settings
from app.core.document_workflow import (
    IMPACT_TASK,
    MINOR_POLICY_VERSION,
    format_change_text,
    ready_flags,
    stored_change_rows,
    with_embedding_status,
)
from app.core.document_workflow import (
    is_minor as _is_minor,
)
from app.core.enums import (
    YN,
    AnalysisStatus,
    ApprovalMode,
    ApprovalStatus,
    DocumentGrade,
    ProjectMemberRole,
)
from app.core.exceptions import (
    AppError,
    ConflictError,
    ContentTooLargeError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.core.redis_keys import PROMOTION_REGISTRY, UPLOAD_REGISTRY, upload_key
from app.core.redis_keys import analysis_key as _analysis_key
from app.db.redis import redis_client
from app.documents import repository as doc_repo
from app.documents.models import VersionTeamImpact
from app.documents.schemas import (
    ApprovalApproverUpdateRequest,
    ApprovalApproverUpdateResponse,
    ApprovalRequest,
    ApprovalRequestResponse,
    DocumentAnalysisRequest,
    DocumentAnalysisResult,
    DocumentAnalysisStartResponse,
    DocumentApprovalPolicyRequest,
    DocumentApproveResponse,
    DocumentImpactResult,
    DocumentRejectResponse,
    DocumentReviewIssue,
    DocumentReviewResult,
    DocumentSummary,
    DocumentUploadResponse,
    DocumentVersionAnalysisResult,
    DuplicateDocument,
    ImpactTeamsUpdateRequest,
    ImpactTeamsUpdateResponse,
    PendingApprovalRequest,
)
from app.notifications import service as notification_service
from app.notifications.schemas import ImpactNotificationTargets
from app.organizations.models import User
from app.projects import repository as project_repo
from app.projects.service import can_approve, can_upload, get_my_project
from app.safety.guardrails.doc_guard.file_guard import (
    MAX_FILE_SIZE,
    check_file,
    check_filename,
)
from app.safety.guardrails.virus import make_scanner
from app.storage import InvalidStorageKey, get_storage
from app.storage.base import file_sha256
from app.storage.keys import company_key, document_key
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)
CHUNK_SIZE = 1024 * 1024
UPLOAD_TTL = 24 * 60 * 60
# 승인 요청 전 분석 기록. 승인 요청하면 DB(document_version)에 옮겨지므로 업로드와 같은 수명
ANALYSIS_TTL = 24 * 60 * 60
# DB에 저장하는 분석 스냅샷 형식의 버전.
ANALYSIS_SCHEMA_VERSION = 1


async def _save_analysis(
    version_id: int, record: dict, *, create: bool = False, persist: bool = False
) -> bool:
    """create: 새 기록 (만료 ANALYSIS_TTL). persist: 만료를 없앤다 (승인 요청 뒤에는 취소·조회가 이 기록을 쓴다).
    둘 다 아니면 남은 만료 시간을 유지한다."""
    try:
        saved = await redis_client.set(
            _analysis_key(version_id),
            json.dumps(record, ensure_ascii=False),
            nx=create,
            ex=ANALYSIS_TTL if create else None,
            keepttl=not (create or persist),
        )
    except RedisError as exc:
        raise ServiceUnavailableError("문서 분석 저장소에 연결할 수 없습니다.") from exc
    return bool(saved)


async def _load_owned_analysis(db: AsyncSession, version_id: int, current_user: User) -> dict:
    try:
        raw = await redis_client.get(_analysis_key(version_id))
    except RedisError as exc:
        raise ServiceUnavailableError("문서 분석 저장소에 연결할 수 없습니다.") from exc
    if raw is None:
        raise NotFoundError("문서 분석 정보를 찾을 수 없습니다.")
    record = json.loads(raw)
    if record["company_id"] != current_user.company_id:
        raise NotFoundError("문서 분석 정보를 찾을 수 없습니다.")
    if record["user_id"] != current_user.user_id:
        raise ForbiddenError("제출자만 분석 결과와 승인 요청을 처리할 수 있습니다.")
    # 영속화된 제출의 Redis 분석 결과도 HEAD 논리 삭제 이후에는 열람할 수 없다.
    document_id = record.get("document_id") or record.get("approval_response", {}).get("document_id")
    if document_id is None and "approval_request" in record:
        saved = await doc_repo.get_version_by_analysis_id(db, version_id)
        if saved is not None:
            document_id = saved.document_id
    if document_id is not None:
        document = await doc_repo.get_document(db, document_id)
        if document is None or (document.is_deleted == YN.Y and document.head_version_id is not None):
            raise NotFoundError("문서를 찾을 수 없습니다.")
    return record


async def _validate_submission(
    db: AsyncSession,
    project_id: int,
    team_id: int | None,
    approver_id: int,
    document_id: int | None,
    base_version_id: int | None,
    current_user: User,
):
    """분석 시작과 최종 저장 시 권한·기준 HEAD를 각각 확인한다. DB 쓰기는 하지 않는다."""
    project = await project_repo.get_company_project(db, project_id, current_user.company_id)
    if project is None:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")
    member = await project_repo.get_project_member(db, project_id, current_user.user_id)
    if member is None or not can_upload(project, member, team_id):
        raise ForbiddenError(
            "소유 팀 문서만 새 버전을 올릴 수 있습니다. 다른 팀 문서는 소유 팀 PL에게 요청하세요."
        )
    if team_id is not None:
        team = await project_repo.get_project_team(db, project_id, team_id)
        if team is None:
            raise NotFoundError("프로젝트 팀을 찾을 수 없습니다.")
    elif document_id is None and member.role != ProjectMemberRole.PM:
        raise ForbiddenError("PM만 팀 없이 문서를 제출할 수 있습니다.")
    document = None
    if document_id is not None:
        document = await doc_repo.get_document_for_update(db, document_id)
        if (
            document is None
            or document.is_deleted == YN.Y
            or document.project_id != project_id
        ):
            raise NotFoundError("문서를 찾을 수 없습니다.")
        base = await doc_repo.get_version(db, base_version_id)
        if base is None or base.document_id != document_id:
            raise AppError("기준 버전이 해당 문서의 버전이 아닙니다.")
        if base.project_team_id != team_id:
            raise ForbiddenError("문서 소유 팀이 일치하지 않습니다.")
        if document.head_version_id != base.version_id or base.version_number is None:
            raise ConflictError("현재 승인된 HEAD와 기준 버전이 다릅니다.")
        if await doc_repo.has_pending_approval(db, document_id):
            raise ConflictError("이미 승인 대기 중인 버전이 있습니다.")

    approver = await project_repo.get_project_member_by_id(db, project_id, approver_id)
    if approver is None:
        raise NotFoundError("프로젝트 승인자를 찾을 수 없습니다.")

    # 프론트는 SKIP도 본인의 멤버 ID를 보낸다. 클라이언트의 역할/모드를 믿지않고 잠근 문서의 DB 정책으로만 승인 생략 여부를 판정한다.
    skip = document is not None and document.need_approval == YN.N
    self_approval = approver.project_member_id == member.project_member_id

    if self_approval and member.role == ProjectMemberRole.MEMBER and not skip:
        raise ForbiddenError("MEMBER는 본인을 승인자로 지정할 수 없습니다.")

    if not (skip and self_approval) and not can_approve(project, approver, member):
        raise ForbiddenError("선택한 멤버에게 이 제출의 승인 권한이 없습니다.")

    return document, member, approver


def _nfc(name: str) -> str:
    # macOS는 파일명을 자모가 풀린 NFD로 보내 같은 이름도 다른 문자열이 된다. 저장·비교는 NFC로 맞춘다
    return unicodedata.normalize("NFC", name)


def _name_key(name: str) -> str:
    # 같은 이름 판정: 확장자를 빼고(docx를 pdf로 바꿔 올리는 경우) NFC·대소문자를 맞춘다
    return _nfc(Path(name).stem).casefold().strip()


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


def _document_key(key: str, company_id: int, *, area: str | None = None) -> str:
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


async def _storage_call(method: str, *args):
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
async def _open_storage(key: str):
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
                get_storage().save(key, stream)
            return size, digest.hexdigest()

    try:
        return await anyio.to_thread.run_sync(save)
    except FileExistsError as exc:
        raise ConflictError("동일한 저장 파일이 이미 존재합니다.") from exc
    except (OSError, RuntimeError) as exc:
        raise ServiceUnavailableError("문서 파일을 저장할 수 없습니다.") from exc


async def _verify_file_hash(path: Path, expected_hash: str) -> None:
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


def _submitted_temp_key(record: dict, company_id: int) -> str:
    return _document_key(record["file_path"], company_id, area="temp")


# 문서 파이프라인 Celery 작업 (app/worker/tasks/documents.py). 이름으로 보내서 API 프로세스는 파서·모델을 불러오지 않는다.
PREPARE_TASK = "documents.prepare_upload"
ANALYZE_TASK = "documents.analyze_version"
# 영향 팀 판정 작업 (app/worker/tasks/impact.py). 판정이 실패했을 때 제출자가 다시 시도하면 다시 등록한다
# 판정 다시 시도 횟수 상한. 시간 초과는 같은 입력이면 또 넘기 쉬워서 많이 열어 두지 않는다
IMPACT_RETRY_LIMIT = 2
EMBED_TASK = "documents.embed_version"
ENQUEUE_FAILED_MESSAGE = "분석을 시작하지 못했습니다. 잠시 후 다시 시도해주세요."


async def _send_task(name: str, *args) -> bool:
    """작업을 큐에 넣는다. 브로커(Redis) 호출이 동기라 스레드에서 보낸다. 실패하면 False."""
    try:
        await anyio.to_thread.run_sync(
            lambda: celery_app.send_task(name, args=list(args))
        )
        return True
    except Exception:
        logger.exception("작업 등록 실패: %s", name)
        return False


async def _run_document_analysis(record: dict) -> DocumentAnalysisResult:
    """분석은 워커가 한다. 여기서는 대기 상태만 만들고, 분석 ID로 기록을 저장한 뒤 _start_analysis_task로 등록한다.
    워커는 기록의 file_path·file_hash(제출 파일)와 head(현재 HEAD)를 읽어 비교하고, 같은 기록의 result를 갱신한다
    (PENDING → RUNNING → COMPLETED/FAILED). 본문 해시는 record["content"]에 넣는다."""
    return DocumentAnalysisResult(
        version_id=0, status=AnalysisStatus.PENDING, placeholder=False
    )


async def _head_source(
    db: AsyncSession, base_version_id: int | None, company_id: int
) -> dict | None:
    """워커가 비교할 HEAD 파일. _validate_submission이 기준 버전 = HEAD를 이미 확인했다. 새 문서면 None."""
    if base_version_id is None:
        return None
    head = await doc_repo.get_version(db, base_version_id)
    if head is None or not head.s3_path:
        raise NotFoundError("기준 버전 원본을 찾을 수 없습니다.")
    return {
        "storage_key": _document_key(head.s3_path, company_id),
        "file_hash": head.file_hash,
        "label": f"v{head.version_number}",
        "document_grade": head.document_grade.value,
    }


async def _impact_input(
    db: AsyncSession,
    *,
    project_id: int,
    owner_team_id: int | None,
    document_id: int | None,
    document_name: str,
    team_private: bool,
    company_id: int,
) -> dict:
    """영향 팀 판정 재료 (워커 app/worker/tasks/impact.py가 DB 없이 쓴다). 팀 정보와 팀 소유 HEAD 문서."""
    teams = await project_repo.get_project_teams(db, project_id)
    versions = await doc_repo.list_team_head_versions(db, project_id)
    return {
        "document_name": document_name,
        "owner_team_id": owner_team_id,
        "document_team_private": team_private,
        "teams": [
            {
                "team_id": team.project_team_id,
                "name": team.name,
                "description": team.description or "",
                "keywords": list(team.keywords or []),
            }
            for team in teams
        ],
        "team_documents": [
            {
                "team_id": version.project_team_id,
                "name": version.name,
                "storage_key": _document_key(version.s3_path, company_id),
                "file_hash": version.file_hash,
                "team_private": version.document_grade == DocumentGrade.TEAM_PRIVATE,
            }
            for version in versions
            if version.document_id != document_id  # 바뀌는 문서 자신은 뺀다
        ],
    }


async def _start_analysis_task(version_id: int, record: dict) -> DocumentAnalysisResult:
    """분석 기록을 저장한 "뒤에" 등록한다 (워커가 기록을 읽으므로). 등록하지 못하면 FAILED로 바꿔 둔다."""
    if await _send_task(ANALYZE_TASK, version_id):
        return DocumentAnalysisResult.model_validate(record["result"])
    failed = DocumentAnalysisResult(
        version_id=version_id,
        status=AnalysisStatus.FAILED,
        error=ENQUEUE_FAILED_MESSAGE,
        placeholder=False,
    )
    # 브로커 응답만 유실된 경우 이미 워커가 시작했을 수 있다. 대기 상태만 실패로 전환한다.
    key = _analysis_key(version_id)
    try:
        async with redis_client.pipeline() as pipe:
            while True:
                try:
                    await pipe.watch(key)
                    raw = await pipe.get(key)
                    if raw is None:
                        return failed
                    current = json.loads(raw)
                    if current["result"]["status"] != AnalysisStatus.PENDING:
                        return DocumentAnalysisResult.model_validate(current["result"])
                    current["result"] = failed.model_dump(by_alias=True)
                    pipe.multi()
                    pipe.set(key, json.dumps(current, ensure_ascii=False), keepttl=True)
                    await pipe.execute()
                    return failed
                except WatchError:
                    continue
    except RedisError as exc:
        raise ServiceUnavailableError("문서 분석 저장소에 연결할 수 없습니다.") from exc


async def _judge_document_impact(record: dict) -> DocumentImpactResult:
    """대기 상태만 만든다. 분석이 끝나면 워커(impact.summarize, impact.judge)가 record["impact"]를 채운다
    (placeholder=False). 판정 재료는 record["impact_input"]."""
    return DocumentImpactResult(placeholder=True)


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
        filename = check_filename(_nfc(file.filename or ""))
        upload_id = upload_id or uuid4().hex
        stored_filename = f"{upload_id}{Path(filename).suffix.lower()}"
        key = company_key(current_user.company_id, "temp", stored_filename)
        # 파싱 작업 전송에 실패하거나 저장 직후 서버가 중단되어도 정리 대상에서 빠지지 않는다.
        try:
            await redis_client.zadd(UPLOAD_REGISTRY, {key: time.time()}, nx=True)
        except RedisError as exc:
            raise ServiceUnavailableError("업로드 정리 정보를 저장할 수 없습니다.") from exc
        size, file_hash = await _save_uploaded_file(file, key, filename)
        saved_key = key
        # attached_upload의 임시 스트림이 닫힌 뒤에도 워커가 같은 저장 키로 원본을 읽어야 한다.
        # S3 모드에서는 put_object 완료 후 head_object로 확인하며, 저장 실패 시 작업을 보내지 않는다.
        if not await _storage_call("exists", key):
            raise ServiceUnavailableError("업로드 원본의 저장을 확인하지 못했습니다. 다시 업로드해주세요.")
        logger.info(
            "문서 업로드 저장 완료: backend=%s upload_id=%s storage_key=%s bytes=%s",
            get_storage().name, upload_id, key, size,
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
            await redis_client.set(
                upload_key(upload_id), json.dumps(record), ex=UPLOAD_TTL
            )
        except RedisError as exc:
            raise ServiceUnavailableError("업로드 정보를 저장할 수 없습니다.") from exc
        # 사용자가 문서·승인자를 고르는 동안 미리 파싱한다. 최적화라 등록에 실패해도 분석 때 워커가 다시 한다
        await _send_task(PREPARE_TASK, key, file_hash)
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
            await _storage_call("delete", saved_key)
        raise
    finally:
        await file.close()


async def _load_uploaded_file(
    upload_id: str, project_id: int, current_user: User
) -> dict:
    """분석 시 원본을 복제하지 않고 본인 업로드의 저장 키와 메타데이터를 읽는다."""
    try:
        raw = await redis_client.get(upload_key(upload_id))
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
    record["storage_key"] = _document_key(
        record["storage_key"], current_user.company_id, area="temp"
    )
    return record


async def start_document_analysis(
    db: AsyncSession,
    body: DocumentAnalysisRequest,
    current_user: User,
):
    """업로드 원본으로 분석 기록을 만들고 기존 분석·요약·영향 팀 워커를 시작한다."""
    try:
        if body.name is not None and not body.name.strip():
            raise AppError("문서명은 1자 이상 255자 이하여야 합니다.")
        await _validate_submission(
            db,
            body.project_id,
            body.project_team_id,
            body.to_user_id,
            body.document_id,
            body.base_version_id,
            current_user,
        )
        if (
            body.project_team_id is None
            and body.document_grade == DocumentGrade.TEAM_PRIVATE
        ):
            raise AppError("팀 없는 PM 문서는 팀 내부 공개 범위를 사용할 수 없습니다.")
        upload_id = body.upload_id
        if upload_id is None:
            uploaded = await upload_document_file(
                db, body.file, body.project_id, current_user
            )
            upload_id = uploaded.upload_id
        upload = await _load_uploaded_file(upload_id, body.project_id, current_user)
        if await doc_repo.get_submission_by_upload_id(db, upload_id) is not None:
            raise ConflictError(
                "이미 승인 요청에 사용한 파일입니다. 새 파일을 업로드해주세요."
            )
        original_filename = upload["filename"]
        name = _nfc(body.name.strip() if body.name is not None else original_filename)
        if not name or len(name) > 255:
            raise AppError("문서명은 1자 이상 255자 이하여야 합니다.")
        stored_filename = upload["stored_filename"]
        key = upload["storage_key"]
        record = {
            "upload_id": upload_id,
            "user_id": current_user.user_id,
            "company_id": current_user.company_id,
            "project_id": body.project_id,
            "project_team_id": body.project_team_id,
            "to_user_id": body.to_user_id,
            "document_id": body.document_id,
            "base_version_id": body.base_version_id,
            "name": name,
            "document_grade": body.document_grade.value,
            "original_filename": original_filename,
            "stored_filename": stored_filename,
            "file_path": key,
            "file_size": upload["file_size"],
            "file_hash": upload["file_hash"],
            # 워커가 DB 없이 비교하도록 HEAD 파일을 같이 넣는다. 기준 버전은 HEAD와 같아야 하므로 base는 비운다
            "head": await _head_source(
                db, body.base_version_id, current_user.company_id
            ),
            "base": None,
            "impact_input": await _impact_input(
                db,
                project_id=body.project_id,
                owner_team_id=body.project_team_id,
                document_id=body.document_id,
                document_name=name,
                team_private=body.document_grade == DocumentGrade.TEAM_PRIVATE,
                company_id=current_user.company_id,
            ),
            "created_at": datetime.now(UTC).isoformat(),
            "analysis_queued_at": time.time(),
        }
        # JS Number의 정수 정밀도 범위 안에서 발급하는 Redis 전용 ID.
        # DB sequence는 승인 요청 전까지 사용하지 않는다.
        # ID가 겹쳐 다시 발급할 때는 동일한 접수 정보의 version_id만 바꾼다.
        if not await _storage_call("exists", key):
            raise NotFoundError("분석할 업로드 파일을 찾을 수 없습니다.")
        result = await _run_document_analysis(record)
        impact = await _judge_document_impact(record)
        for _ in range(5):
            version_id = secrets.randbits(52) or 1
            result = result.model_copy(update={"version_id": version_id})
            record["result"] = result.model_dump(by_alias=True)
            record["impact"] = impact.model_dump()
            if await _save_analysis(version_id, record, create=True):
                break
        else:
            raise ServiceUnavailableError(
                "분석 ID를 발급하지 못했습니다. 다시 시도해주세요."
            )
        result = await _start_analysis_task(version_id, record)
        return DocumentAnalysisStartResponse(
            version_id=version_id,
            document_id=body.document_id,
            status=result.status,
            original_filename=original_filename,
            stored_filename=stored_filename,
            file_path=record["file_path"],
            file_size=record["file_size"],
            user_id=current_user.user_id,
            project_id=body.project_id,
            placeholder=result.placeholder,
        )
    finally:
        if body.file is not None:
            await body.file.close()


def _has_analysis_snapshot(metadata: dict | None) -> bool:
    # 레거시 버전의 취소·반려 파일 정리 정보만 저장된 경우에는 분석 결과가 없다.
    return metadata is not None and (not metadata or bool(set(metadata) - {"canceled_storage_key", "rejected_storage_keys", "embedding"}))


async def get_document_analysis_result(
    db: AsyncSession, version_id: int, current_user: User
):
    # 이 경로의 ID는 Redis 분석 ID다. 제출 이후에는 영속화한 결과를 우선한다.
    saved = await doc_repo.get_version_by_analysis_id(db, version_id)
    if saved is not None and _has_analysis_snapshot(saved.analysis_metadata):
        result = await get_version_analysis(db, saved.version_id, current_user)
        return result.model_copy(update={"version_id": version_id})
    record = await _load_owned_analysis(db, version_id, current_user)
    await get_my_project(db, current_user, record["project_id"])
    return DocumentAnalysisResult.model_validate(record["result"])


async def _readable_version(db: AsyncSession, version_id: int, current_user: User):
    version = await doc_repo.get_version(db, version_id)
    if version is None:
        raise NotFoundError("문서 버전을 찾을 수 없습니다.")
    document = await doc_repo.get_document(db, version.document_id)
    if document is None:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    project = await project_repo.get_company_project(db, document.project_id, current_user.company_id)
    if project is None:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    member = await project_repo.get_project_member(
        db, document.project_id, current_user.user_id
    )
    if member is None:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    approval = await doc_repo.get_version_approval(db, version.version_id)
    participant = version.upload_user == member.project_member_id or (
        approval is not None
        and member.project_member_id in (approval.from_user_id, approval.to_user_id)
    )
    if document.is_deleted == YN.Y and not (
        document.head_version_id is None
        and approval is not None
        and approval.status == ApprovalStatus.CANCELED
        and participant
    ):
        raise NotFoundError("문서를 찾을 수 없습니다.")
    same_team = (
        version.project_team_id is not None
        and version.project_team_id == member.project_team_id
    )
    published = approval is not None and approval.status == ApprovalStatus.APPROVED
    if (
        not participant
        and not same_team
        and (not published or version.document_grade == DocumentGrade.TEAM_PRIVATE)
    ):
        raise ForbiddenError("이 버전의 분석 결과를 열람할 권한이 없습니다.")
    return document, version, approval


def _parser_info(metadata: dict) -> dict | None:
    """저장된 파서 정보 + 문단 수. 문단 수는 워커가 센 본문 해시 기록(content.paragraph_count)에 있다"""
    parser = metadata.get("parser")
    if parser is None:
        return None
    return {**parser, "paragraph_count": (metadata.get("content") or {}).get("paragraph_count")}


async def get_version_analysis(
    db: AsyncSession, version_id: int, current_user: User
) -> DocumentVersionAnalysisResult:
    """DB 버전 ID로 상세 정보와 저장 분석을 읽는다. Redis와 원본 파일은 조회하지 않는다."""
    document, version, approval = await _readable_version(db, version_id, current_user)
    if not _has_analysis_snapshot(version.analysis_metadata):
        raise NotFoundError("이 버전에는 저장된 분석 결과가 없습니다.")

    metadata = version.analysis_metadata
    detail = await doc_repo.get_version_detail(db, version_id)
    if detail is None:
        raise NotFoundError("문서 버전을 찾을 수 없습니다.")

    original_filename = metadata.get("original_filename")
    if original_filename is None and version.s3_path:
        original_filename = PurePosixPath(version.s3_path).name
    impact_teams, my_change_notification = await notification_service.get_version_impact(
        db, approval, version, document.project_id, current_user
    )
    impact_target_teams = await notification_service.get_impact_target_names(
        db, version, document.project_id
    )

    embedding = (metadata.get("embedding") or {}) if approval and approval.status == ApprovalStatus.APPROVED else {}
    if approval and approval.status == ApprovalStatus.APPROVED and not embedding and version.s3_path:
        embedding = {"status": "READY" if await doc_repo.version_has_chunks(db, version_id) else "PENDING"}
    return DocumentVersionAnalysisResult.model_validate(
        {
            "version_id": version.version_id,
            "document_id": document.document_id,
            "analysis_version_id": version.analysis_id,
            "approval_id": approval.approval_id if approval else None,
            "approval_status": approval.status if approval else None,
            "embedding_status": embedding.get("status"),
            "embedding_error": embedding.get("error"),
            "status": AnalysisStatus.COMPLETED,
            "changes": version.analysis_changes,
            "view": version.change_view,
            "summary": version.summary,
            "name": version.name,
            "team": detail.team or "PM 문서",
            "submitter": detail.submitter,
            "submitter_user_id": detail.submitter_user_id,
            "approver": detail.approver,
            "approver_user_id": detail.approver_user_id,
            "requested_at": approval.created_at if approval else None,
            "head_version_number": detail.head_version_number,
            "base_version_number": detail.base_version_number,
            "version_number": version.version_number,
            "document_grade": version.document_grade,
            "original_filename": original_filename,
            "file_ext": Path(original_filename).suffix.lstrip(".").upper()
            if original_filename is not None
            else None,
            "file_size": metadata.get("file_size"),
            "need_approval": document.need_approval,
            "is_self_approval": approval.is_self_approval if approval else None,
            "approval_mode": approval.approval_mode if approval else None,
            "reject_reason": approval.reject_reason if approval else None,
            "parser": _parser_info(metadata),
            "overwrite": metadata.get("overwrite"),
            "warnings": metadata.get("warnings", []),
            "pii": metadata.get("pii"),
            "minor": metadata.get("minor"),
            "placeholder": metadata.get("placeholder", False),
            "impact_teams": impact_teams,
            "my_change_notification": my_change_notification,
            "impact_target_teams": impact_target_teams,
        }
    )


# 과거 기록(다음 판정의 past_decisions)에 보여 줄 변경 문장 길이. 판정팀 합의: 근거 행 원문, 없으면 첫 변경 행, 200자
CHANGE_TEXT_CHARS = 200


def _judged_rows(record: dict) -> list[dict]:
    """판정에 넣은 변경 행 (워커 impact._rows와 같은 순서, 노이즈 행 제외 → 근거 번호 no는 이 목록의 1부터).
    새 문서는 분석 작업이 넣어 둔 new_document_rows. 그것도 없으면(배포 전 기록) 빈 목록."""
    return [row for row in stored_change_rows(record) or [] if not row.get("노이즈")]


def _change_text(row: dict) -> str:
    """판정 근거 문장을 관련 문단 검색과 같은 형식으로 보관한다."""
    text = format_change_text(*(str(row.get(key) or "") for key in ("위치", "항목", "이전 값", "이후 값")))
    return text.strip()[:CHANGE_TEXT_CHARS]


def _team_impact_rows(
    record: dict,
    version_id: int,
    team_ids: set[int],
    selected_ids: set[int],
    decided_by: int,
    exclude_reason: str = "",
) -> list[VersionTeamImpact]:
    """AI 판정(워커가 impact_log.judge.teams에 남긴 팀별 원본)과 사람이 확정한 값을 팀마다 한 줄로 만든다.
    판정이 실패했거나 LLM을 부르지 않았으면(바뀐 내용 없음 등) AI 제안이 없으므로 만들지 않는다.
    team_ids: 지금 프로젝트의 팀 (삭제된 팀은 빼고 쓴다). exclude_reason은 AI가 '있음'인데 사람이 뺀 팀에만 둔다."""
    if (record.get("impact") or {}).get("teamsError"):
        return []
    judge = (record.get("impact_log") or {}).get("judge") or {}
    if not judge.get("teams") or not judge.get("model"):
        return []
    locations = judge.get("change_locations") or {}
    judged_rows = _judged_rows(record)
    judged_at = judge.get("judged_at")
    now = datetime.now(UTC)
    rows = []
    for item in judge["teams"]:
        team_id = item["team_id"]
        if team_id not in team_ids:
            continue
        final = team_id in selected_ids
        evidence = dict(item.get("evidence") or {})
        evidence["change_locations"] = {
            str(no): locations[str(no)] for no in evidence.get("change_nos", []) if str(no) in locations
        }
        # 과거 기록용 변경 문장: 첫 근거 행, 근거가 없으면('추가' 기록은 AI가 '없음'이라 비어 있다) 첫 변경 행
        cited = [no for no in evidence.get("change_nos", []) if 1 <= no <= len(judged_rows)]
        source = judged_rows[cited[0] - 1] if cited else (judged_rows[0] if judged_rows else None)
        if source is not None and (text := _change_text(source)):
            evidence["change_text"] = text
        rows.append(VersionTeamImpact(
            version_id=version_id,
            project_team_id=team_id,
            ai_affected=YN.Y if item["affected"] else YN.N,
            ai_confidence=item["confidence"],
            ai_reason=item.get("reason") or None,
            ai_evidence=evidence,
            ai_source=item.get("source") or "llm",
            ai_model=str(judge["model"])[:100],
            ai_prompt_version=str(judge.get("prompt_version") or "")[:50],
            ai_prompt_hash=str(judge.get("prompt_hash") or "")[:8],
            ai_judged_at=datetime.fromisoformat(judged_at) if judged_at else now,
            final_affected=YN.Y if final else YN.N,
            decided_by=decided_by,
            decided_at=now,
            exclude_reason=(exclude_reason.strip() or None) if item["affected"] and not final else None,
        ))
    return rows


def _final_summary(record: dict, body: ApprovalRequest) -> list[str]:
    # 공백뿐인 수정본은 수정하지 않은 것으로 보고 AI 요약을 유지한다.
    override = [
        line.strip() for line in body.summaryOverride.splitlines() if line.strip()
    ]
    if override:
        return override
    return [
        line.strip()
        for line in record.get("impact", {}).get("summary", [])
        if line.strip()
    ]


async def get_document_impact_result(db: AsyncSession, version_id: int, current_user: User):
    record = await _load_owned_analysis(db, version_id, current_user)
    await get_my_project(db, current_user, record["project_id"])
    if record["result"]["status"] != AnalysisStatus.COMPLETED:
        raise ConflictError("문서 분석이 완료된 후 영향 팀 결과를 조회해주세요.")
    return DocumentImpactResult.model_validate(record["impact"])


async def retry_document_impact(db: AsyncSession, version_id: int, current_user: User) -> DocumentImpactResult:
    """실패한 영향 팀 판정을 다시 등록한다. 제출자 본인만, 승인 요청 전에만, IMPACT_RETRY_LIMIT번까지.
    LLM이 설정되지 않은 실패(not_configured)는 다시 해도 같으므로 받지 않는다."""
    record = await _load_owned_analysis(db, version_id, current_user)
    await get_my_project(db, current_user, record["project_id"])
    # 승인 요청과 같은 잠금: 다시 시도와 승인 요청이 겹치지 않게 하고, 연속 클릭도 한 번만 등록한다
    await doc_repo.lock_analysis_submission(db, version_id)
    record = await _load_owned_analysis(db, version_id, current_user)
    if record["result"]["status"] != AnalysisStatus.COMPLETED:
        raise ConflictError("문서 분석이 완료된 후 영향 팀 판정을 다시 시도해주세요.")
    if "approval_request" in record:
        raise ConflictError("이미 승인 요청을 보낸 제출입니다.")
    impact = record.get("impact") or {}
    error = impact.get("teamsError")
    if not impact.get("teamsReady") or error is None:
        raise ConflictError("다시 시도할 영향 팀 판정 실패가 없습니다.")
    if not impact.get("summaryReady"):
        # 요약 작업이 아직 이 기록을 쓰는 중이면 겹쳐 쓸 수 있다. 요약(수 초)이 끝난 뒤 받는다
        raise ConflictError("요약이 만들어진 뒤 다시 시도해주세요.")
    if error == "not_configured":
        raise ConflictError("영향 팀 판정 서비스가 설정되지 않아 다시 시도할 수 없습니다. 팀을 직접 선택해주세요.")
    retries = int(record.get("impact_retries") or 0)
    if retries >= IMPACT_RETRY_LIMIT:
        raise ConflictError("영향 팀 판정은 더 다시 시도할 수 없습니다. 팀을 직접 선택해주세요.")

    previous = json.loads(json.dumps(record))
    record["impact"] = {
        **impact,
        "impactTeams": [],
        "teamsReady": False,
        "teamsError": None,
        "placeholder": True,
    }
    record["impact_retries"] = retries + 1
    record.setdefault("impact_running", {}).pop("judge", None)
    record.setdefault("impact_dispatch", {})["judge"] = {"generation": retries + 1, "published_at": time.time()}
    record["impact_queued_at"] = time.time()
    # 멈춘 판정 정리(maintenance)가 만든 시각이 아니라 이 시각부터 재도록
    record["impact_retried_at"] = datetime.now(UTC).isoformat()
    log = record.get("impact_log") or {}
    log.pop("judge_error", None)
    record["impact_log"] = log
    await _save_analysis(version_id, record)
    if not await _send_task(IMPACT_TASK, version_id, retries + 1):
        await _save_analysis(version_id, previous)
        raise ServiceUnavailableError("영향 팀 판정을 다시 시작하지 못했습니다. 잠시 후 다시 시도해주세요.")
    return DocumentImpactResult.model_validate(record["impact"])


async def get_uploaded_document_info(
    db: AsyncSession, upload_id: str, project_id: int, current_user: User
) -> DocumentUploadResponse:
    """분석 재개 시 현재 프로젝트 권한과 업로드 소유권 및 원본 존재 여부를 검사한다."""
    await validate_document_upload(db, project_id, current_user)
    record = await _load_uploaded_file(upload_id, project_id, current_user)
    if not await _storage_call("exists", record["storage_key"]):
        raise NotFoundError("분석할 업로드 파일을 찾을 수 없습니다. 다시 업로드해주세요.")
    return DocumentUploadResponse(
        upload_id=upload_id,
        original_filename=record["filename"],
        file_size=record["file_size"],
    )


async def get_document_review_result(
    db: AsyncSession, version_id: int, current_user: User
) -> DocumentReviewResult:
    """웹 워커의 진행 상태와 사용자용 실패 정보를 승인 요청 없이 조회한다."""
    record = await _load_owned_analysis(db, version_id, current_user)
    await get_my_project(db, current_user, record["project_id"])
    result = DocumentReviewResult(
        analysis=DocumentAnalysisResult.model_validate(record["result"]),
        approval_requested="approval_response" in record,
        requires_document_read=record.get("document_id") is not None,
    )
    if result.analysis.status != AnalysisStatus.COMPLETED:
        return result
    result.impact = DocumentImpactResult.model_validate(record["impact"])
    log = record.get("impact_log") or {}
    for key, stage, label in (
        ("summary_error", "summary", "3줄 요약"),
        ("judge_error", "impact", "영향 팀 판정"),
    ):
        if not log.get(key):
            continue
        code = "not_configured" if log[key] == "no_api_key" else "generation_failed"
        if code == "not_configured":
            message = f"{label} 서비스가 설정되지 않았습니다. 관리자에게 설정을 확인해주세요."
        elif stage == "impact":
            message = "영향 팀 판정을 완료하지 못했습니다. 다시 시도하거나 알림 보낼 팀을 직접 선택해주세요."
        else:
            message = f"{label}을 완료하지 못했습니다. 대체 결과가 있으면 직접 확인해주세요."
        result.issues.append(DocumentReviewIssue(stage=stage, code=code, message=message))
    return result


async def request_document_approval(
    db: AsyncSession,
    version_id: int,
    body: ApprovalRequest,
    current_user: User,
):
    record = await _load_owned_analysis(db, version_id, current_user)
    if record["result"]["status"] != AnalysisStatus.COMPLETED:
        raise ConflictError("문서 분석이 완료된 후 승인 요청을 보내주세요.")
    promotion = None
    deliveries = []
    try:
        # 같은 Redis ID의 동시 요청을 DB 트랜잭션 잠금으로 직렬화한다.
        # Redis 저장 실패/응답 유실 후 재시도도 DB에서 확인해 중복 INSERT를 막는다.
        await doc_repo.lock_analysis_submission(db, version_id)
        record = await _load_owned_analysis(db, version_id, current_user)
        saved_version_id = record.get("approval_response", {}).get("version_id")
        existing = await doc_repo.get_submission_by_path(
            db, record["file_path"], saved_version_id, analysis_id=version_id
        )
        if existing is not None:
            document, version, approval = existing
            member = await project_repo.get_project_member(
                db, document.project_id, current_user.user_id
            )
            if member is None or version.upload_user != member.project_member_id:
                raise ForbiddenError("제출자만 승인 요청을 처리할 수 있습니다.")
            if record.get("approval_request") != body.model_dump():
                raise ConflictError("이미 다른 내용으로 승인 요청한 제출입니다.")
        else:
            team_private = record["document_grade"] == DocumentGrade.TEAM_PRIVATE
            minor = _is_minor(record)
            if minor and record.get("minor_policy_version") != MINOR_POLICY_VERSION:
                raise ConflictError("경미한 변경 판단 기준이 업데이트되었습니다. 문서를 다시 분석해주세요.")
            # 판정·요약이 끝나기 전에 보내면 영향 팀 0개·빈 요약으로 확정된다. 경미한 변경은 둘 다 쓰지 않는다.
            # 요약은 제출자가 직접 작성했으면 기다리지 않는다 (재시도 경로는 이미 확정된 제출이라 검사하지 않는다)
            if not minor:
                summary_ready, teams_ready = ready_flags(record.get("impact") or {})
                if not team_private and not teams_ready:
                    raise ConflictError("영향 팀 판정이 끝난 뒤 승인 요청을 보내주세요.")
                if not summary_ready and not body.summaryOverride.strip():
                    raise ConflictError(
                        "요약이 만들어진 뒤 승인 요청을 보내거나 요약을 직접 작성해주세요."
                    )
                # 판정이 실패했으면 AI 제안이 없다. 팀 0개는 제출자가 '영향 팀 없음'을 직접 확인했을 때만 받는다
                if (
                    not team_private
                    and (record.get("impact") or {}).get("teamsError")
                    and not body.teams
                    and not body.confirmNoImpact
                ):
                    raise ConflictError(
                        "영향 팀 판정이 실패했습니다. 알림 보낼 팀을 선택하거나 '영향 팀 없음'을 확인해주세요."
                    )
            upload_id = record.get("upload_id")
            if upload_id is not None:
                await doc_repo.lock_upload_submission(db, upload_id)
                if (
                    await doc_repo.get_submission_by_upload_id(db, upload_id)
                    is not None
                ):
                    raise ConflictError(
                        "이미 다른 분석으로 승인 요청한 업로드 파일입니다."
                    )
            document, member, approver = await _validate_submission(
                db,
                record["project_id"],
                record["project_team_id"],
                record["to_user_id"],
                record["document_id"],
                record["base_version_id"],
                current_user,
            )
            teams = await project_repo.get_project_teams(db, record["project_id"])
            allowed_names = {team.name for team in teams}
            if len(set(body.teams)) != len(body.teams) or any(
                name not in allowed_names for name in body.teams
            ):
                raise AppError("프로젝트의 영향 팀을 중복 없이 선택해주세요.")
            # 제외 사유(excludeReason)는 선택 입력이다 (판정 개선용). 없어도 승인 요청을 막지 않는다
            source = _document_key(record["file_path"], current_user.company_id)
            target = _submitted_temp_key(record, current_user.company_id)
            if not await _storage_call("exists", source):
                raise NotFoundError("분석한 제출 파일을 찾을 수 없습니다.")
            async with _open_storage(source) as path:
                await _verify_file_hash(path, record["file_hash"])
            record["approval_request"] = body.model_dump()
            await _save_analysis(version_id, record, persist=True)
            # 최초 업로드 때부터 temp에 있으므로 승인 요청 시 원본을 다시 저장/이동하지 않는다.
            if document is None:
                document = await doc_repo.create_document(db, record["project_id"])
            # 스키마를 통과한 마스킹 결과만 보존한다. 영향 팀·제외 사유는 포함하지 않는다.
            analysis = DocumentAnalysisResult.model_validate(
                record["result"]
            ).model_dump(mode="json", by_alias=True)
            final_summary = _final_summary(record, body)
            targets = ImpactNotificationTargets(
                project_id=record["project_id"],
                team_ids=[
                    team.project_team_id
                    for team in teams
                    if not team_private and team.name in body.teams
                    and team.project_team_id != record["project_team_id"]
                ],
                summary="\n".join(final_summary),
            )
            version = await doc_repo.create_document_version(
                db,
                document_id=document.document_id,
                project_team_id=record["project_team_id"],
                name=record["name"],
                upload_user=member.project_member_id,
                version_number=None,
                base_version_id=record["base_version_id"],
                s3_path=target,
                file_hash=record["file_hash"],
                document_grade=DocumentGrade(record["document_grade"]),
                analysis_id=version_id,
                analysis_changes=analysis["changes"],
                change_view=analysis["view"],
                summary=final_summary,
                analysis_metadata={
                    "schema_version": ANALYSIS_SCHEMA_VERSION,
                    "upload_id": record.get("upload_id"),
                    "file_size": record["file_size"],
                    "original_filename": record["original_filename"],
                    **{
                        key: analysis[key]
                        for key in (
                            "parser",
                            "overwrite",
                            "warnings",
                            "pii",
                            "minor",
                            "placeholder",
                        )
                    },
                    # 워커가 넣은 본문 해시 {hash, version, paragraph_count}. file_hash(파일 바이트)와 별개로 같은 내용 감지용
                    "content": record.get("content"),
                    "notification_targets": targets.model_dump(mode="json"),
                },
            )
            # AI 판정과 제출자의 최종 선택을 팀마다 남긴다 (추가/제외 기록 → 다음 판정의 과거 기록)
            if not minor and not team_private:
                await doc_repo.add_team_impacts(
                    db,
                    _team_impact_rows(
                        record,
                        version.version_id,
                        {
                            team.project_team_id for team in teams
                            if team.project_team_id != record["project_team_id"]
                        },
                        set(targets.team_ids),
                        member.project_member_id,
                        body.excludeReason,
                    ),
                )
            skip = document.need_approval == YN.N
            self_approval = approver.project_member_id == member.project_member_id
            # 경미한 변경은 문서 설정·승인권자와 관계없이 바로 반영한다. 클라이언트 값이 아니라 워커가 저장한 분석 결과로 판단한다
            mode = (
                ApprovalMode.MINOR
                if minor
                else ApprovalMode.SKIP
                if skip
                else ApprovalMode.SELF
                if self_approval
                else ApprovalMode.NORMAL
            )
            approval = await doc_repo.create_document_approval(
                db,
                version_id=version.version_id,
                to_user_id=member.project_member_id
                if skip or minor
                else approver.project_member_id,
                from_user_id=member.project_member_id,
                approval_mode=mode,
            )
            if mode != ApprovalMode.NORMAL:
                promotion = await _promote_submission_to_head(
                    db, document, version, current_user.company_id
                )
                await _complete_approval(db, document, version, approval)
                # 경미한 변경은 영향 팀 알림을 보내지 않는다 (오타마다 알림이 가면 알림 피로). 기록에는 '자동 반영(경미)'로 남는다
                if mode != ApprovalMode.MINOR:
                    deliveries.extend(
                        await notification_service.create_impact_notifications(
                            db, approval, version, targets
                        )
                    )
            else:
                deliveries.append(
                    await notification_service.create_approval_notification(
                        db, approval, version.name
                    )
                )
        response = ApprovalRequestResponse(
            analysis_version_id=version_id,
            document_id=document.document_id,
            version_id=version.version_id,
            approval_id=approval.approval_id,
            version_number=version.version_number,
            status=approval.status,
            is_self_approval=approval.is_self_approval,
            approval_mode=approval.approval_mode,
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    await _after_approval_commit(
        promotion, version.version_id,
        approved=approval.approval_mode != ApprovalMode.NORMAL and approval.status == ApprovalStatus.APPROVED,
    )
    await notification_service.send_notifications(deliveries)
    # DB commit 이후 Redis 실패 시 DB를 취소하지 않는다. 재요청은 위 DB 조회로 복구한다.
    record["approval_response"] = response.model_dump(mode="json")
    await _save_analysis(version_id, record)
    return response


async def _lock_approval_rows(db: AsyncSession, approval_id: int):
    """문서 → 버전 → 승인 순으로 잠그고 대기 중 변경된 값을 다시 읽는다."""
    approval = await doc_repo.get_approval(db, approval_id)
    if approval is None:
        raise NotFoundError("승인 요청을 찾을 수 없습니다.")
    version = await doc_repo.get_version(db, approval.version_id)
    if version is None:
        raise NotFoundError("제출 버전을 찾을 수 없습니다.")
    document = await doc_repo.get_document_for_update(db, version.document_id)
    if document is None:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    version = await doc_repo.get_version_for_update(db, version.version_id)
    if version is None:
        raise NotFoundError("제출 버전을 찾을 수 없습니다.")
    approval = await doc_repo.get_approval_for_version(db, version.version_id)
    if approval is None:
        raise NotFoundError("승인 요청을 찾을 수 없습니다.")
    return document, version, approval


async def _load_submitted_approval(db: AsyncSession, approval_id: int, current_user: User):
    """제출자 권한으로 승인 요청을 변경하거나 취소할 때 사용한다."""
    document, version, approval = await _lock_approval_rows(db, approval_id)
    project = await project_repo.get_company_project(db, document.project_id, current_user.company_id)
    if project is None:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")

    member = await project_repo.get_project_member(
        db, document.project_id, current_user.user_id
    )
    if document.is_deleted == YN.Y and not (
        approval.status == ApprovalStatus.CANCELED
        and version.base_version_id is None
        and document.head_version_id is None
    ):
        raise NotFoundError("문서를 찾을 수 없습니다.")

    if (
        member is None
        or version.upload_user != member.project_member_id
        or approval.from_user_id != member.project_member_id
    ):
        raise ForbiddenError("제출자만 승인 요청을 변경하거나 취소할 수 있습니다.")

    return document, version, approval


async def list_pending_approval_requests(
    db: AsyncSession, project_id: int, current_user: User
) -> list[PendingApprovalRequest]:
    await get_my_project(db, current_user, project_id)
    return [
        PendingApprovalRequest(
            approval_id=approval.approval_id,
            version_id=version.version_id,
            name=version.name,
            version_number=version.version_number,
            submitter=submitter_name,
            team=team_name or "PM 문서",
            requested_at=approval.created_at,
            is_self_approval=approval.is_self_approval,
        )
        for approval, version, submitter_name, team_name in await doc_repo.list_pending_approval_requests(
            db, project_id, current_user
        )
    ]


async def update_approval_request_approver(
    db: AsyncSession,
    approval_id: int,
    body: ApprovalApproverUpdateRequest,
    current_user: User,
) -> ApprovalApproverUpdateResponse:
    promotion = None
    try:
        document, version, approval = await _load_submitted_approval(
            db, approval_id, current_user
        )
        if approval.status != ApprovalStatus.PENDING:
            raise ConflictError("승인 대기 중인 요청만 승인권자를 변경할 수 있습니다.")
        project, submitter = await get_my_project(db, current_user, document.project_id)
        approver = await project_repo.get_project_member(db, document.project_id, body.user_id)
        if approver is None:
            raise NotFoundError("프로젝트 승인자를 찾을 수 없습니다.")
        if not can_approve(project, approver, submitter):
            raise ForbiddenError("선택한 멤버에게 이 제출의 승인 권한이 없습니다.")
        if approver.project_member_id == approval.to_user_id:
            # 같은 사람을 다시 지정하면 기존 요청 알림을 닫고 똑같은 알림을 또 만들게 된다.
            raise ConflictError("이미 지정된 승인권자입니다.")

        self_approval = approver.project_member_id == submitter.project_member_id
        # 이전 승인권자의 요청 알림은 더 처리할 수 없으니 새 알림을 만들기 전에 닫는다.
        refresh_user_ids = await notification_service.close_approval_request(
            db, approval.approval_id
        )
        approval.to_user_id = approver.project_member_id
        approval.is_self_approval = YN.Y if self_approval else YN.N
        approval.approval_mode = (
            ApprovalMode.SELF if self_approval else ApprovalMode.NORMAL
        )
        # 최초 요청과 동일하게 PM·PL의 자기 승인은 즉시 확정한다.
        if self_approval:
            promotion = await _promote_submission_to_head(
                db, document, version, current_user.company_id
            )
            await _complete_approval(db, document, version, approval)
            deliveries = await notification_service.create_impact_notifications(
                db,
                approval,
                version,
                notification_service.load_impact_targets(version, document.project_id),
            )
        else:
            deliveries = [
                await notification_service.create_approval_notification(
                    db, approval, version.name
                )
            ]
        await db.flush()
        response = ApprovalApproverUpdateResponse(
            approval_id=approval.approval_id,
            version_id=version.version_id,
            user_id=body.user_id,
            to_user_id=approval.to_user_id,
            status=approval.status,
            is_self_approval=approval.is_self_approval,
            approval_mode=approval.approval_mode,
            version_number=version.version_number,
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    await _after_approval_commit(promotion, version.version_id, approved=self_approval)

    await notification_service.send_notifications(deliveries)
    await notification_service.send_updates(refresh_user_ids)
    return response


async def cancel_approval_request(
    db: AsyncSession, approval_id: int, current_user: User
) -> None:
    original_path = None
    staged_path = None
    cleanup_path = None
    refresh_user_ids: list[int] = []

    try:
        document, version, approval = await _load_submitted_approval(
            db, approval_id, current_user
        )
        if approval.status not in (ApprovalStatus.PENDING, ApprovalStatus.CANCELED):
            raise ConflictError("승인 대기 중인 요청만 취소할 수 있습니다.")
        metadata = version.analysis_metadata or {}
        submitted_key = version.s3_path or metadata.get("canceled_storage_key")
        if submitted_key is not None:
            submitted_key = _document_key(
                submitted_key, current_user.company_id, area="temp"
            )

        if approval.status == ApprovalStatus.PENDING:
            if document.head_version_id == version.version_id:
                raise ConflictError("현재 HEAD 버전은 취소할 수 없습니다.")

            if version.s3_path:
                source = _document_key(
                    version.s3_path, current_user.company_id, area="temp"
                )
                staged = company_key(
                    current_user.company_id,
                    "temp",
                    f".{PurePosixPath(source).name}.{version.version_id}.canceled",
                )
                if await _storage_call("exists", staged):
                    raise ConflictError("취소 파일 정리가 진행 중입니다.")

                if await _storage_call("exists", source):
                    await _storage_call("move", source, staged)
                    original_path, staged_path = source, staged
                    cleanup_path = staged

            approval.status = ApprovalStatus.CANCELED
            approval.decided_at = datetime.now(UTC)
            refresh_user_ids = await notification_service.close_approval_request(
                db, approval.approval_id
            )
            # Redis 없이도 파일 삭제 실패 후 같은 승인 ID로 정리를 재시도한다.
            if submitted_key is not None:
                version.analysis_metadata = {
                    **metadata,
                    "canceled_storage_key": submitted_key,
                }
            version.s3_path = None

            if version.base_version_id is None:
                document.is_deleted = YN.Y
        elif approval.status == ApprovalStatus.CANCELED:
            # DB 확정 후 파일 삭제가 실패한 경우, 반복 취소로 잔여 파일을 정리한다.
            if submitted_key is not None:
                cleanup_path = company_key(
                    current_user.company_id,
                    "temp",
                    f".{PurePosixPath(submitted_key).name}.{version.version_id}.canceled",
                )
        else:
            raise ConflictError("승인 대기 중인 요청만 취소할 수 있습니다.")

        # 승인 이력과 기존 HEAD는 유지한다. 파일은 DB commit 이후 실제 삭제한다.
        await db.flush()
        await db.commit()
    except Exception:
        try:
            await db.rollback()
        finally:
            if staged_path is not None:
                await _storage_call("move", staged_path, original_path)
        raise

    await notification_service.send_updates(refresh_user_ids)

    try:
        if cleanup_path is not None:
            await _storage_call("delete", cleanup_path)
        # S3의 현재 객체가 없어도 남아 있는 이전 버전·삭제 마커를 모두 파기한다.
        if submitted_key is not None:
            await _storage_call("delete", submitted_key)
    except ServiceUnavailableError as exc:
        logger.exception("취소된 임시 파일 삭제 실패: %s", cleanup_path)
        raise ServiceUnavailableError(
            "승인 요청은 취소되었으나 임시 파일을 삭제하지 못했습니다. 다시 시도해주세요."
        ) from exc


async def update_document_approval_policy(
    db: AsyncSession,
    document_id: int,
    body: DocumentApprovalPolicyRequest,
    current_user: User,
) -> None:
    document = await doc_repo.get_document_for_update(db, document_id)
    if document is None or document.is_deleted == YN.Y:
        raise NotFoundError("문서를 찾을 수 없습니다.")

    _, member = await get_my_project(db, current_user, document.project_id)

    if member.role != ProjectMemberRole.PM:
        if member.role != ProjectMemberRole.PL or member.project_team_id is None:
            raise ForbiddenError(
                "PM 또는 문서 소유 팀의 PL만 승인 정책을 변경할 수 있습니다."
            )

        version = (
            await doc_repo.get_version(db, document.head_version_id)
            if document.head_version_id is not None
            else await doc_repo.get_latest_document_version(db, document_id)
        )

        if (
            version is None
            or version.document_id != document_id
            or version.project_team_id != member.project_team_id
        ):
            raise ForbiddenError(
                "PM 또는 문서 소유 팀의 PL만 승인 정책을 변경할 수 있습니다."
            )

    need_approval = YN.Y if body.policy == "REQUIRED" else YN.N
    await doc_repo.update_document_approval_policy(db, document, need_approval)


async def delete_document(db: AsyncSession, document_id: int, current_user: User) -> None:
    # 승인·재제출과 같은 문서 잠금을 사용해 승인 대기 여부를 일관되게 확인한다.
    document = await doc_repo.get_document_for_update(db, document_id)
    if document is None or document.is_deleted == YN.Y or document.head_version_id is None:
        raise NotFoundError("HEAD 문서를 찾을 수 없습니다.")

    _, member = await get_my_project(db, current_user, document.project_id)
    head = await doc_repo.get_version(db, document.head_version_id)
    if head is None or head.document_id != document_id:
        raise NotFoundError("HEAD 문서를 찾을 수 없습니다.")

    if member.role != ProjectMemberRole.PM and not (
        member.role == ProjectMemberRole.PL
        and member.project_team_id is not None
        and member.project_team_id == head.project_team_id
    ):
        raise ForbiddenError("PM 또는 문서 소유 팀의 PL만 문서를 삭제할 수 있습니다.")

    if await doc_repo.has_pending_approval(db, document_id):
        raise ConflictError("승인 대기 중인 버전을 먼저 처리해주세요.")

    document.is_deleted = YN.Y
    document.deleted_at = datetime.now(UTC)
    await db.flush()


async def list_documents(db: AsyncSession, current_user: User, project_id: int):
    await get_my_project(db, current_user, project_id)

    scopes = {
        DocumentGrade.COMPANY_PUBLIC: "사내 공개",
        DocumentGrade.PROJECT_PRIVATE: "프로젝트 내부",
        DocumentGrade.TEAM_PRIVATE: "팀 내부",
        DocumentGrade.EXTERNAL_SHARED: "외부 공유",
    }
    documents = []
    for (
        document,
        version,
        team_name,
        owner_name,
        pending,
    ) in await doc_repo.list_head_documents(db, current_user, project_id):
        size = (version.analysis_metadata or {}).get("file_size", 0)

        documents.append(
            DocumentSummary(
                id=str(document.document_id),
                documentId=document.document_id,
                headVersionId=version.version_id,
                projectTeamId=version.project_team_id,
                approvalPolicy="REQUIRED" if document.need_approval == YN.Y else "SKIP",
                name=version.name,
                team=team_name or "PM 문서",
                owner=owner_name,
                version=version.version_number,
                scope=scopes[version.document_grade],
                updatedAt=version.created_at.isoformat(),
                pending=pending,
                changes=len(version.analysis_changes),
                summary="\n".join(version.summary),
                ext=Path(version.s3_path or version.name).suffix.lstrip(".").upper(),
                size=f"{size:,} B",
            )
        )
    return documents


async def resolve_document_download(
    db: AsyncSession,
    current_user: User,
    filename: str | None = None,
    version_id: int | None = None,
):
    if version_id is None:
        if not filename:
            raise AppError("version_id 또는 filename을 지정해주세요.")
        if "/" in filename:
            filename = _document_key(filename, current_user.company_id)
        else:
            # 파일명만 받는 기존 호출도 DB 버전과 회사 권한을 반드시 확인한다.
            try:
                company_key(current_user.company_id, "temp", filename)
            except InvalidStorageKey as exc:
                raise AppError("올바르지 않은 파일명입니다.") from exc
            if filename in {".", ".."} or "\\" in filename or ":" in filename:
                raise AppError("올바르지 않은 파일명입니다.")
        version = await doc_repo.get_download_version(
            db, current_user.company_id, filename
        )
        if version is None:
            raise NotFoundError("파일을 찾을 수 없습니다.")
        version_id = version.version_id
    _, version, _ = await _readable_version(db, version_id, current_user)
    if not version.s3_path:
        raise NotFoundError("제출 파일을 찾을 수 없습니다.")
    key = _document_key(version.s3_path, current_user.company_id)
    return version, key


async def download_document(
    db: AsyncSession,
    current_user: User,
    filename: str | None = None,
    version_id: int | None = None,
):
    version, key = await resolve_document_download(
        db, current_user, filename=filename, version_id=version_id
    )
    context = _open_storage(key)
    path = await context.__aenter__()
    try:
        return FileResponse(
            path=path,
            filename=version.name,
            media_type="application/octet-stream",
            background=BackgroundTask(context.__aexit__, None, None, None),
        )
    except Exception:
        await context.__aexit__(None, None, None)
        raise


async def _get_pending_approval(db: AsyncSession, approval_id: int, current_user: User):
    document, version, approval = await _lock_approval_rows(db, approval_id)
    if document.is_deleted == YN.Y:
        raise NotFoundError("문서를 찾을 수 없습니다.")

    project = await project_repo.get_company_project(db, document.project_id, current_user.company_id)
    if project is None:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")

    approver = await project_repo.get_project_member(
        db, document.project_id, current_user.user_id
    )
    # 제출자가 프로젝트에서 빠졌어도(멤버·팀 삭제, 퇴사) 대기 중인 요청은 승인권자가 처리한다.
    # 삭제된 제출자를 거르면 아무도 승인·반려·취소하지 못해 문서가 승인 대기로 잠긴다 (N1)
    submitter = await project_repo.get_project_member_by_id_including_deleted(
        db, document.project_id, version.upload_user
    )
    if (
        approver is None
        or submitter is None
        or not can_approve(project, approver, submitter)
        or approval.to_user_id != approver.project_member_id
    ):
        raise ForbiddenError("지정된 승인자만 처리할 수 있습니다.")

    if approval.status != ApprovalStatus.PENDING:
        raise ConflictError("이미 처리된 승인 요청입니다.")

    return document, version, approval


async def update_approval_impact_teams(
    db: AsyncSession,
    approval_id: int,
    body: ImpactTeamsUpdateRequest,
    current_user: User,
) -> ImpactTeamsUpdateResponse:
    """지정 승인권자가 승인 전에 영향 팀을 바꾼다. 승인할 때 알림은 바뀐 대상(notification_targets)으로 간다.
    바뀐 팀은 version_team_impact에 새 줄로 쌓아(decided_by = 승인권자) 제출자의 선택 기록을 지우지 않는다.
    AI 판정 줄이 없는 팀(판정 실패 등)은 대상만 바뀌고 기록 줄은 없다."""
    try:
        document, version, approval = await _get_pending_approval(db, approval_id, current_user)
        approver = await project_repo.get_project_member(db, document.project_id, current_user.user_id)
        teams = await project_repo.get_project_teams(db, document.project_id)
        by_name = {team.name: team.project_team_id for team in teams}
        if len(set(body.teams)) != len(body.teams) or any(name not in by_name for name in body.teams):
            raise AppError("프로젝트의 영향 팀을 중복 없이 선택해주세요.")
        targets = notification_service.load_impact_targets(version, document.project_id)
        before = set(targets.team_ids)
        selected = [
            name for name in body.teams
            if version.document_grade != DocumentGrade.TEAM_PRIVATE
            and by_name[name] != version.project_team_id
        ]
        after = {by_name[name] for name in selected}
        names = {team_id: name for name, team_id in by_name.items()}

        if after != before:
            metadata = dict(version.analysis_metadata or {})
            metadata["notification_targets"] = targets.model_copy(
                update={"team_ids": [by_name[name] for name in selected]}
            ).model_dump(mode="json")
            version.analysis_metadata = metadata  # 새 dict로 바꿔야 JSON 칸 변경이 저장된다

            latest = await doc_repo.get_latest_team_impacts(db, version.version_id)
            now = datetime.now(UTC)
            reason = body.reason.strip() or None
            await doc_repo.add_team_impacts(db, [
                VersionTeamImpact(
                    version_id=row.version_id,
                    project_team_id=team_id,
                    ai_affected=row.ai_affected,
                    ai_confidence=row.ai_confidence,
                    ai_reason=row.ai_reason,
                    ai_evidence=row.ai_evidence,
                    ai_source=row.ai_source,
                    ai_model=row.ai_model,
                    ai_prompt_version=row.ai_prompt_version,
                    ai_prompt_hash=row.ai_prompt_hash,
                    ai_judged_at=row.ai_judged_at,
                    final_affected=YN.Y if team_id in after else YN.N,
                    decided_by=approver.project_member_id,
                    decided_at=now,
                    exclude_reason=reason if row.ai_affected == YN.Y and team_id not in after else None,
                )
                for team_id in sorted(before ^ after)
                if (row := latest.get(team_id)) is not None
            ])
        response = ImpactTeamsUpdateResponse(
            approval_id=approval.approval_id,
            version_id=version.version_id,
            teams=selected,
            added=sorted(names[t] for t in after - before if t in names),
            removed=sorted(names[t] for t in before - after if t in names),
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    return response


async def _promote_submission_to_head(db, document, version, company_id: int):
    if document.head_version_id != version.base_version_id:
        raise ConflictError("현재 HEAD와 기준 버전이 다릅니다.")
    if not version.s3_path:
        raise NotFoundError("제출 파일을 찾을 수 없습니다.")
    source = _document_key(version.s3_path, company_id, area="temp")
    target = company_key(company_id, "head", PurePosixPath(source).name)
    await doc_repo.lock_upload_submission(db, PurePosixPath(source).stem)
    source_exists = await _storage_call("exists", source)
    if source_exists:
        async with _open_storage(source) as path:
            if version.file_hash:
                await _verify_file_hash(path, version.file_hash)
            else:
                version.file_hash = await anyio.to_thread.run_sync(file_sha256, path)
    elif not version.file_hash:
        raise NotFoundError("제출 파일을 찾을 수 없습니다.")

    target_exists = await _storage_call("exists", target)
    if target_exists:
        if await doc_repo.storage_key_is_referenced(db, target):
            raise ConflictError("다른 버전이 사용하는 승인 원본 경로입니다.")
        # 이전 시도가 복사를 끝냈다면 같은 해시의 미확정 사본만 재사용한다.
        async with _open_storage(target) as path:
            await _verify_file_hash(path, version.file_hash)
    elif not source_exists:
        raise NotFoundError("제출 파일을 찾을 수 없습니다.")

    # Redis가 일시 중단되어도 원본 두 개와 DB 경로로 복구할 수 있다.
    try:
        await redis_client.hset(PROMOTION_REGISTRY, target, source)
    except RedisError:
        logger.exception("승인 파일 복구 목록 등록 실패: version=%s", version.version_id)
    if not target_exists:
        await _storage_call("copy", source, target)
        async with _open_storage(target) as path:
            await _verify_file_hash(path, version.file_hash)
    version.s3_path = target
    return source, target


async def _after_approval_commit(promotion, version_id: int, *, approved: bool) -> None:
    if promotion is not None:
        source, target = promotion
        try:
            await _storage_call("delete", source)
            await redis_client.hdel(PROMOTION_REGISTRY, target)
        except (AppError, RedisError):
            logger.exception("승인 임시 원본 정리 실패: version=%s", version_id)
    if approved:
        await _send_task(EMBED_TASK, version_id)


async def _complete_approval(db, document, version, approval):
    version.version_number = await doc_repo.next_version_number(
        db, document.document_id
    )
    approval.status = ApprovalStatus.APPROVED
    version.analysis_metadata = with_embedding_status(version.analysis_metadata, "PENDING")
    approval.decided_at = datetime.now(UTC)
    document.head_version_id = version.version_id
    await db.flush()


async def approve_document(
    db: AsyncSession,
    approval_id: int,
    current_user: User,
):
    promotion = None

    try:
        document, version, approval = await _get_pending_approval(
            db, approval_id, current_user
        )
        promotion = await _promote_submission_to_head(
            db, document, version, current_user.company_id
        )
        await _complete_approval(db, document, version, approval)
        refresh_user_ids = await notification_service.close_approval_request(
            db, approval.approval_id
        )

        # 제출자가 빠졌으면 결과 알림은 None → 영향 팀 알림만 보낸다
        decision = await notification_service.create_decision_notification(
            db, approval, document.project_id, version.name
        )
        deliveries = [decision] if decision else []
        deliveries.extend(
            await notification_service.create_impact_notifications(
                db,
                approval,
                version,
                notification_service.load_impact_targets(version, document.project_id),
            )
        )

        response = DocumentApproveResponse(
            document_id=document.document_id,
            version_id=version.version_id,
            version_number=version.version_number,
            approval_id=approval.approval_id,
            status=approval.status,
            name=version.name,
        )

        await db.commit()
    except Exception:
        await db.rollback()
        raise

    await _after_approval_commit(promotion, version.version_id, approved=True)
    await notification_service.send_notifications(deliveries)
    await notification_service.send_updates(refresh_user_ids)
    return response


async def reject_document(
    db: AsyncSession,
    approval_id: int,
    reject_reason: str,
    current_user: User,
):
    original_path = None
    staged_path = None

    try:
        reject_reason = reject_reason.strip()

        if not reject_reason:
            raise AppError("반려 사유를 입력해주세요.")

        document, version, approval = await _get_pending_approval(
            db, approval_id, current_user
        )

        if version.s3_path:
            source = _document_key(
                version.s3_path, current_user.company_id, area="temp"
            )

            # commit 전에는 이름만 바꿔두고, 실패하면 복구한다.
            if await _storage_call("exists", source):
                staged = company_key(
                    current_user.company_id, "temp", f".{uuid4().hex}.rejected"
                )
                await _storage_call("move", source, staged)
                original_path, staged_path = source, staged

            # 반려 후 저장소 정리가 실패해도 문서 영구 삭제 때 원본과 잔여 파일을 찾을 수 있게 보관한다.
            version.analysis_metadata = {
                **(version.analysis_metadata or {}),
                "rejected_storage_keys": [key for key in (source, staged_path) if key is not None],
            }

        version.s3_path = None
        version.version_number = None
        approval.status = ApprovalStatus.REJECTED
        approval.reject_reason = reject_reason
        approval.decided_at = datetime.now(UTC)

        # document와 기존 HEAD, 제출 버전과 승인 이력은 삭제하지 않는다.
        await db.flush()
        refresh_user_ids = await notification_service.close_approval_request(
            db, approval.approval_id
        )

        delivery = await notification_service.create_decision_notification(
            db, approval, document.project_id, version.name
        )

        response = DocumentRejectResponse(
            document_id=document.document_id,
            version_id=version.version_id,
            approval_id=approval.approval_id,
            status=approval.status,
            reject_reason=approval.reject_reason,
            decided_at=approval.decided_at,
        )
        await db.commit()
    except Exception:
        try:
            await db.rollback()
        finally:
            if staged_path is not None:
                await _storage_call("move", staged_path, original_path)
        raise

    # DB에서 반려가 확정된 뒤 실제 파일을 삭제한다.
    # 제출자가 빠졌으면 delivery가 None이다 (알림 없이 반려만 확정)
    await notification_service.send_notifications([delivery] if delivery else [])
    await notification_service.send_updates(refresh_user_ids)
    # 삭제 실패를 승인 상태 rollback으로 취급하지 않고, 잔여 경로를 로그로 남긴다.
    if staged_path is not None:
        try:
            await _storage_call("delete", staged_path)
        except ServiceUnavailableError:
            logger.exception("반려된 임시 파일 삭제 실패: %s", staged_path)

    return response
