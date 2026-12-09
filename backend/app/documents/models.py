from datetime import datetime
from pgvector.sqlalchemy import Vector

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
    Index,
    Integer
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


class DocumentChunk(Base):
    """문서 청크와 임베딩 벡터를 저장하는 테이블 (문서, 챗봇·MCP 검색용)"""

    __tablename__ = "document_chunk"
    __table_args__ = (
        # 작업이 두 번 돌아도(acks_late) 같은 청크가 중복으로 쌓이지 않게 한다
        UniqueConstraint("version_id", "chunk_idx", "model", name="uq_chunk_version_idx_model"),
        # 임베딩 재사용 조회: 같은 (모델, 설정, 입력 해시)의 기존 벡터를 찾는다
        Index("ix_chunk_reuse", "model", "configuration", "input_hash"),
    )

    chunk_id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("document_version.version_id", ondelete="CASCADE"))
    # 버전 안에서의 청크 순번 (0부터)
    chunk_idx: Mapped[int] = mapped_column(Integer)
    # 제목과 본문을 합친 청크 텍스트 (마스킹 후)
    text: Mapped[str] = mapped_column(Text)
    # 청크 텍스트의 sha256 (Chunk.hash)
    text_hash: Mapped[str] = mapped_column(String(64))
    # 챗봇 출처 표시용: 청크를 이룬 문단의 해시·위치·오프셋 목록
    sources: Mapped[list[dict]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=list, server_default="[]"
    )
    # 이 벡터를 만든 모델 이름 (예: bge-m3)
    model: Mapped[str] = mapped_column(String(50))
    # 벡터가 달라지는 조건 (모델 리비전·차원·정규화). 하나라도 다르면 재사용하지 않는다
    configuration: Mapped[str] = mapped_column(String(200))
    # 모델에 넣은 최종 입력 문자열의 sha256. 재사용 판단의 열쇠 (text_hash와 다를 수 있다: 모델별 접두어)
    input_hash: Mapped[str] = mapped_column(String(64))
    # 차원을 고정하지 않는다: 모델마다 길이가 다르다 (bge-m3 1024, embeddinggemma 768, OpenAI 1536).
    # 검색은 model 조건과 함께, 해당 모델 차원으로 캐스팅해서 한다 (tools/add_document_chunk.sql의 모델별 인덱스 참고)
    embedding: Mapped[list[float]] = mapped_column(Vector())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocumentEmbedding(Base):
    """Completion of one model snapshot, including versions with zero chunks."""

    __tablename__ = "document_embedding"

    version_id: Mapped[int] = mapped_column(
        ForeignKey("document_version.version_id", ondelete="CASCADE"), primary_key=True
    )
    model: Mapped[str] = mapped_column(String(50), primary_key=True)
    configuration: Mapped[str] = mapped_column(String(200))
    pipeline_signature: Mapped[str] = mapped_column(String(64))
    chunk_count: Mapped[int] = mapped_column(Integer)
