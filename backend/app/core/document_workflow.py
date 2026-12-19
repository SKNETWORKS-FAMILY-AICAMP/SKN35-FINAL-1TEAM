"""공통 분석 상태와 후속 작업 계약 (API와 Celery 워커에서 사용)."""

from datetime import UTC, datetime

# Diff 및 경미 판정 결과를 승인에 재사용할 수 있는 정책 버전.
MINOR_POLICY_VERSION = 3
SUMMARY_TASK = "impact.summarize"
IMPACT_TASK = "impact.judge"
IMPACT_PARTS = (("summary", SUMMARY_TASK), ("judge", IMPACT_TASK))
QUEUE_WAIT_SECONDS = 60 * 60
IMPACT_RUN_SECONDS = 30 * 60
DISPATCH_RETRY_SECONDS = 15 * 60
DISPATCH_LEASE_SECONDS = 60


def ready_flags(impact: dict) -> tuple[bool, bool]:
    """요약과 판정의 완료 여부. 예전 레코드의 placeholder도 지원한다."""
    done = impact.get("placeholder") is False
    return impact.get("summaryReady", done) is True, impact.get("teamsReady", done) is True


def impact_generation(record: dict, part: str) -> int:
    return int(record.get("impact_retries") or 0) if part == "judge" else 0


def impact_ready(record: dict, part: str) -> bool:
    return ready_flags(record.get("impact") or {})[part == "judge"]


def is_minor(record: dict) -> bool:
    has_base = record.get("base_version_id") is not None if "base_version_id" in record else bool(record.get("head"))
    return has_base and (record.get("result", {}).get("minor") or {}).get("is_minor") is True


def stored_change_rows(record: dict) -> list[dict] | None:
    """기존 문서 diff 또는 새 문서의 미리 계산한 행. 구버전의 미계산 행은 None."""
    rows = record.get("result", {}).get("changes") or []
    if rows or record.get("head"):
        return list(rows)
    stored = record.get("new_document_rows")
    return list(stored) if stored is not None else None


def format_change_text(location: str, item: str, before: str, after: str) -> str:
    label = " ".join(part for part in (location, item) if part).strip()
    body = after or before
    return f"{label}: {body}" if label and body else label or body


def with_embedding_status(metadata: dict | None, status: str, error: str | None = None) -> dict:
    # 구버전의 명시적인 빈 분석 스냅샷도 임베딩 상태를 추가한 뒤 조회 가능해야 한다.
    snapshot = {"parser": None} if metadata == {} else (metadata or {})
    return {
        **snapshot,
        "embedding": {"status": status, "error": error, "updated_at": datetime.now(UTC).isoformat()},
    }
