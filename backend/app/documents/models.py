from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import YN, ApprovalMode, ApprovalStatus, DocumentGrade
from app.db.base import Base


class Document(Base):
    __tablename__ = "document"

    document_id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey('project.project_id'))
    need_approval: Mapped[YN] = mapped_column(
        Enum(YN, name="yn"),
        default=YN.Y,
        server_default=YN.Y.value,
    )
    head_version_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            'document_version.version_id',
            name='fk_document_head_version',
            use_alter=True,
        ),
        unique=True,
    )
    is_deleted: Mapped[YN] = mapped_column(
        Enum(YN, name="yn"),
        default=YN.N,
        server_default=YN.N.value
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocumentVersion(Base):
    __tablename__ = "document_version"
    __table_args__ = (
        UniqueConstraint('document_id', 'version_number', name='uq_document_version_number'),
    )

    version_id: Mapped[int] = mapped_column(primary_key=True)

    # 파일을 HEAD로 이동한 뒤 Redis 응답 저장이 실패해도 같은 제출을 찾는다.
    analysis_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    document_id: Mapped[int] = mapped_column(ForeignKey('document.document_id'))

    # NULL은 팀에 귀속되지 않은 PM 문서. 기존 팀 문서의 새 버전은 팀을 유지한다.
    project_team_id: Mapped[int | None] = mapped_column(ForeignKey('project_team.project_team_id'))
    name: Mapped[str] = mapped_column(String(255))
    upload_user: Mapped[int] = mapped_column(ForeignKey('project_member.project_member_id'))
    version_number: Mapped[int | None] = mapped_column()
    base_version_id: Mapped[int | None] = mapped_column(ForeignKey('document_version.version_id'))
    s3_path: Mapped[str | None] = mapped_column(String(500))
    file_hash: Mapped[str | None] = mapped_column(String(64))

    # 승인 요청 당시의 마스킹된 분석 결과. 영향 팀/제외 사유는 저장하지 않는다.
    analysis_changes: Mapped[list[dict]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=list, server_default="[]"
    )
    change_view: Mapped[dict | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )
    summary: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=list, server_default="[]"
    )
    # NULL이면 이번 영속화 도입 전에 생성된 버전이다.
    analysis_metadata: Mapped[dict | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )
    document_grade: Mapped[DocumentGrade] = mapped_column(
        Enum(DocumentGrade, name="document_grade"),
        default=DocumentGrade.PROJECT_PRIVATE,
        server_default=DocumentGrade.PROJECT_PRIVATE.value
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocumentApproval(Base):
    __tablename__ = "document_approval"
    __table_args__ = (
        CheckConstraint(
            "(is_self_approval = 'Y') = (to_user_id = from_user_id)",
            name='ck_approval_self_flag',
        ),
        CheckConstraint(
            "approval_mode IN ('NORMAL', 'SELF', 'SKIP')",
            name='ck_approval_mode',
        ),
        CheckConstraint(
            "status <> 'REJECTED' OR reject_reason IS NOT NULL",
            name='ck_approval_reject_reason',
        ),
        CheckConstraint(
            "status = 'PENDING' OR decided_at IS NOT NULL",
            name='ck_approval_decided_at',
        ),
    )

    approval_id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey('document_version.version_id'), unique=True)
    to_user_id: Mapped[int] = mapped_column(ForeignKey('project_member.project_member_id'))
    from_user_id: Mapped[int] = mapped_column(ForeignKey('project_member.project_member_id'))
    is_self_approval: Mapped[YN] = mapped_column(
        Enum(YN, name="yn"), default=YN.N, server_default=YN.N.value
    )
    approval_mode: Mapped[ApprovalMode] = mapped_column(
        Enum(ApprovalMode, name="approval_mode"),
        default=ApprovalMode.NORMAL,
        server_default=ApprovalMode.NORMAL.value,
    )
    status: Mapped[ApprovalStatus] = mapped_column(
        Enum(ApprovalStatus, name="approval_status"),
        default=ApprovalStatus.PENDING,
        server_default=ApprovalStatus.PENDING.value,
    )
    reject_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
