from typing import Annotated

from fastapi import APIRouter, Path, Query

from app.auth.dependencies import CurrentUser
from app.db.session import SessionDep
from app.notifications import service
from app.notifications.schemas import NotificationResponse, NotificationResponseRequest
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


@router.post("/response/{notification_id}", response_model=NotificationResponse)
async def respond_to_notification(
    notification_id: Annotated[int, Path(gt=0)],
    body: NotificationResponseRequest,
    db: SessionDep,
    current_user: CurrentUser,
):
    """영향 팀 수신자의 작업 필요/불필요 응답과 읽음 표시를 함께 저장한다."""
    return await service.respond_to_notification(
        db, notification_id, body, current_user
    )


# 알림 생성/전송은 documents의 승인 요청·승인·반려 API가 서버 내부에서 호출한다.
