from typing import Annotated

from fastapi import APIRouter, Path, Query

from app.auth.dependencies import CurrentUser
from app.db.session import SessionDep
from app.notifications import service
from app.notifications.schemas import NotificationResponse
from app.notifications.websocket import router as websocket_router

router = APIRouter(prefix="/notifications", tags=["notifications"])
router.include_router(websocket_router)


@router.get("", response_model=list[NotificationResponse])
async def list_notifications(
    db: SessionDep,
    current_user: CurrentUser,
    unread_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    return await service.list_notifications(
        db, current_user, unread_only=unread_only, limit=limit, offset=offset
    )


@router.patch("/{notification_id}/read", response_model=NotificationResponse)
async def mark_as_read(
    notification_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
):
    """열람 표시. 영향 팀의 업무 확인 응답과는 별개다."""
    return await service.mark_as_read(db, notification_id, current_user)


# 알림 생성/전송은 documents의 승인 요청·승인·반려 API가 서버 내부에서 호출한다.
# TODO: 팀원 응답 POST /{notification_id}/response 및 승인자용 확인 비율 GET 추가.
