from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import YN, NotificationType

NotificationResponseValue = Literal["NEED_WORK", "NOT_NEED"]


class NotificationResponseRequest(BaseModel):
    response: NotificationResponseValue


class NotificationCreate(BaseModel):
    """검증된 승인 요청으로부터 서버 내부에서 생성하는 저장 데이터."""

    approval_id: int = Field(gt=0)
    type: NotificationType
    project_id: int = Field(gt=0)
    to_user_id: int = Field(gt=0, description="수신자의 project_member_id")
    from_user_id: int = Field(gt=0, description="발신자의 project_member_id")
    title: str = Field(min_length=1)
    content: str | None = None


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    notification_id: int
    approval_id: int
    version_id: int
    type: NotificationType
    response: NotificationResponseValue | None
    project_id: int
    to_user_id: int = Field(description="수신자의 project_member_id")
    from_user_id: int = Field(description="발신자의 project_member_id")
    title: str
    content: str | None
    is_read: YN
    created_at: datetime


class NotificationEvent(BaseModel):
    type: Literal["notification"] = "notification"
    data: NotificationResponse


class ImpactNotificationTargets(BaseModel):
    """LLM 판정 후 제출자가 확정한 대상. 문서 버전에 승인 시점까지 보관한다."""

    project_id: int = Field(gt=0)
    team_ids: list[int] = Field(default_factory=list)
    summary: str
