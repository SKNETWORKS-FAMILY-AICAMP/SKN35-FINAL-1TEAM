"""영향 팀 판정 재료 7: 과거 기록 (judge/inputs.PastDecision). 판정팀 합의 12/18.

예전 변경에서 사람이 AI 제안을 고친 기록(추가·제외)을 팀마다 골라 판정에 붙인다.

- 기록: version_team_impact. 승인 요청 때 AI 판정과 제출자 선택이, 승인권자가 고치면 그 결정이 쌓인다.
  같은 프로젝트의 승인된 버전만, 버전·팀마다 최신 줄에서 AI와 사람이 다른 것만 쓴다 (doc_repo.list_past_team_impacts).
- 수정 3(materials.ENABLED.past_outcomes, 26.12.28): AI가 맞힌 것도 쓴다('있음-AI맞음'·'없음-AI맞음', inputs.past_action).
  기록의 ID(ai_evidence.change_ids)로 같은 문서·같은 ID 기록을 먼저 고르고, 나머지는 유사도 문턱(inputs.PAST_MIN_SIMILARITY) 이상만.
- 기록의 변경 문장(ai_evidence.change_text): 근거 변경 행, 근거가 없으면 첫 변경 행 (승인 요청 때 저장, 200자).
  문장이 없는 줄(12/18 전에 저장된 줄)은 뺀다.
- 유사도: 이번 바뀐 행들(관련 문단 검색과 같은 질문·임베딩)과 기록 문장의 코사인 유사도 중 가장 높은 값.
- 고르기: 팀마다 그 팀 기록 안에서 pick_past_decisions (유사도 × 반감기, 상위 k).
- 실패해도 판정은 그대로 한다 (재료가 하나 없을 뿐이다). 이유는 판정 기록(log)에 남긴다.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.enums import YN
from app.documents import repository as doc_repo
from app.documents.models import VersionTeamImpact
from app.intelligence.judge.inputs import (
    PAST_MIN_SIMILARITY,
    PastDecision,
    TeamSignals,
    past_action,
    pick_past_decisions,
)
from app.pipeline.entities.extract import extract_ids
from app.worker.related_paragraphs import EmbeddedChanges, embed_texts

logger = logging.getLogger(__name__)

PER_TEAM_CANDIDATES = 200          # 팀마다 읽는 최근 기록 수 (판정팀 합의: 기간 대신 건수 상한)
EMBED_CACHE_SECONDS = 30 * 24 * 3600  # 기록 문장 임베딩 캐시. 같은 문장을 판정마다 다시 계산하지 않는다


def past_signals(
    record: dict, team_ids: set[int], embedded: EmbeddedChanges | None,
    rows: Iterable[dict] = (), outcomes: bool = False,
) -> tuple[dict[int, TeamSignals], dict]:
    """팀 ID → TeamSignals(past_decisions만 채움)와 판정 기록에 남길 요약. 실패하면 빈 사전과 오류 이름.
    rows: 이번 변경 행 (수정 3에서 같은 ID 기록을 찾는다). outcomes: 수정 3 (확정 결과 전부 + 같은 항목 우선 + 문턱)."""
    started = time.monotonic()
    if not record.get("project_id") or not team_ids:
        return {}, {"skipped": "no_project"}
    if embedded is None or not embedded[1]:
        return {}, {"skipped": "no_embedding"}
    try:
        loaded = asyncio.run(_load(record["project_id"], team_ids, outcomes))
        candidates = to_candidates(loaded, datetime.now(UTC))
        if not candidates:
            return {}, {"candidates": 0}
        texts = list(dict.fromkeys(decision.change for _, decision in candidates))
        vectors = _cached_vectors(texts, embedded[2])
        current = np.asarray(embedded[1], dtype=np.float32)
        by_team: dict[int, list[tuple[PastDecision, float]]] = defaultdict(list)
        for team_id, decision in candidates:
            by_team[team_id].append((decision, best_similarity(current, vectors[decision.change])))
        pick = {}
        if outcomes:
            pick = {
                "min_similarity": PAST_MIN_SIMILARITY,
                "document": str((record.get("impact_input") or {}).get("document_name") or ""),
                "ids": change_ids(rows),
            }
        signals = {
            team_id: TeamSignals(past_decisions=pick_past_decisions(items, **pick))
            for team_id, items in by_team.items()
        }
    except Exception as exc:
        logger.warning("과거 기록을 고르지 못해 과거 기록 없이 판정합니다: %s", type(exc).__name__, exc_info=True)
        return {}, {"error": type(exc).__name__}
    return signals, {
        "candidates": len(candidates),
        "teams": len(signals),
        "picked": sum(len(s.past_decisions) for s in signals.values()),
        "ms": round((time.monotonic() - started) * 1000),
    }


def to_candidates(
    rows: Iterable[tuple[VersionTeamImpact, str, int]], now: datetime,
) -> list[tuple[int, PastDecision]]:
    """DB 줄 → (팀 ID, PastDecision). 변경 문장이 없는 줄은 뺀다."""
    candidates = []
    for impact, document_name, submitter in rows:
        change = str((impact.ai_evidence or {}).get("change_text") or "").strip()
        if not change:
            continue
        decided_at = impact.decided_at if impact.decided_at.tzinfo else impact.decided_at.replace(tzinfo=UTC)
        candidates.append((impact.project_team_id, PastDecision(
            document=document_name,
            change=change,
            action=past_action(impact.ai_affected == YN.Y, impact.final_affected == YN.Y),
            actor="제출자" if impact.decided_by == submitter else "승인권자",
            days_ago=max(0, (now - decided_at).days),
            ids=tuple((impact.ai_evidence or {}).get("change_ids") or ()),
        )))
    return candidates


def change_ids(rows: Iterable[dict]) -> frozenset[str]:
    """변경 행들에 나온 산출물 ID (노이즈 행 제외). 승인 요청 때 기록에 남기는 ID와 같은 규칙."""
    return frozenset().union(*(
        extract_ids(*(str(row.get(key) or "") for key in ("위치", "항목", "이전 값", "이후 값")))
        for row in rows if not row.get("노이즈")
    ))


def best_similarity(current: np.ndarray, vector: list[float]) -> float:
    """이번 바뀐 행들 중 기록 문장과 가장 비슷한 행의 코사인 유사도 (0~1로 자른다)."""
    target = np.asarray(vector, dtype=np.float32)
    norms = np.linalg.norm(current, axis=1) * np.linalg.norm(target)
    scores = (current @ target) / np.where(norms == 0, 1, norms)
    return float(min(1.0, max(0.0, scores.max())))


def _cached_vectors(texts: list[str], revision: str) -> dict[str, list[float]]:
    from app.worker.tasks.documents import (
        get_sync_redis,  # 워커 작업 모듈과 서로 불러오지 않게 늦게 부른다
    )

    redis = get_sync_redis()
    keys = [f"embedding:past:{revision}:{hashlib.sha256(text.encode()).hexdigest()}" for text in texts]
    cached = redis.mget(keys)
    vectors = {text: json.loads(value) for text, value in zip(texts, cached, strict=True) if value}
    missing = [text for text in texts if text not in vectors]
    if missing:
        computed, _ = embed_texts(missing, revision)
        for text, vector in zip(missing, computed, strict=True):
            vectors[text] = vector
            redis.set(keys[texts.index(text)], json.dumps(vector), ex=EMBED_CACHE_SECONDS)
    return vectors


async def _load(project_id: int, team_ids: set[int], outcomes: bool = False) -> list[tuple[VersionTeamImpact, str, int]]:
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            return await doc_repo.list_past_team_impacts(
                db, project_id, team_ids, PER_TEAM_CANDIDATES, all_outcomes=outcomes)
    finally:
        await engine.dispose()
