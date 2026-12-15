from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, Enum, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import AuditAction, AuditChannel
from app.db.base import Base
from app.projects.models import ProjectMemberRole


class AuditLog(Base):
    """사용자 행위 기록. 추가만 하고 수정·삭제 API는 두지 않는다.

    다른 테이블과 FK를 두지 않는다: 원본(문서·사용자)이 지워져도 기록은 남아야 하고,
    로그가 많이 쌓였을 때 파티션 단위로 정리하기 쉽도록. 화면에 보일 이름은 기록 시점 값을 저장한다.
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        # 목록은 프로젝트별 최신순(ID 역순) 커서 조회
        Index("ix_audit_log_project", "project_id", "audit_log_id"),
        Index("ix_audit_log_document", "document_id"),
    )

    audit_log_id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer(), "sqlite"), primary_key=True
    )
    company_id: Mapped[int] = mapped_column(BigInteger)
    project_id: Mapped[int] = mapped_column(BigInteger)
    actor_user_id: Mapped[int] = mapped_column(BigInteger)
    actor_name: Mapped[str] = mapped_column(String(50))
    actor_role: Mapped[ProjectMemberRole] = mapped_column(
        Enum(ProjectMemberRole, name="project_member_role")
    )
    action: Mapped[AuditAction] = mapped_column(Enum(AuditAction, name="audit_action"))
    channel: Mapped[AuditChannel] = mapped_column(
        Enum(AuditChannel, name="audit_channel"),
        default=AuditChannel.WEB,
        server_default=AuditChannel.WEB.value,
    )
    document_id: Mapped[int | None] = mapped_column(BigInteger)
    version_id: Mapped[int | None] = mapped_column(BigInteger)
    # 기록 시점의 문서명 (버전 번호는 detail에 둔다: 업로드 시점엔 번호가 없음)
    target_name: Mapped[str] = mapped_column(String(255))
    detail: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=dict, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
