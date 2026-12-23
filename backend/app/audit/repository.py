from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.models import AuditLog
from app.audit.search import displayed_text_conditions
from app.core.enums import AuditAction

# 검색어로 찾는 detail 항목 (키 이름·모드 값까지 걸리지 않게 글자 항목만)
SEARCH_DETAIL_KEYS = ("reject_reason", "filename", "approver_name")


async def add_log(db: AsyncSession, log: AuditLog) -> None:
    db.add(log)
    await db.flush()


# 같은 버전에 같은 행위가 이미 있는지 (승인 요청 재시도로 같은 응답이 다시 올 때 중복 방지)
async def exists_log(db: AsyncSession, version_id: int, action: AuditAction) -> bool:
    found = await db.scalar(
        select(AuditLog.audit_log_id)
        .where(AuditLog.version_id == version_id, AuditLog.action == action)
        .limit(1)
    )
    return found is not None


# 프로젝트 기록 최신순 조회. before_id 커서로 이어서 읽는다
async def list_logs(
    db: AsyncSession,
    project_id: int,
    *,
    actions: list[AuditAction] | None,
    keyword: str | None,
    before_id: int | None,
    limit: int,
) -> list[AuditLog]:
    query = select(AuditLog).where(AuditLog.project_id == project_id)
    if actions:
        query = query.where(AuditLog.action.in_(actions))
    if keyword:
        pattern = f"%{keyword}%"
        query = query.where(
            or_(
                AuditLog.actor_name.ilike(pattern),
                AuditLog.target_name.ilike(pattern),
                *(
                    AuditLog.detail[key].as_string().ilike(pattern)
                    for key in SEARCH_DETAIL_KEYS
                ),
                *displayed_text_conditions(keyword),
            )
        )
    if before_id is not None:
        query = query.where(AuditLog.audit_log_id < before_id)
    query = query.order_by(AuditLog.audit_log_id.desc()).limit(limit)
    return list(await db.scalars(query))


# 한 문서의 기록 최신순 조회 (문서 이력 패널). before_id 커서로 이어서 읽는다
async def list_document_logs(
    db: AsyncSession,
    document_id: int,
    *,
    actions: list[AuditAction],
    before_id: int | None,
    limit: int,
) -> list[AuditLog]:
    query = select(AuditLog).where(
        AuditLog.document_id == document_id, AuditLog.action.in_(actions)
    )
    if before_id is not None:
        query = query.where(AuditLog.audit_log_id < before_id)
    query = query.order_by(AuditLog.audit_log_id.desc()).limit(limit)
    return list(await db.scalars(query))
