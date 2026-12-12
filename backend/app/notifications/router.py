from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Path, Query

from app.auth.dependencies import CurrentUser
from app.db.session import SessionDep
from app.notifications import service
from app.notifications.schemas import (
    NotificationResponse,
    NotificationResponseRequest,
    SentChangeResponse,
)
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


@router.get("/sent", response_model=list[SentChangeResponse])
async def list_sent_changes(
    db: SessionDep,
    current_user: CurrentUser,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """내가 제출해 승인된 변경과 영향 팀별 응답(확인) 현황."""
    return await service.list_sent_changes(
        db, current_user, limit=limit, offset=offset
    )


@router.post("/response/{notification_id}", response_model=NotificationResponse)
async def respond_to_notification(
    notification_id: Annotated[int, Path(gt=0)],
    body: NotificationResponseRequest,
    db: SessionDep,
    current_user: CurrentUser,
    background_tasks: BackgroundTasks,
):
    """영향 팀 수신자의 작업 필요/불필요 응답과 읽음 표시를 함께 저장한다."""
    notification = await service.respond_to_notification(
        db, notification_id, body, current_user
    )
    submitter_user_ids = await service.get_submitter_user_ids(
        db, notification.approval_id
    )
    # SessionDep는 응답 전에 commit하므로 백그라운드 작업은 commit 이후에 돈다.
    background_tasks.add_task(service.send_updates, submitter_user_ids)
    return notification


@router.post("/{notification_id}/read", response_model=NotificationResponse)
async def mark_notification_read(
    notification_id: Annotated[int, Path(gt=0)],
    db: SessionDep,
    current_user: CurrentUser,
):
    """승인 결과 알림을 읽음 처리한다. 변경 알림은 /response로만 읽음이 된다."""
    return await service.mark_notification_read(db, notification_id, current_user)


# 알림 생성/전송은 documents의 승인 요청·승인·반려 API가 서버 내부에서 호출한다.
