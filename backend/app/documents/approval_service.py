"""승인권자 변경, 영향 팀 수정, 승인·반려·취소 및 HEAD 확정."""

import logging
from datetime import UTC, datetime
from pathlib import PurePosixPath
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import (
    YN,
    ApprovalMode,
    ApprovalStatus,
    DocumentGrade,
)
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.documents import approval_state, storage_service
from app.documents import repository as doc_repo
from app.documents.models import VersionTeamImpact
from app.documents.schemas import (
    ApprovalApproverUpdateRequest,
    ApprovalApproverUpdateResponse,
    DocumentApproveResponse,
    DocumentRejectResponse,
    ImpactTeamsUpdateRequest,
    ImpactTeamsUpdateResponse,
    PendingApprovalRequest,
)
from app.notifications import service as notification_service
from app.organizations.models import User
from app.projects import repository as project_repo
from app.projects.service import can_approve, get_my_project
from app.storage.keys import company_key

logger = logging.getLogger(__name__)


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
        document, version, approval = await approval_state.load_submitted_approval(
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
            promotion = await approval_state.promote_submission_to_head(
                db, document, version, current_user.company_id
            )
            await approval_state.complete_approval(db, document, version, approval)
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
    await approval_state.after_approval_commit(promotion, version.version_id, approved=self_approval)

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
        document, version, approval = await approval_state.load_submitted_approval(
            db, approval_id, current_user
        )
        if approval.status not in (ApprovalStatus.PENDING, ApprovalStatus.CANCELED):
            raise ConflictError("승인 대기 중인 요청만 취소할 수 있습니다.")
        metadata = version.analysis_metadata or {}
        submitted_key = version.s3_path or metadata.get("canceled_storage_key")
        if submitted_key is not None:
            submitted_key = storage_service.resolve_document_key(
                submitted_key, current_user.company_id, area="temp"
            )

        if approval.status == ApprovalStatus.PENDING:
            if document.head_version_id == version.version_id:
                raise ConflictError("현재 HEAD 버전은 취소할 수 없습니다.")

            if version.s3_path:
                source = storage_service.resolve_document_key(
                    version.s3_path, current_user.company_id, area="temp"
                )
                staged = company_key(
                    current_user.company_id,
                    "temp",
                    f".{PurePosixPath(source).name}.{version.version_id}.canceled",
                )
                if await storage_service.storage_call("exists", staged):
                    raise ConflictError("취소 파일 정리가 진행 중입니다.")

                if await storage_service.storage_call("exists", source):
                    await storage_service.storage_call("move", source, staged)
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
                await storage_service.storage_call("move", staged_path, original_path)
        raise

    await notification_service.send_updates(refresh_user_ids)

    try:
        if cleanup_path is not None:
            await storage_service.storage_call("delete", cleanup_path)
        # S3의 현재 객체가 없어도 남아 있는 이전 버전·삭제 마커를 모두 파기한다.
        if submitted_key is not None:
            await storage_service.storage_call("delete", submitted_key)
    except ServiceUnavailableError as exc:
        logger.exception("취소된 임시 파일 삭제 실패: %s", cleanup_path)
        raise ServiceUnavailableError(
            "승인 요청은 취소되었으나 임시 파일을 삭제하지 못했습니다. 다시 시도해주세요."
        ) from exc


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
        document, version, approval = await approval_state.load_pending_approval(db, approval_id, current_user)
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


async def approve_document(
    db: AsyncSession,
    approval_id: int,
    current_user: User,
):
    promotion = None

    try:
        document, version, approval = await approval_state.load_pending_approval(
            db, approval_id, current_user
        )
        promotion = await approval_state.promote_submission_to_head(
            db, document, version, current_user.company_id
        )
        await approval_state.complete_approval(db, document, version, approval)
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

    await approval_state.after_approval_commit(promotion, version.version_id, approved=True)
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

        document, version, approval = await approval_state.load_pending_approval(
            db, approval_id, current_user
        )

        if version.s3_path:
            source = storage_service.resolve_document_key(
                version.s3_path, current_user.company_id, area="temp"
            )

            # commit 전에는 이름만 바꿔두고, 실패하면 복구한다.
            if await storage_service.storage_call("exists", source):
                staged = company_key(
                    current_user.company_id, "temp", f".{uuid4().hex}.rejected"
                )
                await storage_service.storage_call("move", source, staged)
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
                await storage_service.storage_call("move", staged_path, original_path)
        raise

    # DB에서 반려가 확정된 뒤 실제 파일을 삭제한다.
    # 제출자가 빠졌으면 delivery가 None이다 (알림 없이 반려만 확정)
    await notification_service.send_notifications([delivery] if delivery else [])
    await notification_service.send_updates(refresh_user_ids)
    # 삭제 실패를 승인 상태 rollback으로 취급하지 않고, 잔여 경로를 로그로 남긴다.
    if staged_path is not None:
        try:
            await storage_service.storage_call("delete", staged_path)
        except ServiceUnavailableError:
            logger.exception("반려된 임시 파일 삭제 실패: %s", staged_path)

    return response
