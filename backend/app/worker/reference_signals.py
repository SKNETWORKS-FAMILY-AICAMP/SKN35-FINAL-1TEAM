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

from app.pipeline.entities.extract import extract_entities
from app.pipeline.entities.references import (
    build_reference_graph,
    reference_paths,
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
        graph = build_reference_graph(entities)
        by_team = team_reference_paths(reference_paths(graph, CHANGED, skip=private), keys_by_team)
    except Exception as exc:
        logger.warning("참조 경로 계산 실패, 참조 경로 없이 판정합니다: %s", type(exc).__name__, exc_info=True)
        return {}, {"error": type(exc).__name__}
    paths = {team_id: tuple(names[key] for key in path) for team_id, path in by_team.items()}
    return paths, {
        "changed_entities": len(changed),
        "documents": len(team_documents),
        "teams": len(paths),
        "distances": sorted(len(path) - 1 for path in paths.values()),
        "ms": round((time.monotonic() - started) * 1000),
    }


def changed_entities(record: Mapping) -> tuple[Entity, ...]:
    """바뀐 문서의 엔티티: 제출본 + 현재 HEAD. 둘 다 분석 때 파싱 캐시에 들어가 있어 다시 파싱하지 않는다.

    한쪽을 읽지 못하면 나머지로 계속한다 (HEAD가 없으면 새 문서).
    """
    storage, redis = get_storage(), get_sync_redis()
    sources = [(SourceFile(record["file_path"], record.get("file_hash")), True, "")]
    if head := record.get("head"):
        sources.append((SourceFile(head["storage_key"], head.get("file_hash")), False, "현재 HEAD"))
    found: list[Entity] = []
    for source, submitted, label in sources:
        try:
            prepared = get_prepared(storage, source, submitted=submitted, redis=redis, label=label)
        except Exception:
            logger.warning("참조 경로용 문서를 읽지 못해 뺍니다: %s", source.storage_key, exc_info=True)
            continue
        found.extend(extract_entities(prepared.document))
    return tuple(found)
