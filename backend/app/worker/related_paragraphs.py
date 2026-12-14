"""영향 팀 판정 재료 6: 바뀐 내용과 비슷한 팀 문서 문단 (pgvector 검색, judge/inputs.RelatedParagraph).

판정 입력은 팀 문서의 목차와 공유 ID만 담는다. ID가 겹치지 않는 변경은 팀 설명만으로 판정하게 되므로,
바뀐 행마다 팀 HEAD 문서의 청크를 검색해 가까운 문단을 팀별로 몇 개씩 붙인다.

- 검색 대상: 프로젝트에서 팀이 소유한 HEAD 버전 (list_team_head_versions, 바뀌는 문서 자신은 뺀다).
  '팀 내부' 문서도 여기서는 찾지만, build_judge_input이 다른 팀 판정에서 문서 이름으로 걸러낸다 (규칙 3).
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
from app.documents import repository as doc_repo
from app.intelligence.embedding.factory import get_embedder, model_revision
from app.intelligence.embedding.search import ChunkHit, search_chunks
from app.intelligence.judge.inputs import ChangeRow, RelatedParagraph, TeamSignals

logger = logging.getLogger(__name__)

MAX_QUERIES = 20  # 검색에 쓰는 바뀐 행 수 (앞에서부터). 행마다 팀 수만큼 검색한다
QUERY_CHARS = 300  # 질문 한 개 길이
PER_QUERY = 3  # 행·팀마다 가져오는 후보 수
PER_TEAM = 3  # 팀마다 판정에 넣는 문단 수
# 이보다 낮으면 관련 없다고 본다. 12/13 측정 (주문결제 인터페이스정의서 대상): 결제 변경 → IF-009 결제 승인 0.43~0.45,
# 무관한 회원가입 변경 → 0.33~0.35. 둘 사이에 둔다. 판정 평가 스크립트로 다시 맞춘다
MIN_SIMILARITY = 0.40
TEXT_CHARS = 400  # 문단 한 개 길이 (판정 입력이 길어지지 않게)

# 판정 워커는 스레드 4개로 돈다. 모델을 동시에 두 번 올리거나 같은 모델로 동시에 인코딩하지 않게 잠근다
_MODEL_LOCK = threading.Lock()


def related_signals(record: Mapping, rows: list[dict]) -> tuple[dict[int, TeamSignals], dict]:
    """팀 ID → TeamSignals(related_paragraphs만 채움)와 판정 기록에 남길 요약. 실패하면 빈 사전과 오류 이름."""
    started = time.monotonic()
    if not record.get("project_id"):
        return {}, {"skipped": "no_project"}
    try:
        queries = _queries(rows)
        if not queries:
            return {}, {"queries": 0}
        with _MODEL_LOCK:
            revision = model_revision()
            embedder = get_embedder(revision)
            vectors = [embedder.embed_query(query) for query in queries]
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


def _queries(rows: Iterable[dict]) -> list[str]:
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
                if version.document_id != changed_document:
                    team_versions.setdefault(version.project_team_id, []).append(version.version_id)
            by_team = {}
            for team_id, version_ids in team_versions.items():
                best: dict[int, ChunkHit] = {}  # 청크 → 가장 비슷했던 행 기준 결과
                for vector in vectors:
                    for hit in await search_chunks(
                        db, vector, project_id=project_id, revision=revision,
                        version_ids=version_ids, limit=PER_QUERY,
                    ):
                        if hit.similarity >= MIN_SIMILARITY and (
                            hit.chunk_id not in best or best[hit.chunk_id].similarity < hit.similarity
                        ):
                            best[hit.chunk_id] = hit
                top = sorted(best.values(), key=lambda hit: hit.similarity, reverse=True)[:PER_TEAM]
                if top:
                    by_team[team_id] = tuple(_paragraph(hit) for hit in top)
            return by_team
    finally:
        await engine.dispose()


def _paragraph(hit: ChunkHit) -> RelatedParagraph:
    # 청크 글 첫 줄은 제목 경로(heading)다. 위치 칸에 따로 주므로 본문에서는 뺀다
    text = hit.text
    if hit.heading and text.startswith(hit.heading + "\n"):
        text = text[len(hit.heading) + 1:]
    if len(text) > TEXT_CHARS:
        text = text[:TEXT_CHARS] + "…"
    return RelatedParagraph(
        document=hit.document_name, location=hit.heading or "", text=text, score=round(hit.similarity, 3),
    )
