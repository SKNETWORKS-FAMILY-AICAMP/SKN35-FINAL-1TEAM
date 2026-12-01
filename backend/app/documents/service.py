import hashlib
import json
import logging
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import anyio
from fastapi.responses import FileResponse
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import YN, ApprovalStatus, DocumentGrade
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
    AnalysisResult,
    AnalysisStep,
    ApprovalRequest,
    CreateSubmissionRequest,
    CreateSubmissionResponse,
    DocumentApproveResponse,
    DocumentRejectResponse,
    DocumentResubmitRequest,
    DocumentSummary,
    DocumentUploadResponse,
    NewDocumentUploadRequest,
    SubmissionAnalysisResponse,
    UpdateDocumentUploadRequest,
)
from app.organizations.models import User

logger = logging.getLogger(__name__)

# backend 디렉터리
BASE_DIR = Path(__file__).resolve().parents[2]

# 파일 저장 루트
STORAGE_DIR = BASE_DIR / "storage" / "temp"
HEAD_DIR = BASE_DIR / "storage" / "head"

# 파일 크기 제한: 50MB
MAX_FILE_SIZE = 50 * 1024 * 1024

# 한 번에 읽을 크기: 1MB
CHUNK_SIZE = 1024 * 1024


def _draft_key(stored_filename: str) -> str:
    return f"documents:draft:{stored_filename}"


async def _save_draft(stored_filename: str, draft: dict):
    # 승인자와 분석 전 상태는 기존 DB 스키마를 바꾸지 않고 Redis에 보관한다.
    # 만료시키지 않는다. 운영 시 Redis 영속화가 필요하다.
    try:
        await redis_client.set(
            _draft_key(stored_filename), json.dumps(draft, ensure_ascii=False)
        )
    except RedisError as exc:
        raise ServiceUnavailableError(
            "문서 분석 상태 저장소에 연결할 수 없습니다."
        ) from exc


async def _load_draft(stored_filename: str) -> dict:
    try:
        value = await redis_client.get(_draft_key(stored_filename))
    except RedisError as exc:
        raise ServiceUnavailableError(
            "문서 분석 상태 저장소에 연결할 수 없습니다."
        ) from exc
    if value is None:
        raise NotFoundError("업로드한 문서의 분석 정보를 찾을 수 없습니다.")
    return json.loads(value)


async def upload_new_document(
    db: AsyncSession,
    body: NewDocumentUploadRequest,
    current_user: User,
):
    return await _upload_document(db, body, current_user)


async def upload_updated_document(
    db: AsyncSession,
    body: UpdateDocumentUploadRequest,
    current_user: User,
):
    return await _upload_document(db, body, current_user)


async def resubmit_document(
    db: AsyncSession,
    body: DocumentResubmitRequest,
    current_user: User,
):
    return await _upload_document(db, body, current_user)


async def _upload_document(
    db: AsyncSession,
    body: NewDocumentUploadRequest
    | UpdateDocumentUploadRequest
    | DocumentResubmitRequest,
    current_user: User,
):
    stored_path = None
    file_created = False
    draft_saved = False

    try:
        document = None
        rejected_version = None
        rejected_approval = None

        if isinstance(body, DocumentResubmitRequest):
            rejected_version = await doc_repo.get_version(db, body.version_id)
            if rejected_version is None:
                raise NotFoundError("재제출할 버전을 찾을 수 없습니다.")

            document = await doc_repo.get_document_for_update(
                db, rejected_version.document_id
            )
            if document is None or document.is_deleted == YN.Y:
                raise NotFoundError("문서를 찾을 수 없습니다.")

            rejected_approval = await doc_repo.get_approval_for_version(
                db, rejected_version.version_id
            )

            # 프로젝트·팀·공개 범위는 반려된 제출에서 가져온다.
            body = NewDocumentUploadRequest(
                file=body.file,
                project_id=document.project_id,
                project_team_id=rejected_version.project_team_id,
                to_user_id=body.to_user_id,
                name=body.name if body.name is not None else rejected_version.name,
                change_note=body.change_note,
                document_grade=rejected_version.document_grade,
            )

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

        project = await doc_repo.get_project(db, body.project_id)
        if project is None or project.company_id != current_user.company_id:
            raise NotFoundError("프로젝트를 찾을 수 없습니다.")

        uploader = await doc_repo.get_member(db, body.project_id, current_user.user_id)
        if uploader is None:
            raise ForbiddenError("프로젝트 멤버만 문서를 업로드할 수 있습니다.")

        team = await doc_repo.get_team(db, body.project_team_id)
        if team is None or team.project_id != body.project_id:
            raise NotFoundError("프로젝트 팀을 찾을 수 없습니다.")

        if uploader.project_team_id != body.project_team_id:
            raise ForbiddenError("소속 팀의 문서만 업로드할 수 있습니다.")

        approver = await doc_repo.get_approver(db, body.to_user_id)
        if approver is None or approver.project_id != body.project_id:
            raise NotFoundError("프로젝트 승인자를 찾을 수 없습니다.")

        if approver.is_approval != YN.Y:
            raise ForbiddenError("선택한 멤버에게 승인 권한이 없습니다.")

        if approver.project_member_id == uploader.project_member_id:
            raise AppError("본인을 승인자로 지정할 수 없습니다.")

        base_version_id = None
        version_number = None  # 신규·수정·재제출 모두 승인할 때 번호를 부여한다.

        if rejected_version is not None:
            if rejected_version.upload_user != uploader.project_member_id:
                raise ForbiddenError("원래 제출자만 재제출할 수 있습니다.")

            if (
                rejected_approval is None
                or rejected_approval.status != ApprovalStatus.REJECTED
            ):
                raise ConflictError("반려된 제출만 재제출할 수 있습니다.")

            if document.head_version_id != rejected_version.base_version_id:
                raise ConflictError(
                    "반려 이후 HEAD가 변경되었습니다. 현재 HEAD를 기준으로 수정본을 제출해주세요."
                )

            if await doc_repo.has_pending_approval(db, document.document_id):
                raise ConflictError("이미 승인 대기 중인 버전이 있습니다.")

            base_version_id = rejected_version.base_version_id
        elif isinstance(body, UpdateDocumentUploadRequest):
            document = await doc_repo.get_document_for_update(db, body.document_id)
            if (
                document is None
                or document.project_id != body.project_id
                or document.is_deleted == YN.Y
            ):
                raise NotFoundError("문서를 찾을 수 없습니다.")

            base = await doc_repo.get_version(db, body.base_version_id)
            if base is None or base.document_id != document.document_id:
                raise AppError("기준 버전이 해당 문서의 버전이 아닙니다.")

            # if document.head_version_id != base.version_id:
            #     raise ConflictError("현재 HEAD와 기준 버전이 다릅니다.")

            if base.project_team_id != body.project_team_id:
                raise ForbiddenError("문서 소유 팀이 일치하지 않습니다.")

            if await doc_repo.has_pending_approval(db, document.document_id):
                raise ConflictError("이미 승인 대기 중인 버전이 있습니다.")

            base_version_id = base.version_id
            version_number = None  # 수정본은 승인할 때 버전 번호를 확정한다.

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

        file_path = stored_path.relative_to(BASE_DIR).as_posix()

        if document is None:
            document = await doc_repo.create_document(db, body.project_id)

        version = await doc_repo.create_document_version(
            db,
            document_id=document.document_id,
            project_team_id=body.project_team_id,
            name=name,
            upload_user=uploader.project_member_id,
            version_number=version_number,
            base_version_id=base_version_id,
            s3_path=file_path,
            file_hash=digest.hexdigest(),
            change_note=body.change_note,
            document_grade=body.document_grade,
        )

        await _save_draft(
            stored_filename,
            {
                "version_id": version.version_id,
                "file_name": original_filename,
                "to_user_id": approver.project_member_id,
                "started": False,
            },
        )
        draft_saved = True

        response = DocumentUploadResponse(
            document_id=document.document_id,
            version_id=version.version_id,
            approval_id=None,
            version_number=version.version_number,
            # 기존 프론트 타입 호환용. 실제 승인 대기 행은 아직 생성하지 않는다.
            status=ApprovalStatus.PENDING,
            original_filename=original_filename,
            stored_filename=stored_filename,
            file_path=file_path,
            file_size=file_size,
            user_id=current_user.user_id,
            project_id=body.project_id,
        )

        # commit 실패까지 이 범위에서 처리해야 임시 파일도 함께 정리할 수 있다.
        await db.commit()
    except Exception:
        try:
            await db.rollback()
        finally:
            if file_created:
                await anyio.to_thread.run_sync(
                    lambda: stored_path.unlink(missing_ok=True)
                )
            if draft_saved:
                try:
                    await redis_client.delete(_draft_key(stored_path.name))
                except RedisError:
                    logger.exception("실패한 업로드의 분석 상태 정리 실패")
        raise
    finally:
        await body.file.close()

    return response


async def _get_owned_submission(db: AsyncSession, version_id: int, current_user: User):
    version = await doc_repo.get_version(db, version_id)
    if version is None:
        raise NotFoundError("제출 버전을 찾을 수 없습니다.")
    
    document = await doc_repo.get_document_for_update(db, version.document_id)
    if document is None or document.is_deleted == YN.Y:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    
    project = await doc_repo.get_project(db, document.project_id)
    if project is None or project.company_id != current_user.company_id:
        raise NotFoundError("프로젝트를 찾을 수 없습니다.")
    
    member = await doc_repo.get_member(db, document.project_id, current_user.user_id)
    if member is None or member.project_member_id != version.upload_user:
        raise ForbiddenError("제출자만 분석 및 승인 요청을 처리할 수 있습니다.")
    
    if not version.s3_path:
        raise ConflictError("제출 파일이 없습니다. 다시 업로드해주세요.")
    
    draft = await _load_draft(Path(version.s3_path).name)
    if draft["version_id"] != version.version_id:
        raise ConflictError("업로드 정보가 제출 버전과 일치하지 않습니다.")
    
    return document, version, member, draft


async def create_submission(
    db: AsyncSession, body: CreateSubmissionRequest, current_user: User
):
    if Path(body.storedFilename).name != body.storedFilename or any(
        char in body.storedFilename for char in ("/", "\\", ":", "\x00")
    ):
        raise AppError("올바르지 않은 저장 파일명입니다.")
    
    draft = await _load_draft(body.storedFilename)
    document, version, _, draft = await _get_owned_submission(
        db, draft["version_id"], current_user
    )

    if (
        Path(version.s3_path).name != body.storedFilename
        or body.fileName != draft["file_name"]
    ):
        raise AppError("업로드한 파일 정보와 일치하지 않습니다.")
    
    if await doc_repo.get_approval_for_version(db, version.version_id) is not None:
        raise ConflictError("이미 승인 요청한 제출입니다.")
    
    if body.mode == "new":
        if (
            version.base_version_id is not None
            or body.documentId is not None
            or body.baseVersion is not None
        ):
            raise AppError("새 문서는 기준 문서와 기준 버전을 지정할 수 없습니다.")
    else:
        base = (
            await doc_repo.get_version(db, version.base_version_id)
            if version.base_version_id
            else None
        )
        if (
            base is None
            or body.documentId != str(document.document_id)
            or body.baseVersion != f"v{base.version_number}"
        ):
            raise AppError("기준 문서 또는 버전이 업로드 정보와 일치하지 않습니다.")
        if document.head_version_id != base.version_id:
            raise ConflictError("현재 HEAD와 기준 버전이 다릅니다.")
    
    draft.update(started=True, mode=body.mode)

    await _save_draft(body.storedFilename, draft)
    return CreateSubmissionResponse(id=str(version.version_id))


async def _analyze_submission(
    version, draft: dict, approver_name: str
) -> SubmissionAnalysisResponse:
    """분석 연결 지점. 현재는 화면 연동을 위한 빈 결과만 반환한다."""
    # TODO: 문서 parsing → paragraphs 연결 (담당 모듈 완성 후 연결).
    # TODO: 기존 문서만 base_version_id와 diff 수행.
    # TODO: 영향 팀 판정 → impactTeams, 요약 → summary 연결.
    steps = [AnalysisStep(label="문서 파싱", detail="미구현 · 빈 결과 반환")]
    if version.base_version_id is not None:
        steps.append(
            AnalysisStep(label="HEAD 차이 검사", detail="미구현 · 빈 결과 반환")
        )
    
    steps.append(AnalysisStep(label="영향 팀 판정", detail="미구현 · 빈 결과 반환"))

    return SubmissionAnalysisResponse(
        id=str(version.version_id),
        fileName=draft["file_name"],
        status="completed",
        steps=steps,
        completedSteps=0,
        result=AnalysisResult(approvers=approver_name),
        placeholder=True,
    )


async def get_submission_analysis(
    db: AsyncSession, submission_id: int, current_user: User
):
    _, version, _, draft = await _get_owned_submission(db, submission_id, current_user)

    if not draft["started"]:
        raise ConflictError("먼저 문서 분석을 실행해주세요.")
    
    approver = await doc_repo.get_approver(db, draft["to_user_id"])
    user = await db.get(User, approver.user_id) if approver else None

    return await _analyze_submission(version, draft, user.name if user else "")


async def request_submission_approval(
    db: AsyncSession,
    submission_id: int,
    body: ApprovalRequest,
    current_user: User,
):
    try:
        document, version, member, draft = await _get_owned_submission(
            db, submission_id, current_user
        )

        if not draft["started"]:
            raise ConflictError("먼저 문서 분석을 실행해주세요.")
        
        existing = await doc_repo.get_approval_for_version(db, version.version_id)

        if existing is not None:
            if existing.status == ApprovalStatus.PENDING:
                return  # 네트워크 재시도 시 승인 요청을 중복 생성하지 않는다.
            raise ConflictError("이미 처리된 제출입니다.")
        
        if document.head_version_id != version.base_version_id:
            raise ConflictError("현재 HEAD와 기준 버전이 다릅니다.")
        
        if await doc_repo.has_pending_approval(db, document.document_id):
            raise ConflictError("이미 승인 대기 중인 버전이 있습니다.")
        
        approver = await doc_repo.get_approver(db, draft["to_user_id"])

        if (
            approver is None
            or approver.project_id != document.project_id
            or approver.is_approval != YN.Y
            or approver.user_id == current_user.user_id
        ):
            raise ForbiddenError("지정한 승인자의 권한을 확인해주세요.")
        
        teams = await doc_repo.get_project_teams(db, document.project_id)

        if len(set(body.teams)) != len(body.teams) or any(
            name not in {team.name for team in teams} for name in body.teams
        ):
            raise AppError("프로젝트의 영향 팀을 중복 없이 선택해주세요.")
        
        # 팀 확정·제외 사유·수정 요약은 추후 분석 모듈에서 사용할 수 있게 보관.
        draft["approval_request"] = body.model_dump()

        await _save_draft(Path(version.s3_path).name, draft)
        await doc_repo.create_document_approval(
            db,
            version_id=version.version_id,
            to_user_id=approver.project_member_id,
            from_user_id=member.project_member_id,
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise


async def list_documents(db: AsyncSession, current_user: User):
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
    ) in await doc_repo.list_head_documents(db, current_user):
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
                name=version.name,
                team=team_name,
                owner=owner_name,
                version=version.version_number,
                scope=scopes[version.document_grade],
                updatedAt=version.created_at.isoformat(),
                pending=pending,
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
    if not file_path.resolve().is_relative_to(file_path.resolve()):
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
    approval = await doc_repo.get_approval_for_version(db, version.version_id)
    if approval is None:
        raise NotFoundError("승인 요청을 찾을 수 없습니다.")
    if (
        approver is None
        or approver.is_approval != YN.Y
        or approval.to_user_id != approver.project_member_id
        or approval.from_user_id == approver.project_member_id
        or version.upload_user == approver.project_member_id
    ):
        raise ForbiddenError("지정된 승인자만 처리할 수 있습니다.")

    if approval.status != ApprovalStatus.PENDING:
        raise ConflictError("이미 처리된 승인 요청입니다.")

    return document, version, approval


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
        if document.head_version_id != version.base_version_id:
            raise ConflictError("현재 HEAD와 기준 버전이 다릅니다.")

        if not version.s3_path:
            raise NotFoundError("제출 파일을 찾을 수 없습니다.")

        source = (BASE_DIR / version.s3_path).resolve()
        if not source.is_relative_to(STORAGE_DIR.resolve()) or not source.is_file():
            raise NotFoundError("제출 파일을 찾을 수 없습니다.")

        number = await doc_repo.next_version_number(db, document.document_id)
        await anyio.to_thread.run_sync(
            lambda: HEAD_DIR.mkdir(parents=True, exist_ok=True)
        )

        target = HEAD_DIR / source.name
        if target.exists():
            raise ConflictError("동일한 저장 파일이 이미 존재합니다.")

        await anyio.to_thread.run_sync(lambda: shutil.move(source, target))

        moved_from, moved_to = source, target
        version.s3_path = target.relative_to(BASE_DIR).as_posix()
        version.version_number = number
        approval.status = ApprovalStatus.APPROVED
        approval.decided_at = datetime.now(UTC)
        document.head_version_id = version.version_id

        await db.flush()

        response = DocumentApproveResponse(
            document_id=document.document_id,
            version_id=version.version_id,
            version_number=number,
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
