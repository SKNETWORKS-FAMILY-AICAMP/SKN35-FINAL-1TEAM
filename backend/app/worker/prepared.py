"""업로드 직후 미리 파싱한 결과를 Redis에 두는 형식. 워커(쓰기)와 FastAPI(읽기)가 함께 쓴다.

키: documents:prepared:{저장소 키}:{cache_signature}
    cache_signature에 파서 버전·pipeline 코드 해시·마스킹 키 식별자가 들어 있어서,
    코드나 키가 바뀌면 키가 달라져 예전 결과를 잘못 쓰지 않는다.
값(JSON):
    {"status": "RUNNING"}
    {"status": "COMPLETED", "content_hash": "...", "paragraph_count": 12, "prepared": "<PreparedDocument.dumps()>"}
    {"status": "FAILED", "error": "사용자에게 보여 줄 문구"}

FastAPI 쪽 사용 예 (분석 시작 때):
    record = parse_record(await redis_client.get(prepared_key(storage_key, signature)))
    if record and record["status"] == "COMPLETED":
        prepared = PreparedDocument.loads(record["prepared"])   # analyze(prepared=prepared, ...) → 다시 파싱하지 않음
"""

import json
from typing import Any

PREPARED_PREFIX = "documents:prepared"
# 업로드 정보(documents:upload:*, 24시간)와 같은 수명
PREPARED_TTL = 24 * 60 * 60
# 작업이 도중에 죽어도 "분석 중"이 영원히 남지 않게 짧게 둔다 (celery_app.TASK_TIME_LIMIT보다 길게)
RUNNING_TTL = 15 * 60

RUNNING = "RUNNING"
COMPLETED = "COMPLETED"
FAILED = "FAILED"


def prepared_key(storage_key: str, signature: str) -> str:
    return f"{PREPARED_PREFIX}:{storage_key}:{signature}"


def running_record() -> str:
    return json.dumps({"status": RUNNING})


def completed_record(prepared_json: str, content_hash: str, paragraph_count: int) -> str:
    return json.dumps(
        {
            "status": COMPLETED,
            "content_hash": content_hash,
            "paragraph_count": paragraph_count,
            "prepared": prepared_json,
        },
        ensure_ascii=False,
    )


def failed_record(error: str) -> str:
    return json.dumps({"status": FAILED, "error": error}, ensure_ascii=False)


def parse_record(raw: str | bytes | None) -> dict[str, Any] | None:
    """Redis 값 → dict. 없거나 형식이 틀리면 None (호출하는 쪽은 다시 파싱하면 된다)."""
    if raw is None:
        return None
    try:
        record = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("status") not in {RUNNING, COMPLETED, FAILED}:
        return None
    return record
