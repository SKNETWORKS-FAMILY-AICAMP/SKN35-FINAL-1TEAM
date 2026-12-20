"""공통 승인 잠금·권한 확인·HEAD 확정과 커밋 후 처리."""

import logging
from datetime import UTC, datetime
from pathlib import PurePosixPath

import anyio
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.document_workflow import with_embedding_status
from app.core.enums import (
    YN,
    ApprovalStatus,
)
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.core.redis_keys import PROMOTION_REGISTRY
from app.documents import repository as doc_repo
from app.documents import storage_service, workflow_state
from app.organizations.models import User
from app.projects import repository as project_repo
from app.projects.service import can_approve
from app.storage.base import file_sha256
from app.storage.keys import company_key

logger = logging.getLogger(__name__)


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


async def load_submitted_approval(db: AsyncSession, approval_id: int, current_user: User):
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


async def load_pending_approval(db: AsyncSession, approval_id: int, current_user: User):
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


async def promote_submission_to_head(db, document, version, company_id: int):
    if document.head_version_id != version.base_version_id:
        raise ConflictError("현재 HEAD와 기준 버전이 다릅니다.")
    if not version.s3_path:
        raise NotFoundError("제출 파일을 찾을 수 없습니다.")
    source = storage_service.resolve_document_key(version.s3_path, company_id, area="temp")
    target = company_key(company_id, "head", PurePosixPath(source).name)
    await doc_repo.lock_upload_submission(db, PurePosixPath(source).stem)
    source_exists = await storage_service.storage_call("exists", source)
    if source_exists:
        async with storage_service.open_storage(source) as path:
            if version.file_hash:
                await storage_service.verify_file_hash(path, version.file_hash)
            else:
                version.file_hash = await anyio.to_thread.run_sync(file_sha256, path)
    elif not version.file_hash:
        raise NotFoundError("제출 파일을 찾을 수 없습니다.")

    target_exists = await storage_service.storage_call("exists", target)
    if target_exists:
        if await doc_repo.storage_key_is_referenced(db, target):
            raise ConflictError("다른 버전이 사용하는 승인 원본 경로입니다.")
        # 이전 시도가 복사를 끝냈다면 같은 해시의 미확정 사본만 재사용한다.
        async with storage_service.open_storage(target) as path:
            await storage_service.verify_file_hash(path, version.file_hash)
    elif not source_exists:
        raise NotFoundError("제출 파일을 찾을 수 없습니다.")

    # Redis가 일시 중단되어도 원본 두 개와 DB 경로로 복구할 수 있다.
    try:
        await workflow_state.redis_client.hset(PROMOTION_REGISTRY, target, source)
    except RedisError:
        logger.exception("승인 파일 복구 목록 등록 실패: version=%s", version.version_id)
    if not target_exists:
        await storage_service.storage_call("copy", source, target)
        async with storage_service.open_storage(target) as path:
            await storage_service.verify_file_hash(path, version.file_hash)
    version.s3_path = target
    return source, target


async def after_approval_commit(promotion, version_id: int, *, approved: bool) -> None:
    if promotion is not None:
        source, target = promotion
        try:
            await storage_service.storage_call("delete", source)
            await workflow_state.redis_client.hdel(PROMOTION_REGISTRY, target)
        except (AppError, RedisError):
            logger.exception("승인 임시 원본 정리 실패: version=%s", version_id)
    if approved:
        await workflow_state.send_task(workflow_state.EMBED_TASK, version_id)


async def complete_approval(db, document, version, approval):
    version.version_number = await doc_repo.next_version_number(
        db, document.document_id
    )
    approval.status = ApprovalStatus.APPROVED
    version.analysis_metadata = with_embedding_status(version.analysis_metadata, "PENDING")
    approval.decided_at = datetime.now(UTC)
    document.head_version_id = version.version_id
    await db.flush()



async def delete_submission_files(keys: list[str]) -> None:
    """Delete temp objects only after the approval decision has committed."""
    for key in keys:
        await storage_service.storage_call("delete", key)



def validate_impact_teams(teams, selected: list[str]) -> dict[str, int]:
    by_name = {team.name: team.project_team_id for team in teams}
    if len(set(selected)) != len(selected) or any(name not in by_name for name in selected):
        raise AppError("프로젝트의 영향 팀을 중복 없이 선택해주세요.")
    return by_name
