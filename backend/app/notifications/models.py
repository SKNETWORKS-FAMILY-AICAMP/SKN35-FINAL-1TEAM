from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    String,
    Text,
    func,
    select,
)
from sqlalchemy.orm import Mapped, column_property, mapped_column

from app.core.enums import YN, NotificationType
from app.db.base import Base
from app.documents.models import DocumentApproval


class Notification(Base):
    __tablename__ = "notification"
    __table_args__ = (
        CheckConstraint(
            "response IN ('NEED_WORK', 'NOT_NEED')",
            name="ck_notification_response",
        ),
    )

    notification_id: Mapped[int] = mapped_column(primary_key=True)
    approval_id: Mapped[int] = mapped_column(
        ForeignKey("document_approval.approval_id")
    )
    # 승인에 연결된 버전 ID를 함께 조회해 중복 저장과 비동기 lazy load를 피한다.
    version_id: Mapped[int] = column_property(
        select(DocumentApproval.version_id)
        .where(DocumentApproval.approval_id == approval_id)
        .correlate_except(DocumentApproval)
        .scalar_subquery()
    )
    project_id: Mapped[int] = mapped_column(ForeignKey("project.project_id"))

    # 두 컬럼은 user.user_id가 아닌 project_member.project_member_id를 참조한다.
    to_user_id: Mapped[int] = mapped_column(
        ForeignKey("project_member.project_member_id")
    )
    from_user_id: Mapped[int] = mapped_column(
        ForeignKey("project_member.project_member_id")
    )
    title: Mapped[str] = mapped_column(Text)
    content: Mapped[str | None] = mapped_column(Text)
    type: Mapped[NotificationType] = mapped_column(
        Enum(NotificationType, name="notification_type"), nullable=False
    )
    response: Mapped[str | None] = mapped_column(String(9))
    is_read: Mapped[YN] = mapped_column(
        Enum(YN, name="yn"), default=YN.N, server_default=YN.N.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # 변경 알림에 응답이 없을 때 리마인드를 보낸 시각. 한 알림에 리마인드는 한 번만 보낸다.
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
