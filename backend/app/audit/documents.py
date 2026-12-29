"""문서 API(app.documents.router)에 붙이는 감사 로그 기록 함수.

조회 등은 @audited(...)로 연결하고, 제출·승인·반려는 업무 서비스의
before_commit 콜백으로 연결해 업무 데이터와 감사 기록을 함께 확정한다.
"""

from pathlib import PurePosixPath
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import repository as audit_repo
from app.audit import service as audit_service
from app.core.enums import ApprovalMode, ApprovalStatus, AuditAction, AuditChannel
from app.core.exceptions import ForbiddenError
from app.documents import repository as doc_repo
from app.documents import service as doc_service
from app.documents.models import DocumentVersion
from app.documents.schemas import (
    ApprovalApproverUpdateResponse,
    ApprovalRequestResponse,
    DocumentApproveResponse,
    DocumentRejectResponse,
    DocumentVersionAnalysisResult,
)
from app.organizations.models import User


def _file_detail(version: DocumentVersion) -> dict:
    metadata = version.analysis_metadata or {}
    filename = metadata.get("original_filename")
    if filename is None and version.s3_path:
        filename = PurePosixPath(version.s3_path).name
    return {"filename": filename, "file_size": metadata.get("file_size")}


def _overwrite_count(version: DocumentVersion) -> int | None:
    overwrite = (version.analysis_metadata or {}).get("overwrite")
    return overwrite.get("count") if isinstance(overwrite, dict) else None


# HEAD 문서 열람: 상세 조회한 버전이 그 문서의 HEAD일 때만, 같은 사람·버전은 10분에 한 번
async def record_view(
    db: AsyncSession,
    user: User,
    _: dict[str, Any],
    result: DocumentVersionAnalysisResult,
    *,
    channel: AuditChannel = AuditChannel.WEB,
) -> None:
    document = await doc_repo.get_document(db, result.document_id)
    if document is None or document.head_version_id != result.version_id:
        return
    if not await audit_service.first_view_in_window(user.user_id, result.version_id):
        return
    await audit_service.record(
        db,
        user,
        project_id=document.project_id,
        action=AuditAction.VIEW,
        document_id=document.document_id,
        version_id=result.version_id,
        target_name=result.name,
        detail={"version_number": result.version_number},
        channel=channel,
    )


# 원본 다운로드: 응답이 파일이라 인자로 버전을 다시 찾는다 (권한 확인 포함, 읽기만 함)
async def record_download(
    db: AsyncSession, user: User, kwargs: dict[str, Any], _: Any
) -> None:
    version, _key = await doc_service.resolve_document_download(
        db, user, filename=kwargs.get("filename"), version_id=kwargs.get("version_id")
    )
    document = await doc_repo.get_document(db, version.document_id)
    await audit_service.record(
        db,
        user,
        project_id=document.project_id,
        action=AuditAction.DOWNLOAD,
        document_id=document.document_id,
        version_id=version.version_id,
        target_name=version.name,
        detail={"version_number": version.version_number, **_file_detail(version)},
    )


# HEAD 문서 논리 삭제: 삭제된 뒤에도 문서명과 버전은 감사 로그에 보관한다.
async def record_delete(
    db: AsyncSession, user: User, kwargs: dict[str, Any], _: Any
) -> None:
    document = await doc_repo.get_document(db, kwargs["document_id"])
    head = await doc_repo.get_version(db, document.head_version_id)
    log = await audit_service.record(
        db,
        user,
        project_id=document.project_id,
        action=AuditAction.DELETE,
        document_id=document.document_id,
        version_id=head.version_id,
        target_name=head.name,
        detail={"version_number": head.version_number, "deletion_mode": "SOFT"},
    )
    if log is None:
        raise ForbiddenError("문서를 삭제할 프로젝트 멤버 권한이 없습니다.")


# 업로드(승인 요청): 버전이 생기는 시점. 자기 승인·승인 생략은 같은 요청에서 바로 반영되므로 승인도 함께 남긴다.
# 경미한 변경 자동 반영은 승인 기록을 남기지 않는다.
async def record_upload(
    db: AsyncSession,
    user: User,
    _: dict[str, Any],
    result: ApprovalRequestResponse,
    *,
    channel: AuditChannel = AuditChannel.WEB,
) -> None:
    # 같은 제출의 재시도는 기존 응답을 그대로 돌려주므로 다시 남기지 않는다
    if await audit_repo.exists_log(db, result.version_id, AuditAction.UPLOAD):
        return
    version = await doc_repo.get_version(db, result.version_id)
    document = await doc_repo.get_document(db, result.document_id)
    detail_row = await doc_repo.get_version_detail(db, result.version_id)
    mode = result.approval_mode
    overwrite = _overwrite_count(version)
    common = {
        "project_id": document.project_id,
        "document_id": document.document_id,
        "version_id": version.version_id,
        "target_name": version.name,
        "channel": channel,
    }
    await audit_service.record(
        db,
        user,
        action=AuditAction.UPLOAD,
        detail={
            "approval_id": result.approval_id,
            "approval_mode": mode.value,
            "base_version_number": detail_row.base_version_number if detail_row else None,
            "approver_name": detail_row.approver
            if detail_row and mode == ApprovalMode.NORMAL
            else None,
            "overwrite_count": overwrite,
            **_file_detail(version),
        },
        **common,
    )
    if mode in (ApprovalMode.SELF, ApprovalMode.SKIP):
        await audit_service.record(
            db,
            user,
            action=AuditAction.APPROVE,
            detail={
                "approval_id": result.approval_id,
                "approval_mode": mode.value,
                "version_number": result.version_number,
                "overwrite_count": overwrite,
            },
            **common,
        )


async def _record_approve(
    db: AsyncSession,
    user: User,
    approval_id: int,
    version_id: int,
    *,
    channel: AuditChannel = AuditChannel.WEB,
) -> None:
    approval = await doc_repo.get_approval(db, approval_id)
    version = await doc_repo.get_version(db, version_id)
    document = await doc_repo.get_document(db, version.document_id)
    await audit_service.record(
        db,
        user,
        project_id=document.project_id,
        action=AuditAction.APPROVE,
        channel=channel,
        document_id=document.document_id,
        version_id=version.version_id,
        target_name=version.name,
        detail={
            "approval_id": approval.approval_id,
            "approval_mode": approval.approval_mode.value,
            "version_number": version.version_number,
        },
    )


# 승인권자의 승인
async def record_approve(
    db: AsyncSession,
    user: User,
    _: dict[str, Any],
    result: DocumentApproveResponse,
    *,
    channel: AuditChannel = AuditChannel.WEB,
) -> None:
    await _record_approve(db, user, result.approval_id, result.version_id, channel=channel)


# 승인권자 변경: 제출자가 자기 자신(PM·PL)으로 바꾸면 그 자리에서 자기 승인으로 반영된다
async def record_approver_change(
    db: AsyncSession, user: User, _: dict[str, Any], result: ApprovalApproverUpdateResponse
) -> None:
    if result.status == ApprovalStatus.APPROVED:
        await _record_approve(db, user, result.approval_id, result.version_id)


# 승인권자의 반려 (반려된 버전은 번호·파일이 지워져도 기록에는 남는다)
async def record_reject(
    db: AsyncSession,
    user: User,
    _: dict[str, Any],
    result: DocumentRejectResponse,
    *,
    channel: AuditChannel = AuditChannel.WEB,
) -> None:
    document = await doc_repo.get_document(db, result.document_id)
    version = await doc_repo.get_version(db, result.version_id)
    await audit_service.record(
        db,
        user,
        project_id=document.project_id,
        action=AuditAction.REJECT,
        channel=channel,
        document_id=result.document_id,
        version_id=result.version_id,
        target_name=version.name,
        detail={"approval_id": result.approval_id, "reject_reason": result.reject_reason},
    )
