"""감사 로그 기록·조회.

기록은 라우터에 붙인 @audited 데코레이터(app.audit.decorators)가 API 성공 뒤에 부른다.
"""

import logging

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import repository as audit_repo
from app.audit.models import AuditLog
from app.audit.schemas import (
    AuditCategory,
    AuditLogItem,
    DocumentAccessAction,
    DocumentAccessItem,
)
from app.core.enums import ApprovalMode, AuditAction, AuditChannel
from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.redis_keys import audit_view_key
from app.db.redis import redis_client
from app.documents import repository as doc_repo
from app.documents import service as doc_service
from app.organizations.models import User
from app.projects import repository as project_repo
from app.projects.models import ProjectMemberRole
from app.projects.service import get_my_project

logger = logging.getLogger(__name__)

# 같은 사람이 같은 버전을 다시 열어도 이 시간 안에는 한 번만 남긴다 (화면 재조회 때문)
VIEW_DEDUPE_SECONDS = 600
# 감사 로그를 볼 수 있는 팀 (PM·PL 외)
AUDIT_VIEWER_TEAM = "PMO"

CATEGORY_ACTIONS: dict[str, list[AuditAction]] = {
    "SUBMISSION": [AuditAction.UPLOAD, AuditAction.APPROVE, AuditAction.REJECT, AuditAction.DELETE],
    "ACCESS": [AuditAction.VIEW, AuditAction.DOWNLOAD],
}
ACTION_LABEL = {
    AuditAction.VIEW: "열람",
    AuditAction.DOWNLOAD: "다운로드",
    AuditAction.UPLOAD: "업로드",
    AuditAction.APPROVE: "승인",
    AuditAction.REJECT: "반려",
    AuditAction.DELETE: "삭제",
}
UPLOAD_MODE_TEXT = {
    ApprovalMode.SELF.value: "자기 승인으로 바로 반영",
    ApprovalMode.SKIP.value: "승인 생략 문서라 바로 반영",
    ApprovalMode.MINOR.value: "경미한 변경으로 자동 반영",
}


# ---------- 기록 ----------


async def record(
    db: AsyncSession,
    user: User,
    *,
    project_id: int,
    action: AuditAction,
    target_name: str,
    document_id: int | None = None,
    version_id: int | None = None,
    detail: dict | None = None,
    channel: AuditChannel = AuditChannel.WEB,
) -> AuditLog | None:
    """한 건 기록. 이름·역할은 기록 시점 값을 저장한다."""
    member = await project_repo.get_project_member(db, project_id, user.user_id)
    if member is None:
        # 권한 확인을 통과한 요청이라 생기지 않지만, 역할 없이 남길 수는 없다
        logger.warning(
            "audit skipped: user %s is not a member of project %s", user.user_id, project_id
        )
        return None
    log = AuditLog(
        company_id=user.company_id,
        project_id=project_id,
        actor_user_id=user.user_id,
        actor_name=user.name,
        actor_role=member.role,
        action=action,
        channel=channel,
        document_id=document_id,
        version_id=version_id,
        target_name=target_name,
        detail={key: value for key, value in (detail or {}).items() if value is not None},
    )
    await audit_repo.add_log(db, log)
    return log


async def first_view_in_window(user_id: int, version_id: int) -> bool:
    """열람 중복 방지. Redis가 안 되면 기록 쪽으로 둔다 (누락보다 중복이 낫다)."""
    try:
        return bool(
            await redis_client.set(
                audit_view_key(user_id, version_id), "1", nx=True, ex=VIEW_DEDUPE_SECONDS
            )
        )
    except RedisError:
        logger.warning("audit view dedupe unavailable", exc_info=True)
        return True


# ---------- 조회 ----------


async def ensure_can_view(db: AsyncSession, current_user: User, project_id: int) -> None:
    """PM·PL·PMO 팀만 감사 로그를 본다. 프로젝트 멤버가 아니면 404."""
    _, member = await get_my_project(db, current_user, project_id)
    if member.role in (ProjectMemberRole.PM, ProjectMemberRole.PL):
        return
    if member.project_team_id is not None:
        team = await project_repo.get_project_team(db, project_id, member.project_team_id)
        if team is not None and team.name == AUDIT_VIEWER_TEAM:
            return
    raise ForbiddenError("감사 로그는 PM·PL·PMO만 볼 수 있습니다.")


async def list_audit_logs(
    db: AsyncSession,
    current_user: User,
    project_id: int,
    *,
    category: AuditCategory | None = None,
    action: AuditAction | None = None,
    keyword: str | None = None,
    before_id: int | None = None,
    limit: int = 50,
) -> list[AuditLogItem]:
    await ensure_can_view(db, current_user, project_id)
    actions = CATEGORY_ACTIONS[category] if category else None
    if action is not None:
        if actions is not None and action not in actions:
            return []
        actions = [action]
    logs = await audit_repo.list_logs(
        db,
        project_id,
        actions=actions,
        keyword=(keyword or "").strip() or None,
        before_id=before_id,
        limit=limit,
    )
    return [to_item(log) for log in logs]


async def list_document_access(
    db: AsyncSession,
    current_user: User,
    document_id: int,
    *,
    action: DocumentAccessAction | None = None,
    before_id: int | None = None,
    limit: int = 50,
) -> list[DocumentAccessItem]:
    """문서 이력: 그 문서의 열람·다운로드 기록. HEAD 버전을 볼 수 있는 사람이면 본다."""
    document = await doc_repo.get_document(db, document_id)
    if document is None or document.head_version_id is None:
        raise NotFoundError("문서를 찾을 수 없습니다.")
    # 문서 열람과 같은 기준 (회사·프로젝트 멤버·공개 범위·삭제 여부)
    await doc_service._readable_version(db, document.head_version_id, current_user)
    logs = await audit_repo.list_document_logs(
        db,
        document_id,
        actions=[AuditAction(action)] if action else CATEGORY_ACTIONS["ACCESS"],
        before_id=before_id,
        limit=limit,
    )
    return [
        DocumentAccessItem(
            id=str(log.audit_log_id),
            at=log.created_at,
            actor=log.actor_name,
            action=log.action.value,
            version_id=log.version_id,
            version_number=(log.detail or {}).get("version_number"),
            file=_file_text(log.detail or {}) if log.action == AuditAction.DOWNLOAD else None,
            channel=log.channel.value,
        )
        for log in logs
    ]


def _with_version(name: str, number: int | None) -> str:
    return f"{name} v{number}" if number is not None else name


def _file_text(detail: dict) -> str | None:
    filename = detail.get("filename")
    if filename is None:
        return None
    size = detail.get("file_size")
    return f"{filename} ({size:,} B)" if isinstance(size, int) else filename


def to_item(log: AuditLog) -> AuditLogItem:
    """저장된 기록을 화면 한 줄로 바꾼다 (문구·배지는 여기서만 정한다)."""
    d = log.detail or {}
    mode = d.get("approval_mode")
    overwrite = d.get("overwrite_count")
    flag = None
    parts: list[str | None] = []
    target = log.target_name

    if log.action in (AuditAction.VIEW, AuditAction.DOWNLOAD):
        target = _with_version(log.target_name, d.get("version_number"))
        parts.append(_file_text(d) if log.action == AuditAction.DOWNLOAD else None)
    elif log.action == AuditAction.UPLOAD:
        base = d.get("base_version_number")
        target = f"{log.target_name} ({f'v{base} 기준' if base is not None else '새 문서'})"
        parts.append(
            UPLOAD_MODE_TEXT.get(mode)
            or (f"승인권자 {d['approver_name']} 지정" if d.get("approver_name") else None)
        )
        parts.append(_file_text(d))
    elif log.action == AuditAction.APPROVE:
        target = _with_version(log.target_name, d.get("version_number"))
        if mode == ApprovalMode.SELF.value:
            flag = "자기 승인"
            parts.append("본인 제출 문서")
        elif mode == ApprovalMode.SKIP.value:
            parts.append("승인 생략 문서")
            if overwrite:
                flag = "승인 없는 덮어쓰기"
                parts.append(f"덮어쓰기 경고(사라진 문단 {overwrite}곳)를 확인하고 반영")
    elif log.action == AuditAction.REJECT:
        parts.append(f"사유: {d['reject_reason']}" if d.get("reject_reason") else None)
    elif log.action == AuditAction.DELETE:
        target = _with_version(log.target_name, d.get("version_number"))
        parts.append(f"{log.actor_role.value} 권한으로 논리 삭제")
        parts.append("원본 파일 30일 보존 후 영구 삭제 대상")

    if log.channel != AuditChannel.WEB:
        parts.append(log.channel.value)

    return AuditLogItem(
        id=str(log.audit_log_id),
        at=log.created_at,
        actor=log.actor_name,
        category="ACCESS" if log.action in CATEGORY_ACTIONS["ACCESS"] else "SUBMISSION",
        action=ACTION_LABEL[log.action],
        target=target,
        detail=" · ".join(part for part in parts if part),
        flag=flag,
        channel=log.channel.value,
    )
