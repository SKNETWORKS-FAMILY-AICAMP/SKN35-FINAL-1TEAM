"""Shared atomic analysis updates and downstream task dispatch for workers."""

import json
import logging
import time

from redis import Redis
from redis.exceptions import WatchError

from app.core.document_workflow import (
    DISPATCH_LEASE_SECONDS,
    DISPATCH_RETRY_SECONDS,
    IMPACT_PARTS,
    impact_generation,
    impact_ready,
    ready_flags,
)
from app.core.enums import AnalysisStatus
from app.core.redis_keys import analysis_key
from app.pipeline.diff.diff import diff_documents, to_rows
from app.pipeline.models import ParsedDocument
from app.worker.celery_app import celery_app

logger = logging.getLogger(__name__)

TEAMS_FAILED = "failed"


def update_record(redis: Redis, key: str, change) -> dict | None:
    """기록을 읽어 change(record)로 고쳐 쓴다. 그사이 다른 곳이 고치면 다시 읽는다 (WATCH).
    change가 None을 돌려주면 쓰지 않는다. 남은 만료 시간은 그대로 둔다."""
    with redis.pipeline() as pipe:
        while True:
            try:
                pipe.watch(key)
                raw = pipe.get(key)
                record = json.loads(raw) if raw is not None else None
                updated = change(record) if record is not None else None
                if updated is None:
                    pipe.unwatch()
                    return None
                pipe.multi()
                pipe.set(key, json.dumps(updated, ensure_ascii=False), keepttl=True)
                pipe.execute()
                return updated
            except WatchError:
                continue


def new_document_rows(document: ParsedDocument) -> list[dict]:
    """새 문서(HEAD 없음)의 판정·요약용 변경 행: 빈 문서와 비교해 문서 전체를 '추가'로.

    자르지 않는다. 앞부분만 넘기면 뒤에만 관련된 팀을 '영향 없음'으로 조용히 놓친다. 판정은 상한을 넘으면 나눠서 보고
    (judge/split.py), 요약은 자체로 앞쪽 일부만 쓴다 (summary/llm.py MAX_CHANGES).
    """
    empty = ParsedDocument(blocks=(), source_format=document.source_format)
    return to_rows(diff_documents(empty, document), include_meta=False)


def dispatch_pending_impact(redis: Redis, analysis_id: int) -> None:
    """등록이 끊긴 후속 작업을 재등록한다. 실행 측에서도 세대별 중복을 막는다."""
    key = analysis_key(analysis_id)
    for part, task in IMPACT_PARTS:
        now = time.time()

        def reserve(record, part=part, now=now):
            if (record.get("result", {}).get("status") != AnalysisStatus.COMPLETED
                    or "impact_dispatch" not in record or "approval_request" in record
                    or impact_ready(record, part) or part in record.get("impact_running", {})):
                return None
            generation = impact_generation(record, part)
            dispatch = record["impact_dispatch"].get(part, {})
            if dispatch.get("generation") == generation:
                published_at = dispatch.get("published_at")
                previous = published_at or dispatch.get("reserved_at") or 0
                delay = DISPATCH_RETRY_SECONDS if published_at else DISPATCH_LEASE_SECONDS
                if now - previous < delay:
                    return None
            record["impact_dispatch"][part] = {"generation": generation, "reserved_at": now}
            return record

        record = update_record(redis, key, reserve)
        if record is None:
            continue
        generation = impact_generation(record, part)
        try:
            args = [analysis_id, generation] if generation else [analysis_id]
            celery_app.send_task(task, args=args)
        except Exception:
            logger.exception("작업 등록 실패 (%s): analysis_id=%s", task, analysis_id)
            continue

        def published(current, part=part, generation=generation, now=now):
            dispatch = current.get("impact_dispatch", {}).get(part, {})
            if dispatch.get("generation") != generation or dispatch.get("reserved_at") != now:
                return None
            dispatch["published_at"] = time.time()
            return current

        update_record(redis, key, published)


def _candidates(info: dict) -> list[dict]:
    """판정 대상 팀 (소유 팀 제외). '팀 내부' 문서면 다른 팀에 알리지 않으므로 없다 (IMP-06)."""
    if info.get("document_team_private"):
        return []
    owner = info.get("owner_team_id")
    return [team for team in info.get("teams", []) if team["team_id"] != owner and not team.get("judge_excluded")]


def failed_teams(info: dict) -> list[dict]:
    """판정 실패: 후보 팀을 체크 해제·확신도 없음으로 둔다. 제출자가 이 목록에서 직접 고른다."""
    return [
        {"name": team["name"], "checked": False, "confidence": None, "reason": ""}
        for team in _candidates(info)
    ]


def fill_impact(
    impact: dict, *, summary: list[str] | None = None, teams: list[dict] | None = None,
    teams_error: str | None = None,
) -> dict:
    """impact에 요약이나 판정을 채우고 placeholder를 다시 계산한 새 dict.
    teams_error: 판정을 채울 때 실패 종류 (성공이면 None). 판정을 채우지 않으면 기존 값을 둔다."""
    summary_ready, teams_ready = ready_flags(impact)
    out = {
        "summary": impact.get("summary", []),
        "impactTeams": impact.get("impactTeams", []),
        "teamsError": impact.get("teamsError"),
    }
    if summary is not None:
        out["summary"], summary_ready = summary, True
    if teams is not None:
        out["impactTeams"], out["teamsError"], teams_ready = teams, teams_error, True
    out.update(summaryReady=summary_ready, teamsReady=teams_ready, placeholder=not (summary_ready and teams_ready))
    return out
