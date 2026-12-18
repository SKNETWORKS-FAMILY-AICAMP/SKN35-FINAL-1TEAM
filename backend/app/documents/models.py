from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.config import EMBEDDING_DIM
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
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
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

    # 승인 요청 당시의 마스킹된 분석 결과.
    analysis_changes: Mapped[list[dict]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=list, server_default="[]"
    )
    change_view: Mapped[dict | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )
    summary: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=list, server_default="[]"
    )
    # 알림용 확정 영향 팀 스냅샷도 보관한다. NULL이면 영속화 도입 전 버전이다.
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
            "approval_mode IN ('NORMAL', 'SELF', 'SKIP', 'MINOR')",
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


class VersionTeamImpact(Base):
    """버전 × 팀 영향 판정. AI 판정(ai_*)과 사람이 확정한 값(final_*)을 한 줄에 남긴다.

    승인 요청 때 제출자의 선택으로 한 줄씩 쓰고, 승인권자가 승인 전에 팀을 바꾸면 바뀐 팀만 새 줄을 쌓는다
    (같은 ai_* 복사, decided_by = 승인권자). 팀의 최신 확정은 impact_id가 가장 큰 줄이다.
    AI 판정이 없으면(판정 실패·경미한 변경·바뀐 내용 없음) 줄을 만들지 않는다 → 비교할 AI 제안이 없다.
    AI와 사람 값이 다른 줄이 '추가/제외' 기록이고, 다음 판정의 과거 기록(past_decisions) 재료가 된다."""

    __tablename__ = "version_team_impact"
    __table_args__ = (
        CheckConstraint(
            "(final_affected IS NULL) = (decided_by IS NULL)"
            " AND (final_affected IS NULL) = (decided_at IS NULL)",
            name="ck_impact_decided",
        ),
        Index("ix_version_team_impact_latest", "version_id", "project_team_id", "ai_judged_at"),
        Index("ix_version_team_impact_team", "project_team_id"),
    )

    impact_id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("document_version.version_id"))
    project_team_id: Mapped[int] = mapped_column(ForeignKey("project_team.project_team_id"))
    ai_affected: Mapped[YN] = mapped_column(Enum(YN, name="yn"))
    ai_confidence: Mapped[str] = mapped_column(Enum("높음", "보통", "낮음", name="impact_confidence"))
    ai_reason: Mapped[str | None] = mapped_column(Text)
    # change_nos, shared_entities, reference_path, change_locations
    ai_evidence: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=dict, server_default="{}"
    )
    ai_source: Mapped[str] = mapped_column(
        Enum("llm", "fallback", "truncated", name="impact_source"), default="llm", server_default="llm"
    )
    ai_model: Mapped[str] = mapped_column(String(100))
    ai_prompt_version: Mapped[str] = mapped_column(String(50))
    ai_prompt_hash: Mapped[str] = mapped_column(String(8))
    ai_judged_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    final_affected: Mapped[YN | None] = mapped_column(Enum(YN, name="yn"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("project_member.project_member_id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exclude_reason: Mapped[str | None] = mapped_column(Text)


class DocumentChunk(Base):
    """문서 청크와 임베딩 벡터를 저장하는 테이블 (문서, 챗봇·MCP 검색용)"""

    __tablename__ = "document_chunk"
    __table_args__ = (
        # 작업이 두 번 돌아도(acks_late) 같은 청크가 중복으로 쌓이지 않게 한다
        UniqueConstraint("version_id", "chunk_idx", name="uq_chunk_version_idx"),
        # 임베딩 재사용 조회: 같은 (모델 리비전, 본문 해시)의 기존 벡터를 찾는다
        Index("ix_chunk_reuse", "model_revision", "text_hash"),
    )

    chunk_id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("document_version.version_id", ondelete="CASCADE"))
    # 버전 안에서의 청크 순번 (0부터)
    chunk_idx: Mapped[int] = mapped_column(Integer)
    # 상위 제목 경로 (예: API 목록 > 로그인)
    heading: Mapped[str | None] = mapped_column(Text)
    # 제목과 본문을 합친 청크 텍스트 (마스킹 후)
    text: Mapped[str] = mapped_column(Text)
    # 챗봇 출처 표시용: 청크를 이룬 문단의 해시·위치·오프셋 목록
    # SQLAlchemy가 metadata라는 속성 이름을 예약해 파이썬 이름만 다르다
    chunk_metadata: Mapped[list[dict]] = mapped_column(
        "metadata", JSON().with_variant(JSONB(), "postgresql"), default=list, server_default="[]"
    )
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))
    # 청크 텍스트의 sha256 (Chunk.hash). 임베딩 재사용 판단의 열쇠
    text_hash: Mapped[str] = mapped_column(String(64))
    # 벡터를 만든 모델의 커밋 해시. 다르면 재사용하지 않고 다시 임베딩한다
    model_revision: Mapped[str] = mapped_column(String(64))
    # 아래 셋 중 하나라도 바뀌면 그 버전을 다시 적재한다: 파싱 코드, 청킹 코드, 마스킹 키(원문 아닌 HMAC)
    parser_hash: Mapped[str] = mapped_column(String(64))
    chunker_hash: Mapped[str] = mapped_column(String(64))
    mask_key_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
