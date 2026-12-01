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
    return await service.mark_as_read(db, notification_id, current_user)
