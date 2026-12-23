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
    reminded_at: datetime | None = None


class NotificationEvent(BaseModel):
    type: Literal["notification"] = "notification"
    data: NotificationResponse


class NotificationReminderEvent(BaseModel):
    """응답하지 않은 변경 알림이 2일 지나 리마인드됐다는 신호. 워커가 Redis로 보내고 API가 웹소켓으로 전달한다."""

    type: Literal["notification_reminder"] = "notification_reminder"
    count: int = Field(gt=0)


class NotificationUpdateEvent(BaseModel):
    """새 알림은 없지만 목록(읽음·응답 현황)이 바뀌었으니 다시 조회하라는 신호."""

    type: Literal["notification_update"] = "notification_update"


class SentTeamStatus(BaseModel):
    team_id: int
    team_name: str
    recipient_count: int = Field(description="알림을 받은 팀원 수. 0이면 수신자 없음")
    responded_count: int
    need_work_count: int
    responders: list[str] = Field(description="응답한 팀원 이름")


class MyChangeNotification(BaseModel):
    """조회자가 받은 변경 알림. 응답은 POST /notifications/response/{notification_id}."""

    notification_id: int
    response: NotificationResponseValue | None


class SentChangeResponse(BaseModel):
    """제출자가 보낸 변경 1건과 영향 팀별 확인 현황."""

    project_id: int
    approval_id: int
    document_id: int
    version_id: int
    version_number: int | None
    document_name: str
    decided_at: datetime | None
    summary: str
    teams: list[SentTeamStatus]


class ImpactNotificationTargets(BaseModel):
    """LLM 판정 후 제출자가 확정한 대상. 문서 버전에 승인 시점까지 보관한다."""

    project_id: int = Field(gt=0)
    team_ids: list[int] = Field(default_factory=list)
    summary: str
