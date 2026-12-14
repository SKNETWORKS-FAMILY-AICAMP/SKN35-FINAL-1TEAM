"""document_chunk 벡터 검색. 챗봇·영향 팀 판정이 같이 쓴다.

질문 벡터는 호출하는 쪽이 만든다 (get_embedder(revision).embed_query). API 프로세스가 모델을 올리지 않게 하려는 것이다.
이 파일은 pipeline/chunking 밖에 둔다. 그 폴더는 청크 해시(chunker_hash)에 들어가서, 고치면 모든 문서가 다시 적재된다.

거르는 조건 (문서 목록 list_head_documents와 같은 규칙):
- 지금 HEAD인 버전의 청크만. 승인 이력용으로 남은 지난 버전 청크는 뺀다.
- 삭제되지 않은 문서만.
- 같은 모델 리비전의 벡터만. 리비전이 다르면 벡터 공간이 달라 거리를 비교할 수 없다.
  파서·청킹 해시가 지금과 다른 청크(다시 적재 대기 중)는 그대로 쓴다. 같은 모델이라 비교할 수 있고, 빼면 재적재 동안 검색이 빈다.
- user를 주면: 그 회사·프로젝트의 멤버만, '팀 내부' 문서는 같은 팀만.
  user가 없으면(판정 같은 시스템 호출) 권한 조건을 걸지 않으니 version_ids로 범위를 좁혀 부른다.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import YN, DocumentGrade
from app.documents.models import Document, DocumentChunk, DocumentVersion
from app.organizations.models import User
from app.projects.models import Project, ProjectMember

DEFAULT_LIMIT = 10
MAX_LIMIT = 100


@dataclass(frozen=True)
class ChunkHit:
    chunk_id: int
    document_id: int
    version_id: int
    document_name: str
    chunk_idx: int
    heading: str | None
    text: str
    metadata: list[dict]  # 출처 (ChunkSource.to_dict 목록)
    similarity: float  # 코사인 유사도 (1 - 코사인 거리). 벡터가 정규화돼 있어 -1~1


async def search_chunks(
    db: AsyncSession,
    query_vector: Sequence[float],
    *,
    project_id: int,
    revision: str,
    user: User | None = None,
    version_ids: Collection[int] | None = None,
    limit: int = DEFAULT_LIMIT,
) -> list[ChunkHit]:
    """질문 벡터와 가까운 청크를 유사도 높은 순으로 돌려준다."""
    if not 0 < limit <= MAX_LIMIT:
        raise ValueError(f"limit은 1~{MAX_LIMIT} 사이여야 합니다.")
    if version_ids is not None and not version_ids:
        return []

    distance = DocumentChunk.embedding.cosine_distance(list(query_vector)).label("distance")
    query = (
        select(
            DocumentChunk.chunk_id, Document.document_id, DocumentChunk.version_id,
            DocumentVersion.name, DocumentChunk.chunk_idx, DocumentChunk.heading,
            DocumentChunk.text, DocumentChunk.chunk_metadata, distance,
        )
        .join(DocumentVersion, DocumentVersion.version_id == DocumentChunk.version_id)
        .join(Document, Document.head_version_id == DocumentChunk.version_id)
        .where(
            Document.project_id == project_id,
            Document.is_deleted == YN.N,
            DocumentChunk.model_revision == revision,
        )
    )
    if version_ids is not None:
        query = query.where(DocumentChunk.version_id.in_(list(version_ids)))
    if user is not None:
        query = (
            query.join(Project, Project.project_id == Document.project_id)
            .join(ProjectMember, ProjectMember.project_id == Project.project_id)
            .where(
                Project.company_id == user.company_id,
                ProjectMember.user_id == user.user_id,
                ProjectMember.is_deleted == YN.N,
                or_(
                    DocumentVersion.document_grade != DocumentGrade.TEAM_PRIVATE,
                    DocumentVersion.project_team_id == ProjectMember.project_team_id,
                ),
            )
        )

    # HNSW 인덱스는 먼저 가까운 후보(ef_search개)를 고른 뒤 조건으로 거른다. 조건에 맞는 게 적으면 limit보다 적게 나온다.
    # iterative_scan을 켜면 모자랄 때 후보를 더 찾는다 (pgvector 0.8+, 이 트랜잭션에만 적용).
    # relaxed_order는 순서가 살짝 어긋날 수 있어 아래에서 거리로 다시 정렬한다.
    if (await db.connection()).dialect.name == "postgresql":
        await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    rows = (await db.execute(query.order_by(distance).limit(limit))).all()
    return [
        ChunkHit(
            chunk_id=row.chunk_id, document_id=row.document_id, version_id=row.version_id,
            document_name=row.name, chunk_idx=row.chunk_idx, heading=row.heading, text=row.text,
            metadata=list(row.chunk_metadata or []), similarity=1 - float(row.distance),
        )
        for row in sorted(rows, key=lambda row: row.distance)
    ]
