"""영향 팀 판정 재료 5: 바뀐 문서에서 팀 문서까지 참조 경로 (CHG-03, pipeline/entities/references.py).

판정 워커가 판정할 때마다 그 자리에서 계산한다. 저장 테이블을 두지 않는 이유:
- 판정 워커는 이미 팀 HEAD 문서를 전부 파싱 캐시에서 읽는다 (impact._load_team_documents). 엔티티 추출은 정규식이라 싸다.
- 테이블은 승인·삭제·팀 변경·파서 수정 때마다 다시 맞춰야 하고, 판정 시점의 HEAD로 계산한다는 시점 규칙과도 어긋나기 쉽다.

문서 키는 이름이 아니라 storage_key다. 운영에서는 이름이 같은 문서가 여러 팀에 있을 수 있어 이름으로 이으면 경로가 섞인다.
판정 입력(TeamSignals.reference_path)에는 마지막에 문서 이름으로 바꿔 넣는다.

바뀐 문서의 엔티티는 제출본과 현재 HEAD를 합친다 (references.py 설명: 새로 생기는 연결 + 끊기는 연결).
실패해도 판정은 그대로 한다 (재료가 하나 없을 뿐이다). 이유는 판정 기록(log["references"])에 남긴다.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.pipeline.entities.extract import extract_entities
from app.pipeline.entities.references import (
    build_reference_graph,
    reference_paths,
    team_followed_documents,
    team_reference_paths,
)
from app.pipeline.models import Entity, ParsedDocument
from app.storage import get_storage
from app.worker.parsed_cache import SourceFile, get_prepared
from app.worker.tasks.documents import get_sync_redis

logger = logging.getLogger(__name__)

CHANGED = "\0changed"   # 바뀐 문서의 키 (storage_key와 겹치지 않는 값)


def reference_signals(
    record: Mapping,
    info: Mapping,
    team_documents: Sequence[tuple[Mapping, ParsedDocument]],
) -> tuple[dict[int, tuple[str, ...]], dict]:
    """팀 ID → 바뀐 문서에서 그 팀 문서까지 가장 짧은 참조 경로(문서 이름)와 판정 기록에 남길 요약.

    team_documents: impact._load_team_documents가 읽은 (impact_input.team_documents 항목, 파싱 결과).
                    바뀐 문서 자신은 백엔드가 이미 뺐다.
    """
    started = time.monotonic()
    try:
        built = _reference_graph(record, info, team_documents)
        by_team = team_reference_paths(
            reference_paths(built.graph, CHANGED, skip=built.private), built.keys_by_team,
        )
    except Exception as exc:
        logger.warning("참조 경로 계산 실패, 참조 경로 없이 판정합니다: %s", type(exc).__name__, exc_info=True)
        return {}, {"error": type(exc).__name__}
    paths = {team_id: tuple(built.names[key] for key in path) for team_id, path in by_team.items()}
    return paths, {
        "changed_entities": built.changed_entities,
        "documents": len(team_documents),
        "teams": len(paths),
        "distances": sorted(len(path) - 1 for path in paths.values()),
        "ms": round((time.monotonic() - started) * 1000),
    }


def followed_signals(
    record: Mapping,
    info: Mapping,
    team_documents: Sequence[tuple[Mapping, ParsedDocument]],
) -> tuple[dict[int, tuple[str, ...]], dict]:
    """팀 ID → 바뀐 문서가 바로 참조하는(따르는) 그 팀 문서 이름들과 판정 기록 요약. 재료 4-7 문서 상하위 관계.

    참조 경로와 같은 그래프를 반대 방향으로 읽는다 (references.team_followed_documents). 실패해도 판정은 그대로 한다.
    """
    try:
        built = _reference_graph(record, info, team_documents)
        by_team = team_followed_documents(built.graph, CHANGED, built.keys_by_team, skip=built.private)
    except Exception as exc:
        logger.warning("문서 상하위 관계 계산 실패, 이 재료 없이 판정합니다: %s", type(exc).__name__, exc_info=True)
        return {}, {"error": type(exc).__name__}
    followed = {team_id: tuple(built.names[key] for key in keys) for team_id, keys in by_team.items()}
    return followed, {"teams": len(followed)}


@dataclass(frozen=True)
class _Graph:
    graph: dict[str, set[str]]           # 문서 키 → 이 문서를 참조하는 문서 키들 (references.build_reference_graph)
    names: dict[str, str]                # 문서 키 → 문서 이름
    keys_by_team: dict[int, list[str]]   # 팀 ID → 그 팀 문서 키들
    private: set[str]                    # '팀 내부' 문서 키
    changed_entities: int                # 바뀐 문서에서 뽑은 엔티티 수 (기록용)


def _reference_graph(
    record: Mapping, info: Mapping, team_documents: Sequence[tuple[Mapping, ParsedDocument]],
) -> _Graph:
    """바뀐 문서(제출본 + HEAD)와 팀 문서들의 엔티티로 참조 그래프를 만든다. 문서 키는 storage_key (위 설명)."""
    changed = changed_entities(record)
    entities: dict[str, tuple[Entity, ...]] = {CHANGED: changed}
    names = {CHANGED: info.get("document_name", "")}
    keys_by_team: dict[int, list[str]] = {}
    private = set()
    for item, document in team_documents:
        key = item["storage_key"]
        entities[key] = tuple(extract_entities(document))
        names[key] = item["name"]
        keys_by_team.setdefault(item["team_id"], []).append(key)
        if item.get("team_private"):
            private.add(key)
    return _Graph(build_reference_graph(entities), names, keys_by_team, private, len(changed))


def changed_entities(record: Mapping) -> tuple[Entity, ...]:
    """바뀐 문서의 엔티티: 제출본 + 현재 HEAD. 둘 다 분석 때 파싱 캐시에 들어가 있어 다시 파싱하지 않는다.

    한쪽을 읽지 못하면 나머지로 계속한다 (HEAD가 없으면 새 문서).
    """
    return tuple(entity for _, document in changed_documents(record) for entity in extract_entities(document))


HEAD_LABEL = "현재 HEAD"   # changed_documents가 기준 버전에 붙이는 표시 이름


def changed_documents(record: Mapping) -> list[tuple[str, ParsedDocument]]:
    """바뀐 문서의 (표시 이름, 파싱 결과): 제출본, 그다음 현재 HEAD(있으면). 읽지 못한 쪽은 빼고 계속한다.

    참조 경로(엔티티)와 5단계 새 재료(4-3 앞뒤 문맥·4-5 담당 팀)가 같이 쓴다.
    """
    storage, redis = get_storage(), get_sync_redis()
    sources = [(SourceFile(record["file_path"], record.get("file_hash")), True, "")]
    if head := record.get("head"):
        sources.append((SourceFile(head["storage_key"], head.get("file_hash")), False, HEAD_LABEL))
    found: list[tuple[str, ParsedDocument]] = []
    for source, submitted, label in sources:
        try:
            prepared = get_prepared(storage, source, submitted=submitted, redis=redis, label=label)
        except Exception:
            logger.warning("참조 경로용 문서를 읽지 못해 뺍니다: %s", source.storage_key, exc_info=True)
            continue
        found.append((label or "제출본", prepared.document))
    return found
