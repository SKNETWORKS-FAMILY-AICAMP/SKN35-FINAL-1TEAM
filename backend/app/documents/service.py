import hashlib
import json
import logging
import secrets
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import anyio
from fastapi import UploadFile
from fastapi.responses import FileResponse
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.enums import (
    YN,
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
from app.db.redis import redis_client
from app.documents import repository as doc_repo
from app.documents.schemas import (
    ApprovalRequest,
    ApprovalRequestResponse,
    DocumentAnalysisRequest,
    DocumentAnalysisResult,
    DocumentAnalysisStartResponse,
    DocumentApprovalPolicyRequest,
    DocumentApproveResponse,
    DocumentImpactResult,
    DocumentRejectResponse,
    DocumentSummary,
    DocumentUploadResponse,
    DocumentVersionAnalysisResult,
)
from app.organizations.models import User
from app.pipeline.analyze import (
    ParseError,
    analyze,
    cache_signature,
    dump_document,
    load_document,
)
from app.projects.service import can_approve, can_upload
from app.safety.guardrails.doc_guard.file_guard import check_file
from app.safety.guardrails.virus import make_scanner

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parents[2]
STORAGE_DIR = BASE_DIR / "storage" / "temp"
HEAD_DIR = BASE_DIR / "storage" / "head"
MAX_FILE_SIZE = 50 * 1024 * 1024
CHUNK_SIZE = 1024 * 1024
UPLOAD_TTL = 24 * 60 * 60
# 같은 파일·같은 기준 버전 분석 결과 재사용 (재시도·중복 클릭 때 다시 파싱하지 않기)
ANALYSIS_CACHE_TTL = 24 * 60 * 60
# 승인된 HEAD 파싱 결과 재사용 (HEAD 원본은 바뀌지 않음. 파서·pipeline 코드가 바뀌면 키가 달라짐)
PARSED_HEAD_TTL = 7 * 24 * 60 * 60
# 같은 파일 분석이 동시에 들어오면 하나만 파싱하고 나머지는 결과를 기다린다 (kordoc 시간 제한 180초 + 여유)
ANALYSIS_LOCK_TTL = 240
ANALYSIS_WAIT_INTERVAL = 0.5
# 이전 응답 스키마가 view/warnings/pii를 버린 캐시는 재사용하지 않는다.
ANALYSIS_SCHEMA_VERSION = 1


def _analysis_key(version_id: int) -> str:
    return f"documents:analysis:{version_id}"


async def _save_analysis(
    version_id: int, record: dict, *, create: bool = False
) -> bool:
    try:
        saved = await redis_client.set(
            _analysis_key(version_id),
            json.dumps(record, ensure_ascii=False),
            nx=create,
        )
    except RedisError as exc:
        raise ServiceUnavailableError("문서 분석 저장소에 연결할 수 없습니다.") from exc
    return bool(saved)


async def _load_owned_analysis(version_id: int, current_user: User) -> dict:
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
    project = await doc_repo.get_project(db, project_id)
    if project is None or project.company_id != current_user.company_id:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")
    member = await doc_repo.get_member(db, project_id, current_user.user_id)
    if member is None or not can_upload(project, member, team_id):
        raise ForbiddenError("소속 프로젝트 팀의 문서만 제출할 수 있습니다.")
    if team_id is not None:
        team = await doc_repo.get_team(db, team_id)
        if team is None or team.project_id != project_id:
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

    approver = await doc_repo.get_approver(db, approver_id)
    if approver is None or approver.project_id != project_id:
        raise NotFoundError("프로젝트 승인자를 찾을 수 없습니다.")

    # 프론트는 SKIP도 본인의 멤버 ID를 보낸다. 클라이언트의 역할/모드를 믿지않고 잠근 문서의 DB 정책으로만 승인 생략 여부를 판정한다.
    skip = document is not None and document.need_approval == YN.N
    self_approval = approver.project_member_id == member.project_member_id

    if self_approval and member.role == ProjectMemberRole.MEMBER and not skip:
        raise ForbiddenError("MEMBER는 본인을 승인자로 지정할 수 없습니다.")

    if not (skip and self_approval) and not can_approve(project, approver, member):
        raise ForbiddenError("선택한 멤버에게 이 제출의 승인 권한이 없습니다.")

    return document, member, approver


def _analysis_cache_key(record: dict, signature: str) -> str:
    # 회사·기준 버전·파일 내용·확장자·파서와 pipeline 코드(cache_signature)가 같으면 파싱·diff 결과도 같다
    base = record["base_version_id"] or "new"
    suffix = Path(record["stored_filename"]).suffix
    return f"documents:analysis-cache:{record['company_id']}:{base}:{record['file_hash']}{suffix}:{signature}:schema{ANALYSIS_SCHEMA_VERSION}"


async def _cache_get(key: str) -> str | None:
    """캐시는 보조 수단이라 Redis 오류가 나도 분석은 그대로 진행한다."""
    try:
        return await redis_client.get(key)
    except RedisError:
        logger.warning("분석 캐시 조회 실패: %s", key, exc_info=True)
        return None


async def _cache_set(key: str, value: str, ttl: int) -> None:
    try:
        await redis_client.set(key, value, ex=ttl)
    except RedisError:
        logger.warning("분석 캐시 저장 실패: %s", key, exc_info=True)


async def _load_parsed_head(key: str):
    raw = await _cache_get(key)
    if raw is None:
        return None
    try:
        return await anyio.to_thread.run_sync(lambda: load_document(raw))
    except ValueError:
        logger.warning("저장된 HEAD 파싱 결과를 읽지 못해 다시 파싱합니다: %s", key)
        return None


async def _head_file_path(db: AsyncSession, base_version_id: int | None) -> Path | None:
    """기준(HEAD) 버전의 원본 파일. 새 문서면 None."""
    if base_version_id is None:
        return None
    base = await doc_repo.get_version(db, base_version_id)
    path = (BASE_DIR / base.s3_path).resolve() if base and base.s3_path else None
    if path is None or not path.is_relative_to(BASE_DIR.resolve()) or not path.is_file():
        raise NotFoundError("기준 버전 원본 파일을 찾을 수 없습니다.")
    return path


async def _run_document_analysis(
    version_id: int, record: dict, head_path: Path | None
) -> DocumentAnalysisResult:
    """같은 회사·기준 버전에 같은 파일이 다시 오면 저장된 결과를 쓰고 파싱하지 않는다.

    동시에 같은 파일이 두 번 오면(중복 클릭) 먼저 온 요청만 파싱하고, 뒤 요청은 그 결과를 기다린다.
    COMPLETED 결과만 저장한다 (FAILED는 서버 일시 오류일 수 있어 다시 시도하게 둔다).
    """
    new_path = BASE_DIR / record["file_path"]
    try:
        signature = await anyio.to_thread.run_sync(
            lambda: cache_signature(
                new_path, kordoc_cli=settings.KORDOC_CLI, mask_key=settings.PII_MASK_KEY
            )
        )
    except ParseError:
        # 지원하지 않는 형식·파서 설정 문제 → 캐시 없이 바로 FAILED 결과를 만든다
        return await _parse_and_diff(version_id, record, head_path)
    cache_key = _analysis_cache_key(record, signature)
    lock_key = f"{cache_key}:lock"
    token = uuid4().hex
    waited = 0.0
    while True:
        if (cached := await _cache_get(cache_key)) is not None:
            return DocumentAnalysisResult.model_validate_json(cached)
        try:
            locked = await redis_client.set(lock_key, token, nx=True, ex=ANALYSIS_LOCK_TTL)
        except RedisError:
            logger.warning("분석 잠금 실패, 잠금 없이 분석합니다: %s", lock_key, exc_info=True)
            locked = None
        if locked or locked is None or waited >= ANALYSIS_LOCK_TTL:
            break
        await anyio.sleep(ANALYSIS_WAIT_INTERVAL)
        waited += ANALYSIS_WAIT_INTERVAL
    try:
        result = await _parse_and_diff(version_id, record, head_path)
        if result.status == "COMPLETED":
            await _cache_set(cache_key, result.model_dump_json(by_alias=True), ANALYSIS_CACHE_TTL)
        return result
    finally:
        if locked:
            try:
                if await redis_client.get(lock_key) == token:
                    await redis_client.delete(lock_key)
            except RedisError:
                logger.warning("분석 잠금 해제 실패 (TTL로 풀림): %s", lock_key, exc_info=True)


async def _parse_and_diff(
    version_id: int, record: dict, head_path: Path | None
) -> DocumentAnalysisResult:
    """파싱 → HEAD와 diff (pipeline.analyze). 파일을 읽지 못하면 FAILED + 사용자용 문구.

    기준 버전 = 현재 HEAD 로 검증된 뒤라(_validate_submission) 덮어쓰기 검사(3자 비교)는
    여기서는 해당이 없다. 기준 ≠ HEAD 제출을 받게 되면 base_path를 같이 넘기면 된다.
    """
    new_path = BASE_DIR / record["file_path"]
    head_key = head_document = None
    try:
        if head_path is not None:
            signature = await anyio.to_thread.run_sync(
                lambda: cache_signature(
                    head_path, kordoc_cli=settings.KORDOC_CLI, mask_key=settings.PII_MASK_KEY
                )
            )
            head_key = f"documents:parsed-head:{record['base_version_id']}:{signature}"
            head_document = await _load_parsed_head(head_key)
        result = await anyio.to_thread.run_sync(
            lambda: analyze(
                new_path,
                head_path=head_path,
                kordoc_cli=settings.KORDOC_CLI,
                head_document=head_document,
                mask_key=settings.PII_MASK_KEY,
            )
        )
    except ParseError as exc:
        return DocumentAnalysisResult(
            version_id=version_id, status="FAILED", error=str(exc), placeholder=False
        )
    except Exception:
        logger.exception("문서 분석 실패: %s", record["stored_filename"])
        return DocumentAnalysisResult(
            version_id=version_id,
            status="FAILED",
            error="문서를 분석하지 못했습니다. 잠시 후 다시 시도해 주세요.",
            placeholder=False,
        )
    if head_key and head_document is None and result.head_document is not None:
        dumped = await anyio.to_thread.run_sync(lambda: dump_document(result.head_document))
        await _cache_set(head_key, dumped, PARSED_HEAD_TTL)
    return DocumentAnalysisResult.model_validate(
        {"version_id": version_id, "status": "COMPLETED", "placeholder": False, **result.as_dict()}
    )


async def _judge_document_impact(record: dict) -> DocumentImpactResult:
    # TODO: 영향 팀 판정 및 요약 모듈 → impactTeams/summary 연결.
    return DocumentImpactResult(placeholder=True)


async def upload_document_file(
    db: AsyncSession,
    file: UploadFile,
    project_id: int,
    current_user: User,
) -> DocumentUploadResponse:
    """파일을 검증·임시 저장하고 분석 요청에 사용할 upload_id를 발급한다."""
    path = None
    try:
        project = await doc_repo.get_project(db, project_id)
        if project is None or project.company_id != current_user.company_id:
            raise NotFoundError("프로젝트를 찾을 수 없습니다.")
        if await doc_repo.get_member(db, project_id, current_user.user_id) is None:
            raise ForbiddenError("프로젝트 멤버만 문서를 업로드할 수 있습니다.")
        filename = file.filename
        if (
            not filename
            or filename in {".", ".."}
            or Path(filename).name != filename
            or any(char in filename for char in ("\\", "/", ":", "\x00"))
        ):
            raise AppError("올바르지 않은 파일명입니다.")
        upload_id = uuid4().hex
        upload_dir = STORAGE_DIR / "uploads"
        await anyio.to_thread.run_sync(lambda: upload_dir.mkdir(parents=True, exist_ok=True))
        path = upload_dir / f"{upload_id}{Path(filename).suffix.lower()}"
        size = 0
        digest = hashlib.sha256()
        async with await anyio.open_file(path, "xb") as output:
            while chunk := await file.read(CHUNK_SIZE):
                size += len(chunk)
                if size > MAX_FILE_SIZE:
                    raise ContentTooLargeError("파일 크기는 50MB를 초과할 수 없습니다.")
                digest.update(chunk)
                await output.write(chunk)
        scanner = make_scanner(settings.CLAMAV_ENABLED, settings.CLAMAV_HOST, settings.CLAMAV_PORT)
        await anyio.to_thread.run_sync(lambda: check_file(path, filename, scanner))
        record = {
            "user_id": current_user.user_id,
            "company_id": current_user.company_id,
            "project_id": project_id,
            "filename": filename,
            "stored_filename": path.name,
            "file_hash": digest.hexdigest(),
        }
        try:
            await redis_client.set(f"documents:upload:{upload_id}", json.dumps(record), ex=UPLOAD_TTL)
        except RedisError as exc:
            raise ServiceUnavailableError("업로드 정보를 저장할 수 없습니다.") from exc
        return DocumentUploadResponse(upload_id=upload_id, original_filename=filename, file_size=size)
    except Exception:
        if path is not None:
            await anyio.to_thread.run_sync(lambda: path.unlink(missing_ok=True))
        raise
    finally:
        await file.close()


async def _open_uploaded_file(
    upload_id: str, project_id: int, current_user: User
) -> UploadFile:
    """본인이 해당 프로젝트에 업로드한 파일만 분석 단계에 전달한다."""
    try:
        raw = await redis_client.get(f"documents:upload:{upload_id}")
    except RedisError as exc:
        raise ServiceUnavailableError("업로드 정보를 조회할 수 없습니다.") from exc
    if raw is None:
        raise NotFoundError("업로드 파일이 없거나 만료되었습니다. 다시 업로드해주세요.")
    record = json.loads(raw)
    if record["company_id"] != current_user.company_id or record["project_id"] != project_id:
        raise NotFoundError("업로드 파일을 찾을 수 없습니다.")
    if record["user_id"] != current_user.user_id:
        raise ForbiddenError("본인이 업로드한 파일만 제출할 수 있습니다.")
    upload_dir = (STORAGE_DIR / "uploads").resolve()
    path = (upload_dir / record["stored_filename"]).resolve()
    if not path.is_relative_to(upload_dir) or not path.is_file():
        raise NotFoundError("업로드 파일을 찾을 수 없습니다.")
    stream = await anyio.to_thread.run_sync(lambda: path.open("rb"))
    return UploadFile(file=stream, filename=record["filename"])


async def start_document_analysis(
    db: AsyncSession,
    body: DocumentAnalysisRequest,
    current_user: User,
):
    if body.upload_id is not None:
        file = await _open_uploaded_file(body.upload_id, body.project_id, current_user)
        return await start_document_analysis(
            db, body.model_copy(update={"file": file, "upload_id": None}), current_user
        )
    stored_path = None
    file_created = False
    try:
        original_filename = body.file.filename
        if (
            not original_filename
            or original_filename in {".", ".."}
            or Path(original_filename).name != original_filename
            or any(char in original_filename for char in ("\\", "/", ":", "\x00"))
        ):
            raise AppError("올바르지 않은 파일명입니다.")
        name = body.name.strip() if body.name is not None else original_filename
        if not name or len(name) > 255:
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
        if body.project_team_id is None and body.document_grade == DocumentGrade.TEAM_PRIVATE:
            raise AppError("팀 없는 PM 문서는 팀 내부 공개 범위를 사용할 수 없습니다.")
        head_path = await _head_file_path(db, body.base_version_id)
        await anyio.to_thread.run_sync(
            lambda: STORAGE_DIR.mkdir(parents=True, exist_ok=True)
        )
        stored_filename = f"{uuid4().hex}{Path(original_filename).suffix.lower()}"
        stored_path = STORAGE_DIR / stored_filename
        file_size = 0
        digest = hashlib.sha256()
        async with await anyio.open_file(stored_path, "xb") as output:
            file_created = True
            while chunk := await body.file.read(CHUNK_SIZE):
                file_size += len(chunk)
                if file_size > MAX_FILE_SIZE:
                    raise ContentTooLargeError("파일 크기는 50MB를 초과할 수 없습니다.")
                digest.update(chunk)
                await output.write(chunk)
        record = {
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
            "file_path": stored_path.relative_to(BASE_DIR).as_posix(),
            "file_size": file_size,
            "file_hash": digest.hexdigest(),
            "created_at": datetime.now(UTC).isoformat(),
        }
        # JS Number의 정수 정밀도 범위 안에서 발급하는 Redis 전용 ID.
        # DB sequence는 승인 요청 전까지 사용하지 않는다.
        # 분석은 한 번만 돌리고, ID가 겹쳐 다시 발급할 때는 version_id만 바꾼다.
        result = await _run_document_analysis(0, record, head_path)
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
        return DocumentAnalysisStartResponse(
            version_id=version_id,
            document_id=body.document_id,
            status=result.status,
            original_filename=original_filename,
            stored_filename=stored_filename,
            file_path=record["file_path"],
            file_size=file_size,
            user_id=current_user.user_id,
            project_id=body.project_id,
            placeholder=result.placeholder,
        )
    except Exception:
        if file_created:
            await anyio.to_thread.run_sync(lambda: stored_path.unlink(missing_ok=True))
        raise
    finally:
        await body.file.close()


async def get_document_analysis_result(
    db: AsyncSession, version_id: int, current_user: User
):
    # 이 경로의 ID는 Redis 분석 ID다. 제출 이후에는 영속화한 결과를 우선한다.
    saved = await doc_repo.get_version_by_analysis_id(db, version_id)
    if saved is not None and saved.analysis_metadata is not None:
        result = await get_version_analysis(db, saved.version_id, current_user)
        return result.model_copy(update={"version_id": version_id})
    record = await _load_owned_analysis(version_id, current_user)
    return DocumentAnalysisResult.model_validate(record["result"])


async def get_version_analysis(
    db: AsyncSession, version_id: int, current_user: User
) -> DocumentVersionAnalysisResult:
    """실제 DB 버전 ID로 저장 결과를 읽는다. Redis와 원본 파일은 조회하지 않는다."""
    version = await doc_repo.get_version(db, version_id)
    if version is None:
        raise NotFoundError("문서 버전을 찾을 수 없습니다.")
    document = await doc_repo.get_document(db, version.document_id)
    if document is None:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    project = await doc_repo.get_project(db, document.project_id)
    if project is None or project.company_id != current_user.company_id:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    member = await doc_repo.get_member(db, document.project_id, current_user.user_id)
    if member is None:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    approval = await doc_repo.get_version_approval(db, version.version_id)
    participant = version.upload_user == member.project_member_id or (
        approval is not None
        and member.project_member_id in (approval.from_user_id, approval.to_user_id)
    )
    if document.is_deleted == YN.Y and not (
        approval is not None and approval.status == ApprovalStatus.CANCELED and participant
    ):
        raise NotFoundError("문서를 찾을 수 없습니다.")
    same_team = version.project_team_id is not None and version.project_team_id == member.project_team_id
    published = approval is not None and approval.status == ApprovalStatus.APPROVED
    if not participant and not same_team and (
        not published or version.document_grade == DocumentGrade.TEAM_PRIVATE
    ):
        raise ForbiddenError("이 버전의 분석 결과를 열람할 권한이 없습니다.")
    if version.analysis_metadata is None:
        raise NotFoundError("이 버전에는 저장된 분석 결과가 없습니다.")
    metadata = version.analysis_metadata
    return DocumentVersionAnalysisResult.model_validate({
        "version_id": version.version_id,
        "document_id": document.document_id,
        "analysis_version_id": version.analysis_id,
        "approval_id": approval.approval_id if approval else None,
        "approval_status": approval.status if approval else None,
        "status": "COMPLETED",
        "changes": version.analysis_changes,
        "view": version.change_view,
        "summary": version.summary,
        "parser": metadata.get("parser"),
        "overwrite": metadata.get("overwrite"),
        "warnings": metadata.get("warnings", []),
        "pii": metadata.get("pii"),
        "placeholder": metadata.get("placeholder", False),
    })


def _final_summary(record: dict, body: ApprovalRequest) -> list[str]:
    # 공백뿐인 수정본은 수정하지 않은 것으로 보고 AI 요약을 유지한다.
    override = [line.strip() for line in body.summaryOverride.splitlines() if line.strip()]
    if override:
        return override
    return [line.strip() for line in record.get("impact", {}).get("summary", []) if line.strip()]


async def get_document_impact_result(version_id: int, current_user: User):
    record = await _load_owned_analysis(version_id, current_user)
    if record["result"]["status"] != "COMPLETED":
        raise ConflictError("문서 분석이 완료된 후 영향 팀 결과를 조회해주세요.")
    return DocumentImpactResult.model_validate(record["impact"])


async def request_document_approval(
    db: AsyncSession,
    version_id: int,
    body: ApprovalRequest,
    current_user: User,
):
    record = await _load_owned_analysis(version_id, current_user)
    if record["result"]["status"] != "COMPLETED":
        raise ConflictError("문서 분석이 완료된 후 승인 요청을 보내주세요.")
    moved_from = moved_to = None
    try:
        # 같은 Redis ID의 동시 요청을 DB 트랜잭션 잠금으로 직렬화한다.
        # Redis 저장 실패/응답 유실 후 재시도도 DB에서 확인해 중복 INSERT를 막는다.
        await doc_repo.lock_analysis_submission(db, version_id)
        record = await _load_owned_analysis(version_id, current_user)
        saved_version_id = record.get("approval_response", {}).get("version_id")
        existing = await doc_repo.get_submission_by_path(
            db, record["file_path"], saved_version_id, analysis_id=version_id
        )
        if existing is not None:
            document, version, approval = existing
            member = await doc_repo.get_member(
                db, document.project_id, current_user.user_id
            )
            if member is None or version.upload_user != member.project_member_id:
                raise ForbiddenError("제출자만 승인 요청을 처리할 수 있습니다.")
            if record.get("approval_request") != body.model_dump():
                raise ConflictError("이미 다른 내용으로 승인 요청한 제출입니다.")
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
        else:
            document, member, approver = await _validate_submission(
                db,
                record["project_id"],
                record["project_team_id"],
                record["to_user_id"],
                record["document_id"],
                record["base_version_id"],
                current_user,
            )
            teams = await doc_repo.get_project_teams(db, record["project_id"])
            allowed_names = {team.name for team in teams}
            if len(set(body.teams)) != len(body.teams) or any(
                name not in allowed_names for name in body.teams
            ):
                raise AppError("프로젝트의 영향 팀을 중복 없이 선택해주세요.")
            excluded = {team["name"] for team in record["impact"]["impactTeams"]} - set(
                body.teams
            )
            if excluded and not body.excludeReason.strip():
                raise AppError("영향 팀을 제외한 사유를 입력해주세요.")
            source = (BASE_DIR / record["file_path"]).resolve()
            if not source.is_relative_to(STORAGE_DIR.resolve()) or not source.is_file():
                raise NotFoundError("분석한 제출 파일을 찾을 수 없습니다.")
            record["approval_request"] = body.model_dump()
            await _save_analysis(version_id, record)
            if document is None:
                document = await doc_repo.create_document(db, record["project_id"])
            # 스키마를 통과한 마스킹 결과만 보존한다. 영향 팀·제외 사유는 포함하지 않는다.
            analysis = DocumentAnalysisResult.model_validate(record["result"]).model_dump(
                mode="json", by_alias=True
            )
            version = await doc_repo.create_document_version(
                db,
                document_id=document.document_id,
                project_team_id=record["project_team_id"],
                name=record["name"],
                upload_user=member.project_member_id,
                version_number=None,
                base_version_id=record["base_version_id"],
                s3_path=record["file_path"],
                file_hash=record["file_hash"],
                document_grade=DocumentGrade(record["document_grade"]),
                analysis_id=version_id,
                analysis_changes=analysis["changes"],
                change_view=analysis["view"],
                summary=_final_summary(record, body),
                analysis_metadata={
                    "schema_version": ANALYSIS_SCHEMA_VERSION,
                    **{key: analysis[key] for key in ("parser", "overwrite", "warnings", "pii", "placeholder")},
                },
            )
            skip = document.need_approval == YN.N
            self_approval = approver.project_member_id == member.project_member_id
            mode = ApprovalMode.SKIP if skip else ApprovalMode.SELF if self_approval else ApprovalMode.NORMAL
            approval = await doc_repo.create_document_approval(
                db,
                version_id=version.version_id,
                to_user_id=member.project_member_id if skip else approver.project_member_id,
                from_user_id=member.project_member_id,
                approval_mode=mode,
            )
            if mode != ApprovalMode.NORMAL:
                moved_from, moved_to = await _move_submission_to_head(document, version)
                await _complete_approval(db, document, version, approval)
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
        try:
            await db.rollback()
        finally:
            if moved_to is not None:
                await anyio.to_thread.run_sync(lambda: shutil.move(moved_to, moved_from))
        raise
    # DB commit 이후 Redis 실패 시 DB를 취소하지 않는다. 재요청은 위 DB 조회로 복구한다.
    record["approval_response"] = response.model_dump(mode="json")
    await _save_analysis(version_id, record)
    return response


async def _load_submitted_approval(
    db: AsyncSession, version_id: int, current_user: User
):
    """Redis 분석 ID로 제출을 찾고 승인·반려와 같은 순서로 DB 행을 잠근다."""
    await doc_repo.lock_analysis_submission(db, version_id)

    record = await _load_owned_analysis(version_id, current_user)
    existing = await doc_repo.get_submission_by_path(
        db, record["file_path"], record.get("approval_response", {}).get("version_id"),
        analysis_id=version_id,
    )

    if existing is None:
        raise NotFoundError("승인 요청을 찾을 수 없습니다.")
    
    document, version, _ = existing
    document = await doc_repo.get_document_for_update(db, document.document_id)
    if document is None:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    
    project = await doc_repo.get_project(db, document.project_id)
    if project is None or project.company_id != current_user.company_id:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")
    
    member = await doc_repo.get_member(db, document.project_id, current_user.user_id)
    approval = await doc_repo.get_approval_for_version(db, version.version_id)

    if approval is None:
        raise NotFoundError("승인 요청을 찾을 수 없습니다.")
    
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
        raise ForbiddenError("제출자만 승인 요청을 취소할 수 있습니다.")
    
    return record, document, version, approval


async def _sync_approval_analysis(version_id, record, document, version, approval):
    # DB가 승인 상태의 원본이다. Redis 쓰기 실패 시 같은 요청을 재시도해 복구한다.
    record["to_user_id"] = approval.to_user_id
    record["approval_response"] = ApprovalRequestResponse(
        analysis_version_id=version_id,
        document_id=document.document_id,
        version_id=version.version_id,
        approval_id=approval.approval_id,
        version_number=version.version_number,
        status=approval.status,
    ).model_dump(mode="json")

    await _save_analysis(version_id, record)


async def cancel_approval_request(
    db: AsyncSession, version_id: int, current_user: User
) -> None:
    original_path = None
    staged_path = None
    cleanup_path = None

    try:
        record, document, version, approval = await _load_submitted_approval(
            db, version_id, current_user
        )

        if approval.status == ApprovalStatus.PENDING:
            if document.head_version_id == version.version_id:
                raise ConflictError("현재 HEAD 버전은 취소할 수 없습니다.")
            
            if version.s3_path:
                source = (BASE_DIR / version.s3_path).resolve()
                if (
                    not source.is_relative_to(STORAGE_DIR.resolve())
                    or source == STORAGE_DIR.resolve()
                ):
                    raise AppError("허용되지 않은 제출 파일 경로입니다.")
                
                # DB 실패 시 복구할 수 있도록 먼저 같은 디렉터리에서 이름만 변경한다.
                staged = source.with_name(f".{source.name}.{version.version_id}.canceled")
                if staged.exists():
                    raise ConflictError("취소 파일 정리가 진행 중입니다.")
                
                if source.is_file():
                    await anyio.to_thread.run_sync(lambda: source.rename(staged))
                    original_path, staged_path = source, staged
                    cleanup_path = staged

            approval.status = ApprovalStatus.CANCELED
            approval.decided_at = datetime.now(UTC)
            version.s3_path = None

            if version.base_version_id is None:
                document.is_deleted = YN.Y
        elif approval.status == ApprovalStatus.CANCELED:
            # DB 확정 후 파일 삭제가 실패한 경우, 반복 취소로 잔여 파일을 정리한다.
            source = (BASE_DIR / record["file_path"]).resolve()

            if (
                not source.is_relative_to(STORAGE_DIR.resolve())
                or source == STORAGE_DIR.resolve()
            ):
                raise AppError("허용되지 않은 제출 파일 경로입니다.")
            
            cleanup_path = source.with_name(
                f".{source.name}.{version.version_id}.canceled"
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
                await anyio.to_thread.run_sync(lambda: staged_path.rename(original_path))
        raise

    if cleanup_path is not None:
        try:
            await anyio.to_thread.run_sync(lambda: cleanup_path.unlink(missing_ok=True))
        except OSError as exc:
            logger.exception("취소된 임시 파일 삭제 실패: %s", cleanup_path)
            raise ServiceUnavailableError(
                "승인 요청은 취소되었으나 임시 파일을 삭제하지 못했습니다. 다시 시도해주세요."
            ) from exc

    await _sync_approval_analysis(version_id, record, document, version, approval)


async def update_document_approval_policy(
    db: AsyncSession,
    document_id: int,
    body: DocumentApprovalPolicyRequest,
    current_user: User,
) -> None:
    document = await doc_repo.get_document_for_update(db, document_id)
    if document is None or document.is_deleted == YN.Y:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    
    project = await doc_repo.get_project(db, document.project_id)
    if project is None or project.company_id != current_user.company_id:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    
    member = await doc_repo.get_member(db, document.project_id, current_user.user_id)
    if member is None:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    
    if member.role != ProjectMemberRole.PM:
        if member.role != ProjectMemberRole.PL or member.project_team_id is None:
            raise ForbiddenError("PM 또는 문서 소유 팀의 PL만 승인 정책을 변경할 수 있습니다.")
        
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
            raise ForbiddenError("PM 또는 문서 소유 팀의 PL만 승인 정책을 변경할 수 있습니다.")
        
    need_approval = YN.Y if body.policy == "REQUIRED" else YN.N
    await doc_repo.update_document_approval_policy(db, document, need_approval)


async def list_documents(db: AsyncSession, current_user: User, project_id: int):
    project = await doc_repo.get_project(db, project_id)
    if project is None or project.company_id != current_user.company_id:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")
    if await doc_repo.get_member(db, project_id, current_user.user_id) is None:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")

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
        path = (BASE_DIR / version.s3_path).resolve() if version.s3_path else None
        size = 0
        if (
            path is not None
            and path.is_relative_to(HEAD_DIR.resolve())
            and path.is_file()
        ):
            size = (await anyio.to_thread.run_sync(path.stat)).st_size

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


async def download_document(file_name: str):

    # 1. 프로젝트 및 사용자별 저장 디렉터리
    download_dir = STORAGE_DIR

    # 2. 파일 경로 검증
    # ../ 등을 이용한 다른 디렉터리 접근 방지
    if (
        file_name in {".", ".."}
        or Path(file_name).name != file_name
        or "\\" in file_name
    ):
        raise AppError("올바르지 않은 파일명입니다.")

    # 3. 다운로드할 파일 경로
    file_path = download_dir / file_name

    # 심볼릭 링크를 통한 경로 이탈도 방지
    if not file_path.resolve().is_relative_to(download_dir.resolve()):
        raise AppError("허용되지 않은 파일 경로입니다.")

    # 4. 파일 존재 여부 확인
    if not file_path.is_file():
        raise NotFoundError("파일을 찾을 수 없습니다.")

    # 5. 파일 다운로드 응답
    return FileResponse(
        path=file_path,
        filename=file_name,
        media_type="application/octet-stream",
        content_disposition_type="attachment",
    )


async def _get_pending_approval(db: AsyncSession, approval_id: int, current_user: User):
    approval = await doc_repo.get_approval(db, approval_id)
    if approval is None:
        raise NotFoundError("승인 요청을 찾을 수 없습니다.")

    version = await doc_repo.get_version(db, approval.version_id)
    if version is None:
        raise NotFoundError("제출 버전을 찾을 수 없습니다.")

    # 승인·반려·재제출은 같은 순서로 문서와 승인 요청을 잠근다.
    document = await doc_repo.get_document_for_update(db, version.document_id)
    if document is None or document.is_deleted == YN.Y:
        raise NotFoundError("문서를 찾을 수 없습니다.")

    project = await doc_repo.get_project(db, document.project_id)
    if project is None or project.company_id != current_user.company_id:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")

    approver = await doc_repo.get_member(db, document.project_id, current_user.user_id)
    submitter = await doc_repo.get_approver(db, version.upload_user)
    approval = await doc_repo.get_approval_for_version(db, version.version_id)
    if approval is None:
        raise NotFoundError("승인 요청을 찾을 수 없습니다.")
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


async def _move_submission_to_head(document, version):
    if document.head_version_id != version.base_version_id:
        raise ConflictError("현재 HEAD와 기준 버전이 다릅니다.")
    if not version.s3_path:
        raise NotFoundError("제출 파일을 찾을 수 없습니다.")
    source = (BASE_DIR / version.s3_path).resolve()
    if not source.is_relative_to(STORAGE_DIR.resolve()) or not source.is_file():
        raise NotFoundError("제출 파일을 찾을 수 없습니다.")
    await anyio.to_thread.run_sync(lambda: HEAD_DIR.mkdir(parents=True, exist_ok=True))
    target = HEAD_DIR / source.name
    if target.exists():
        raise ConflictError("동일한 저장 파일이 이미 존재합니다.")
    await anyio.to_thread.run_sync(lambda: shutil.move(source, target))
    version.s3_path = target.relative_to(BASE_DIR).as_posix()
    return source, target


async def _complete_approval(db, document, version, approval):
    version.version_number = await doc_repo.next_version_number(db, document.document_id)
    approval.status = ApprovalStatus.APPROVED
    approval.decided_at = datetime.now(UTC)
    document.head_version_id = version.version_id
    await db.flush()


async def approve_document(
    db: AsyncSession,
    approval_id: int,
    current_user: User,
):
    moved_from = None
    moved_to = None

    try:
        document, version, approval = await _get_pending_approval(
            db, approval_id, current_user
        )
        moved_from, moved_to = await _move_submission_to_head(document, version)
        await _complete_approval(db, document, version, approval)

        response = DocumentApproveResponse(
            document_id=document.document_id,
            version_id=version.version_id,
            version_number=version.version_number,
            approval_id=approval.approval_id,
            status=approval.status,
            name=version.name,
        )

        await db.commit()
        return response
    except Exception:
        try:
            await db.rollback()
        finally:
            if moved_to is not None:
                await anyio.to_thread.run_sync(
                    lambda: shutil.move(moved_to, moved_from)
                )
        raise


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
            source = (BASE_DIR / version.s3_path).resolve()
            if not source.is_relative_to(STORAGE_DIR.resolve()):
                raise AppError("허용되지 않은 제출 파일 경로입니다.")

            # commit 전에는 이름만 바꿔두고, 실패하면 복구한다.
            if source.is_file():
                staged = STORAGE_DIR / f".{uuid4().hex}.rejected"
                await anyio.to_thread.run_sync(lambda: source.rename(staged))
                original_path, staged_path = source, staged

        version.s3_path = None
        version.version_number = None
        approval.status = ApprovalStatus.REJECTED
        approval.reject_reason = reject_reason
        approval.decided_at = datetime.now(UTC)

        # document와 기존 HEAD, 제출 버전과 승인 이력은 삭제하지 않는다.
        await db.flush()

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
                await anyio.to_thread.run_sync(
                    lambda: staged_path.rename(original_path)
                )
        raise

    # DB에서 반려가 확정된 뒤 실제 파일을 삭제한다.
    # 삭제 실패를 승인 상태 rollback으로 취급하지 않고, 잔여 경로를 로그로 남긴다.
    if staged_path is not None:
        try:
            await anyio.to_thread.run_sync(lambda: staged_path.unlink(missing_ok=True))
        except OSError:
            logger.exception("반려된 임시 파일 삭제 실패: %s", staged_path)

    return response
