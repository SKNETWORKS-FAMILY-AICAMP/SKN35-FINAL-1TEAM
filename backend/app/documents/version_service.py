"""문서 버전과 목록 조회, 다운로드, 삭제 및 문서 승인 정책."""

from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app.core.enums import (
    YN,
    AnalysisStatus,
    ApprovalStatus,
    DocumentGrade,
    ProjectMemberRole,
)
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.documents import repository as doc_repo
from app.documents import storage_service
from app.documents.schemas import (
    DocumentApprovalPolicyRequest,
    DocumentSummary,
    DocumentVersionAnalysisResult,
)
from app.notifications import service as notification_service
from app.organizations.models import User
from app.projects import repository as project_repo
from app.projects.service import get_my_project
from app.storage import InvalidStorageKey
from app.storage.keys import company_key


def has_analysis_snapshot(metadata: dict | None) -> bool:
    # 레거시 버전의 취소·반려 파일 정리 정보만 저장된 경우에는 분석 결과가 없다.
    return metadata is not None and (not metadata or bool(set(metadata) - {"canceled_storage_key", "rejected_storage_keys", "embedding"}))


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
    if not has_analysis_snapshot(version.analysis_metadata):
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
            "project_id": document.project_id,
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
        decided_at,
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
                # 업로드 시각이 아니라 HEAD로 반영(승인)된 시각. 전체 현황 화면과 같은 기준
                updatedAt=(decided_at or version.created_at).isoformat(),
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
            filename = storage_service.resolve_document_key(filename, current_user.company_id)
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
    key = storage_service.resolve_document_key(version.s3_path, current_user.company_id)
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
    context = storage_service.open_storage(key)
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
