"""document_chunk 벡터 및 BM25 하이브리드 검색.

질문 벡터는 호출하는 쪽이 만든다 (get_embedder(revision).embed_query). API 프로세스가 모델을 올리지 않게 하려는 것이다.
이 파일은 pipeline/chunking 밖에 둔다. 그 폴더는 청크 해시(chunker_hash)에 들어가서, 고치면 모든 문서가 다시 적재된다.

검색 범위 (scope)
- "head" (기본): 지금 HEAD인 버전의 청크만. 판정과, 버전 언급이 없는 챗봇 질문.
- "approved": 승인된 지난 버전까지. 특정 버전(version_ids)이나 한 문서의 이력(document_ids)을 볼 때 쓴다.
  버전마다 내용이 대부분 같아 그대로 두면 상위 결과가 같은 문단의 v1·v2·v3으로 채워진다
  → 같은 문서의 같은 글(text_hash)은 가장 최근 버전 하나로 묶고, 그 글이 있던 버전 번호를 same_text_versions에 담는다.
  버전끼리 무엇이 바뀌었는지는 벡터 검색이 아니라 저장된 비교 결과(document_version.analysis_changes)로 답한다.

거르는 조건 (문서 목록 list_head_documents와 같은 규칙):
- 삭제되지 않은 문서만.
- 같은 모델 리비전의 벡터만. 리비전이 다르면 벡터 공간이 달라 거리를 비교할 수 없다.
  파서·청킹 해시가 지금과 다른 청크(다시 적재 대기 중)는 그대로 쓴다. 같은 모델이라 비교할 수 있고, 빼면 재적재 동안 검색이 빈다.
- user를 주면: 그 회사·프로젝트의 멤버만, '팀 내부' 문서는 같은 팀만.
  user가 없으면(판정 같은 시스템 호출) 권한 조건을 걸지 않으니 version_ids로 범위를 좁혀 부른다.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Text, exists, func, literal, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import YN, ApprovalStatus, DocumentGrade
from app.documents.models import (
    Document,
    DocumentApproval,
    DocumentChunk,
    DocumentVersion,
)
from app.organizations.models import User
from app.projects.models import Project, ProjectMember

DEFAULT_LIMIT = 10
MAX_LIMIT = 100
# "approved"는 같은 글을 묶고 나서 limit개를 채워야 하므로 후보를 더 가져온다
HISTORY_OVERFETCH = 5
HYBRID_CANDIDATES = 20
RRF_K = 60

Scope = Literal["head", "approved"]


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
    version_number: int | None = None  # 출처 표시용 (문서 이름 + 버전)
    is_head: bool = True
    same_text_versions: tuple[int, ...] = ()  # scope="approved": 같은 글이 있던 버전 번호들 (오름차순)
    hybrid_score: float | None = None


async def search_chunks(
    db: AsyncSession,
    query_vector: Sequence[float],
    *,
    project_id: int,
    revision: str,
    query_text: str = "",
    user: User | None = None,
    version_ids: Collection[int] | None = None,
    document_ids: Collection[int] | None = None,
    scope: Scope = "head",
    limit: int = DEFAULT_LIMIT,
) -> list[ChunkHit]:
    """질문 원문이 있으면 벡터·BM25 순위를 합치고, 비어 있으면 벡터로 검색한다.

    version_ids·document_ids는 범위 안에서 더 좁힌다. scope="head"에 지난 버전 ID를 주면 아무것도 나오지 않는다.
    예) v3만: scope="approved", version_ids=[v3의 version_id] / 한 문서의 이력: scope="approved", document_ids=[문서 ID]
    """
    if not 0 < limit <= MAX_LIMIT:
        raise ValueError(f"limit은 1~{MAX_LIMIT} 사이여야 합니다.")
    if scope not in ("head", "approved"):
        raise ValueError(f"scope는 head 또는 approved입니다: {scope}")
    if (version_ids is not None and not version_ids) or (document_ids is not None and not document_ids):
        return []

    distance = DocumentChunk.embedding.cosine_distance(list(query_vector)).label("distance")
    is_head = (Document.head_version_id == DocumentChunk.version_id).label("is_head")
    query = (
        select(
            DocumentChunk.chunk_id, Document.document_id, DocumentChunk.version_id,
            DocumentVersion.name, DocumentChunk.chunk_idx, DocumentChunk.heading,
            DocumentChunk.text, DocumentChunk.chunk_metadata, DocumentChunk.text_hash,
            DocumentVersion.version_number, is_head, distance,
        )
        .join(DocumentVersion, DocumentVersion.version_id == DocumentChunk.version_id)
        .join(Document, Document.document_id == DocumentVersion.document_id)
        .where(
            Document.project_id == project_id,
            Document.is_deleted == YN.N,
            DocumentChunk.model_revision == revision,
        )
    )
    if scope == "head":
        query = query.where(Document.head_version_id == DocumentChunk.version_id)
    else:
        # 승인된 버전만 (청크는 승인된 버전에만 만들어지지만, 반려·취소가 섞이지 않게 한 번 더 막는다)
        query = query.where(or_(
            Document.head_version_id == DocumentChunk.version_id,
            exists().where(
                DocumentApproval.version_id == DocumentChunk.version_id,
                DocumentApproval.status == ApprovalStatus.APPROVED,
            ),
        ))
    if version_ids is not None:
        query = query.where(DocumentChunk.version_id.in_(list(version_ids)))
    if document_ids is not None:
        query = query.where(Document.document_id.in_(list(document_ids)))
    if user is not None:
        query = query.where(exists(
            select(1).select_from(Project)
            .join(ProjectMember, ProjectMember.project_id == Project.project_id)
            .where(
                Project.project_id == Document.project_id,
                Project.company_id == user.company_id,
                ProjectMember.user_id == user.user_id,
                ProjectMember.is_deleted == YN.N,
                or_(
                    DocumentVersion.document_grade != DocumentGrade.TEAM_PRIVATE,
                    DocumentVersion.project_team_id == ProjectMember.project_team_id,
                ),
            )
        ))

    # HNSW 인덱스는 먼저 가까운 후보(ef_search개)를 고른 뒤 조건으로 거른다. 조건에 맞는 게 적으면 limit보다 적게 나온다.
    # iterative_scan을 켜면 모자랄 때 후보를 더 찾는다 (pgvector 0.8+, 이 트랜잭션에만 적용).
    # relaxed_order는 순서가 살짝 어긋날 수 있어 아래에서 거리로 다시 정렬한다.
    if (await db.connection()).dialect.name == "postgresql":
        await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    query_text = query_text.strip()
    candidates = max(limit, HYBRID_CANDIDATES) if query_text else limit
    fetch = candidates if scope == "head" else candidates * HISTORY_OVERFETCH
    vector_rows = sorted(
        (await db.execute(query.order_by(distance).limit(fetch))).all(),
        key=lambda row: (row.distance, row.chunk_id),
    )
    scores = {}
    if query_text:
        # 같은 필터를 LIMIT 전에 적용한다. ||| 는 사용자 텍스트를 검색 문법으로 파싱하지 않는다.
        keyword_query = query.where(DocumentChunk.text.bool_op("|||")(literal(query_text, Text())))
        keyword_rows = (await db.execute(keyword_query.order_by(
            func.pdb.score(DocumentChunk.chunk_id).desc(), DocumentChunk.chunk_id,
        ).limit(fetch))).all()
        rows, versions, scores = _fuse_rankings(
            vector_rows, keyword_rows, scope=scope, candidates=candidates,
        )
    elif scope == "approved":
        rows, versions = _latest_per_text(vector_rows)
    else:
        rows, versions = vector_rows, {}
    return [
        ChunkHit(
            chunk_id=row.chunk_id, document_id=row.document_id, version_id=row.version_id,
            document_name=row.name, chunk_idx=row.chunk_idx, heading=row.heading, text=row.text,
            metadata=list(row.chunk_metadata or []), similarity=1 - float(row.distance),
            version_number=row.version_number, is_head=bool(row.is_head),
            same_text_versions=versions.get((row.document_id, row.text_hash), ()),
            hybrid_score=scores.get(row.chunk_id),
        )
        for row in rows[:limit]
    ]


def _fuse_rankings(vector_rows, keyword_rows, *, scope: Scope, candidates: int):
    histories = {}
    representatives = {}
    ranks = {}
    for ranking in (vector_rows, keyword_rows):
        if scope == "approved":
            ranking, versions = _latest_per_text(ranking)
            for key, numbers in versions.items():
                histories.setdefault(key, set()).update(numbers)
        for rank, row in enumerate(ranking[:candidates], 1):
            key = (row.document_id, row.text_hash) if scope == "approved" else row.chunk_id
            ranks[key] = ranks.get(key, 0) + 1 / (RRF_K + rank)
            current = representatives.setdefault(key, row)
            if (row.version_number or 0) > (current.version_number or 0):
                representatives[key] = row
    ordered = sorted(ranks, key=lambda key: (-ranks[key], representatives[key].chunk_id))
    return (
        [representatives[key] for key in ordered],
        {key: tuple(sorted(numbers)) for key, numbers in histories.items()},
        {representatives[key].chunk_id: ranks[key] for key in ordered},
    )


def _latest_per_text(rows: Sequence) -> tuple[list, dict[tuple[int, str], tuple[int, ...]]]:
    """같은 문서의 같은 글(text_hash)을 가장 최근 버전 하나로 묶는다. 거리순은 유지한다.

    같은 글이면 벡터도 같아(재사용) 거리가 같다 → 어느 버전을 남겨도 순위는 같고, 최근 버전이 출처로 알맞다.
    후보를 limit × HISTORY_OVERFETCH개만 보므로, 아주 많은 버전에 같은 글이 있으면 그보다 오래된 버전 번호는 빠질 수 있다.
    """
    groups: dict[tuple[int, str], list] = {}
    for row in rows:
        groups.setdefault((row.document_id, row.text_hash), []).append(row)
    latest = {key: max(group, key=lambda r: r.version_number or 0) for key, group in groups.items()}
    versions = {
        key: tuple(sorted({r.version_number for r in group if r.version_number is not None}))
        for key, group in groups.items()
    }
    kept = [row for row in rows if latest[(row.document_id, row.text_hash)] is row]
    return kept, versions
