from typing import Annotated

from fastapi import APIRouter, Path, Query

from app.audit import service
from app.audit.schemas import AuditCategory, AuditLogItem
from app.auth.dependencies import CurrentUser
from app.db.session import SessionDep

router = APIRouter(prefix="/projects", tags=["audit"])


# 프로젝트 감사 로그 최신순 조회 (PM·PL·PMO). 더 보기는 마지막 id를 before_id로 넘긴다
@router.get("/{project_id}/audit-logs", response_model=list[AuditLogItem])
async def list_audit_logs(
    project_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
    category: AuditCategory | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    before_id: Annotated[int | None, Query(gt=0)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    return await service.list_audit_logs(
        db,
        current_user,
        project_id,
        category=category,
        keyword=q,
        before_id=before_id,
        limit=limit,
    )
