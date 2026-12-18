"""영향 팀 판정 재료 6: 바뀐 내용과 비슷한 팀 문서 문단 (pgvector 검색, judge/inputs.RelatedParagraph).

판정 입력은 팀 문서의 목차와 공유 ID만 담는다. ID가 겹치지 않는 변경은 팀 설명만으로 판정하게 되므로,
바뀐 행마다 팀 HEAD 문서의 청크를 검색해 가까운 문단을 팀별로 몇 개씩 붙인다.

- 검색 대상: 프로젝트에서 팀이 소유한 HEAD 버전 (list_team_head_versions, 바뀌는 문서 자신은 뺀다).
  '팀 내부' 문서는 검색에서부터 뺀다. build_judge_input도 거르지만(규칙 3), 검색 뒤에 거르면
  팀당 PER_TEAM개 자리를 팀 내부 문서가 차지했다가 빠져 그 팀의 문단이 줄거나 0개가 된다.
- 위치(location)는 바뀐 행의 위치(diff.location_label)와 같은 모양: 쪽·슬라이드 > 제목 경로. 제목이 없으면 행·문단 번호.
- 실패해도 판정은 그대로 한다 (재료가 하나 없을 뿐이다). 이유는 판정 기록(log)에 남긴다.
- 청크가 아직 없는 문서(임베딩 대기)는 검색되지 않는다. 그 팀은 지금처럼 목차·ID로만 판정된다.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Iterable, Mapping

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.enums import DocumentGrade
from app.documents import repository as doc_repo
from app.intelligence.embedding.factory import get_embedder, model_revision
from app.intelligence.judge.inputs import ChangeRow, RelatedParagraph, TeamSignals
from app.intelligence.retrieval.hybrid_search import ChunkHit, search_chunks

logger = logging.getLogger(__name__)

MAX_QUERIES = 20  # 검색에 쓰는 바뀐 행 수 (앞에서부터). 행마다 팀 수만큼 검색한다
QUERY_CHARS = 300  # 질문 한 개 길이
PER_QUERY = 3  # 행·팀마다 가져오는 후보 수
PER_TEAM = 3  # 팀마다 판정에 넣는 문단 수
# 이보다 낮으면 관련 없다고 본다. 12/13 측정 (주문결제 인터페이스정의서 대상): 결제 변경 → IF-009 결제 승인 0.43~0.45,
# 무관한 회원가입 변경 → 0.33~0.35. 둘 사이에 둔다. 판정 평가 스크립트로 다시 맞춘다
# 실험에서는 이 파일을 고치지 않고 eval_judge.py --min-similarity로 바꿔 본다. 최종값은 LLM 판정 결과(G2)로 A·B에서 정해 여기에 확정한다
MIN_SIMILARITY = 0.40
TEXT_CHARS = 400  # 문단 한 개 길이 (판정 입력이 길어지지 않게)

# 판정 워커는 스레드 4개로 돈다. 모델을 동시에 두 번 올리거나 같은 모델로 동시에 인코딩하지 않게 잠근다
_MODEL_LOCK = threading.Lock()


# 바뀐 행 임베딩: (검색 질문들, 벡터들, 모델 리비전). 과거 기록 유사도(worker/past_decisions.py)도 같은 벡터를 쓴다
EmbeddedChanges = tuple[list[str], list[list[float]], str]


def embed_texts(texts: list[str], revision: str | None = None) -> tuple[list[list[float]], str]:
    """글 → 임베딩 벡터 (검색 질문과 같은 embed_query). 모델은 한 번에 하나만 쓴다."""
    with _MODEL_LOCK:
        revision = revision or model_revision()
        embedder = get_embedder(revision)
        return [embedder.embed_query(text) for text in texts], revision


def embed_changes(rows: list[dict]) -> EmbeddedChanges:
    queries = change_queries(rows)
    if not queries:
        return [], [], ""
    vectors, revision = embed_texts(queries)
    return queries, vectors, revision


def related_signals(
    record: Mapping, rows: list[dict], embedded: EmbeddedChanges | None = None,
) -> tuple[dict[int, TeamSignals], dict]:
    """팀 ID → TeamSignals(related_paragraphs만 채움)와 판정 기록에 남길 요약. 실패하면 빈 사전과 오류 이름.
    embedded: 이미 만든 바뀐 행 임베딩 (없으면 여기서 만든다)."""
    started = time.monotonic()
    if not record.get("project_id"):
        return {}, {"skipped": "no_project"}
    try:
        queries, vectors, revision = embedded if embedded is not None else embed_changes(rows)
        if not queries:
            return {}, {"queries": 0}
        by_team = asyncio.run(_search(record, vectors, revision))
    except Exception as exc:
        logger.warning("관련 문단 검색 실패, 관련 문단 없이 판정합니다: %s", type(exc).__name__, exc_info=True)
        return {}, {"error": type(exc).__name__}
    signals = {team_id: TeamSignals(related_paragraphs=paragraphs) for team_id, paragraphs in by_team.items()}
    return signals, {
        "queries": len(queries),
        "teams": len(signals),
        "paragraphs": sum(len(s.related_paragraphs) for s in signals.values()),
        "ms": round((time.monotonic() - started) * 1000),
    }


def change_queries(rows: Iterable[dict]) -> list[str]:
    """바뀐 행 → 검색 질문 ("위치 항목: 바뀐 뒤 글"). 삭제는 바뀌기 전 글로 찾는다. 노이즈 행은 뺀다."""
    queries = []
    for row in rows:
        if row.get("노이즈"):
            continue
        change = ChangeRow.from_row(row)
        body = change.after or change.before
        label = " ".join(part for part in (change.location, change.item) if part)
        query = f"{label}: {body}" if label and body else (label or body)
        if query.strip():
            queries.append(query[:QUERY_CHARS])
        if len(queries) >= MAX_QUERIES:
            break
    return queries


async def _search(record: Mapping, vectors: list[list[float]], revision: str) -> dict[int, tuple[RelatedParagraph, ...]]:
    project_id = record["project_id"]
    changed_document = record.get("document_id")
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            versions = await doc_repo.list_team_head_versions(db, project_id)
            team_versions: dict[int, list[int]] = {}
            for version in versions:
                if version.document_id != changed_document and version.document_grade != DocumentGrade.TEAM_PRIVATE:
                    team_versions.setdefault(version.project_team_id, []).append(version.version_id)
            by_team = {}
            for team_id, version_ids in team_versions.items():
                hits = [
                    hit
                    for vector in vectors
                    for hit in await search_chunks(
                        db, vector, project_id=project_id, revision=revision,
                        version_ids=version_ids, limit=PER_QUERY,
                    )
                ]
                if paragraphs := top_paragraphs(hits):
                    by_team[team_id] = paragraphs
            return by_team
    finally:
        await engine.dispose()


def top_paragraphs(
    hits: Iterable[ChunkHit], min_similarity: float = MIN_SIMILARITY,
) -> tuple[RelatedParagraph, ...]:
    """한 팀의 검색 결과(바뀐 행마다 PER_QUERY개씩) → 판정에 넣을 문단 PER_TEAM개.

    실험(tools/judge_signals.py)도 이 함수를 쓴다. 고르는 규칙이 같아야 실험이 운영과 같은 재료를 잰다.
    1. min_similarity 미만은 버린다. 운영은 기본값(MIN_SIMILARITY), 실험은 문턱 후보를 넘겨 비교한다.
    2. 같은 청크가 여러 행에서 걸리면 가장 비슷했던 한 번만 남긴다.
    3. 유사도 높은 순으로 PER_TEAM개.
    """
    best: dict[int, ChunkHit] = {}
    for hit in hits:
        if hit.similarity >= min_similarity and (
            hit.chunk_id not in best or best[hit.chunk_id].similarity < hit.similarity
        ):
            best[hit.chunk_id] = hit
    top = sorted(best.values(), key=lambda hit: hit.similarity, reverse=True)[:PER_TEAM]
    return tuple(_paragraph(hit) for hit in top)


def _paragraph(hit: ChunkHit) -> RelatedParagraph:
    # 청크 글 첫 줄은 제목 경로(heading)다. 위치 칸에 따로 주므로 본문에서는 뺀다
    text = hit.text
    if hit.heading and text.startswith(hit.heading + "\n"):
        text = text[len(hit.heading) + 1:]
    if len(text) > TEXT_CHARS:
        text = text[:TEXT_CHARS] + "…"
    return RelatedParagraph(
        document=hit.document_name, location=chunk_location(hit.heading, hit.metadata), text=text,
        score=round(hit.similarity, 3),
    )


def chunk_location(heading: str | None, sources: Iterable[Mapping]) -> str:
    """청크 위치 → 바뀐 행의 위치(diff.location_label)와 같은 모양 "3쪽 > 2. 기능 요구사항".

    출처(document_chunk.metadata)의 첫 조각을 쓴다. 출처에는 시트 이름이 없고(번호만) 행·문단 번호는
    바뀐 행 위치와 맞지 않으므로, 제목 경로가 있으면 쪽·슬라이드만 앞에 붙이고 번호는 제목이 없을 때만 쓴다.
    """
    location = next((source.get("location") or {} for source in sources), {})
    parts = []
    if location.get("page") is not None:
        parts.append(f"{location['page']}쪽")
    if location.get("slide") is not None:
        parts.append(f"슬라이드 {location['slide']}")
    if heading:
        parts.append(heading)
    elif location.get("row") is not None:
        parts.append(f"{location['row']}행")
    elif location.get("index") is not None:
        parts.append(f"문단 {location['index'] + 1}")
    return " > ".join(parts)
