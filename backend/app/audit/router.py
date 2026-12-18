from typing import Annotated

from fastapi import APIRouter, Path, Query

from app.audit import service
from app.audit.schemas import (
    AuditCategory,
    AuditLogItem,
    DocumentAccessAction,
    DocumentAccessItem,
)
from app.auth.dependencies import CurrentUser
from app.core.enums import AuditAction
from app.db.session import SessionDep

router = APIRouter(prefix="/projects", tags=["audit"])
document_router = APIRouter(prefix="/documents", tags=["audit"])


# 프로젝트 감사 로그 최신순 조회 (PM·PL·PMO). 더 보기는 마지막 id를 before_id로 넘긴다
@router.get("/{project_id}/audit-logs", response_model=list[AuditLogItem])
async def list_audit_logs(
    project_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
    category: AuditCategory | None = None,
    action: AuditAction | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    before_id: Annotated[int | None, Query(gt=0)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    return await service.list_audit_logs(
        db,
        current_user,
        project_id,
        category=category,
        action=action,
        keyword=q,
        before_id=before_id,
        limit=limit,
    )


# 문서 이력: 그 문서의 열람·다운로드 기록 최신순 (문서를 볼 수 있는 멤버). 더 보기는 before_id
@document_router.get("/{document_id}/history", response_model=list[DocumentAccessItem])
async def list_document_history(
    document_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
    action: DocumentAccessAction | None = None,
    before_id: Annotated[int | None, Query(gt=0)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    return await service.list_document_access(
        db, current_user, document_id, action=action, before_id=before_id, limit=limit
    )
