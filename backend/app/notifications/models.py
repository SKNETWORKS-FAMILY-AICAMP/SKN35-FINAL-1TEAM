from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import YN
from app.db.base import Base


class Notification(Base):
    __tablename__ = "notification"

    notification_id: Mapped[int] = mapped_column(primary_key=True)
    approval_id: Mapped[int] = mapped_column(
        ForeignKey("document_approval.approval_id")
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
    is_read: Mapped[YN] = mapped_column(
        Enum(YN, name="yn"), default=YN.N, server_default=YN.N.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
