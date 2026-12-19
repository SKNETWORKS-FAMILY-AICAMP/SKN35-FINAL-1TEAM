"""문서 작업. analyze·parse 큐를 같은 워커가 처리하며 사용자가 기다리는 분석을 우선한다.

prepare_upload(storage_key, file_hash=None)
    업로드 직후. 새 파일을 파싱 → 마스킹 → 인젝션 검사해 파싱 캐시(app/worker/parsed_cache.py)에 저장한다.
    사용자가 문서·승인자를 고르는 동안 미리 끝내 두는 최적화라, 실패해도 분석 때 다시 하면 된다.

analyze_version(analysis_id)
    "분석 시작" 뒤. 백엔드가 만든 Redis 분석 기록(documents:analysis:{id})을 읽고
    새 파일·HEAD·기준 버전을 캐시에서 꺼내(없으면 파싱해 저장) 비교한 뒤, 같은 기록의 result만 바꾼다.
    PENDING → RUNNING → COMPLETED 또는 FAILED(error = 사용자에게 보여 줄 문구).

    백엔드가 분석 기록에 넣어 주는 값 (DB는 워커가 읽지 않는다):
        file_path, file_hash                                  제출 파일 (이미 있음)
        head: {"storage_key", "file_hash", "label"} | null    현재 HEAD (새 문서면 null)
        base: {"storage_key", "file_hash"} | null             제출자가 받아서 고친 기준 버전 (HEAD와 같으면 null이어도 됨)
    워커가 기록에 더하는 값:
        result   DocumentAnalysisResult 형식 (app/documents/schemas.py)
        content  {"hash", "version", "paragraph_count"}  본문 해시 → 승인 요청 때 analysis_metadata에 저장
        new_document_rows  새 문서(head 없음)만. 판정·요약용 변경 행 (문서 전체, 모두 '추가')
    COMPLETED면 3줄 요약(impact.summarize)과 영향 팀 판정(impact.judge)을 이 순서로 default 큐에 등록한다.
    요약이 몇 초면 끝나서 판정(~30초)보다 먼저 화면에 뜬다.

Redis는 동기 클라이언트를 쓴다 (app.db.redis의 비동기 클라이언트는 FastAPI 이벤트 루프 전용).
"""

import json
import logging
import time
from functools import lru_cache

from celery.exceptions import SoftTimeLimitExceeded
from redis import Redis
from redis.exceptions import RedisError, WatchError

from app.core.config import settings
from app.core.document_workflow import (
    DISPATCH_LEASE_SECONDS,
    DISPATCH_RETRY_SECONDS,
    IMPACT_PARTS,
    MINOR_POLICY_VERSION,
    impact_generation,
    impact_ready,
)
from app.core.enums import AnalysisStatus
from app.core.redis_keys import UPLOAD_REGISTRY, analysis_key
from app.pipeline.analyze import ParseError, analyze
from app.pipeline.chunking.hashing import CONTENT_HASH_VERSION, content_hash
from app.pipeline.diff.diff import diff_documents, to_rows
from app.pipeline.diff.minor import NOT_MINOR
from app.pipeline.models import ParsedDocument
from app.pipeline.normalizing.normalize import finalize_blocks
from app.storage import StorageError, get_storage
from app.worker.celery_app import celery_app
from app.worker.parsed_cache import SourceFile, get_prepared

logger = logging.getLogger(__name__)

UNKNOWN_ERROR_MESSAGE = "문서를 분석하지 못했습니다. 잠시 후 다시 시도해 주세요."
TIMEOUT_MESSAGE = "문서가 커서 분석 시간이 초과되었습니다. 문서를 나눠 다시 올려 주세요."
MISSING_FILE_MESSAGE = "분석할 파일을 찾을 수 없습니다. 다시 업로드해 주세요."
CRASHED_MESSAGE = "이 문서를 분석하는 중에 작업이 반복해서 중단되었습니다. 문서를 나누거나 관리자에게 알려 주세요."
# 워커가 죽어(메모리 부족 등) 같은 분석이 큐로 돌아온 것을 몇 번까지 다시 하나.
# acks_late + reject_on_worker_lost라 죽은 작업은 바로 다시 들어온다. 같은 문서가 또 워커를 죽이면
# 하나뿐인 파싱 슬롯을 계속 막으므로 한 번만 더 해 보고 FAILED로 끝낸다.
MAX_REDELIVERIES = 1
STORAGE_RETRIES = 3

FINISHED = {AnalysisStatus.COMPLETED, AnalysisStatus.FAILED}
# 미리 파싱 시작 횟수 (저장 키별). 워커를 죽이는 파일이 끝없이 재전달되지 않게 센다
PREPARE_STARTS = "documents:prepare_starts:{}"
PREPARE_STARTS_TTL = 24 * 60 * 60



@lru_cache(maxsize=1)
def get_sync_redis() -> Redis:
    # redis-py 연결 풀은 fork된 자식 프로세스에서 알아서 새로 연결한다
    return Redis.from_url(settings.REDIS_URL, decode_responses=True)


def _prepare_redelivered(storage_key: str, retries: int) -> bool:
    """이번 시작이 워커가 죽어 돌아온 재전달 한도를 넘었는지. Redis를 못 쓰면 막지 않는다 (선택 작업)."""
    key = PREPARE_STARTS.format(storage_key)
    try:
        redis = get_sync_redis()
        starts = redis.incr(key)
        redis.expire(key, PREPARE_STARTS_TTL)
    except RedisError:
        logger.warning("미리 파싱 시작 횟수를 세지 못했습니다: %s", storage_key)
        return False
    # 우리가 부른 재시도(저장소 오류)는 retries만큼 정상적으로 다시 시작한다. 그보다 많으면 워커가 죽어 돌아온 것이다
    if starts > retries + 1 + MAX_REDELIVERIES:
        logger.error("미리 파싱이 반복해서 중단되어 건너뜁니다 (분석 때 다시 파싱): %s starts=%s", storage_key, starts)
        return True
    return False


def _clear_prepare_starts(storage_key: str) -> None:
    try:
        get_sync_redis().delete(PREPARE_STARTS.format(storage_key))
    except RedisError:
        pass  # TTL이 지나면 사라진다


@celery_app.task(
    bind=True,
    name="documents.prepare_upload",
    autoretry_for=(StorageError,),
    retry_backoff=True,
    max_retries=STORAGE_RETRIES,
)
def prepare_upload(self, storage_key: str, file_hash: str | None = None) -> str:
    """미리 파싱해 캐시에 둔다. 이미 있으면 바로 끝난다. 실패해도 분석 작업이 다시 해서 사용자에게 알린다.
    업로드 원본은 버려진 업로드 정리 목록(UPLOAD_REGISTRY)에 올린다 (app/worker/tasks/maintenance.py).
    acks_late라 워커가 죽으면 메시지가 돌아온다. 한 번만 더 해 보고 그다음엔 건너뛴다 (F1)."""
    try:
        # 처음 올린 시각만 남긴다 (재시도해도 시각이 늦춰지지 않게 nx)
        get_sync_redis().zadd(UPLOAD_REGISTRY, {storage_key: time.time()}, nx=True)
    except RedisError:
        logger.warning("업로드 정리 목록에 올리지 못했습니다: %s", storage_key)
    if _prepare_redelivered(storage_key, self.request.retries):
        return "FAILED"
    result = _prepare(storage_key, file_hash)
    _clear_prepare_starts(storage_key)  # 끝까지 왔다 (저장소 오류로 다시 시도할 때는 여기 오지 않는다)
    return result


def _prepare(storage_key: str, file_hash: str | None) -> str:
    try:
        get_prepared(get_storage(), SourceFile(storage_key, file_hash), submitted=True, redis=get_sync_redis())
        return "COMPLETED"
    except FileNotFoundError:
        logger.warning("미리 파싱할 파일이 없습니다: %s", storage_key)
    except ParseError as exc:  # 읽을 수 없는 파일, 인젝션 의심, 지원하지 않는 형식
        logger.info("미리 파싱 불가: %s (%s)", storage_key, exc)
    except SoftTimeLimitExceeded:
        logger.warning("미리 파싱 시간 초과: %s", storage_key)
    except StorageError:
        raise  # 저장소 일시 오류 → 다시 시도
    except Exception:
        logger.exception("미리 파싱 실패: %s", storage_key)
    return "FAILED"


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


def _set_result(redis: Redis, key: str, result: dict, **extra) -> bool:
    def change(record):
        if record.get("result", {}).get("status") in FINISHED:
            return None  # 이미 끝난 분석 (중복 실행)
        record["result"] = result
        record.update(extra)
        return record

    return update_record(redis, key, change) is not None


def _failed(analysis_id: int, message: str) -> dict:
    return {"version_id": analysis_id, "status": AnalysisStatus.FAILED, "error": message, "placeholder": False}


def new_document_rows(document: ParsedDocument) -> list[dict]:
    """새 문서(HEAD 없음)의 판정·요약용 변경 행: 빈 문서와 비교해 문서 전체를 '추가'로.

    자르지 않는다. 앞부분만 넘기면 뒤에만 관련된 팀을 '영향 없음'으로 조용히 놓친다. 판정은 상한을 넘으면 나눠서 보고
    (judge/split.py), 요약은 자체로 앞쪽 일부만 쓴다 (summary/llm.py MAX_CHANGES).
    """
    empty = ParsedDocument(blocks=(), source_format=document.source_format)
    return to_rows(diff_documents(empty, document), include_meta=False)


def _new_rows_extra(analysis_id: int, record: dict, document: ParsedDocument) -> dict:
    """새 문서면 변경 행을 미리 만들어 기록에 넣는다 (요약·판정 작업이 캐시를 다시 읽고 비교하지 않게).
    만들지 못해도 분석은 COMPLETED로 두고, 요약·판정이 예전처럼 직접 만든다."""
    if record.get("head"):
        return {}
    try:
        return {"new_document_rows": new_document_rows(document)}
    except Exception:
        logger.exception("새 문서 변경 행을 미리 만들지 못했습니다: analysis_id=%s", analysis_id)
        return {}


def _run_analysis(analysis_id: int, record: dict) -> tuple[dict, dict, dict]:
    storage = get_storage()
    new = get_prepared(storage, SourceFile(record["file_path"], record.get("file_hash")), submitted=True, redis=get_sync_redis())
    head = base = None
    head_info, base_info = record.get("head"), record.get("base")
    if head_info:
        head = get_prepared(
            storage, SourceFile(head_info["storage_key"], head_info.get("file_hash")),
            submitted=False, redis=get_sync_redis(), label="현재 HEAD",
        )
        same_as_head = base_info and base_info.get("file_hash") == head_info.get("file_hash")
        if base_info and not same_as_head:
            base = get_prepared(
                storage, SourceFile(base_info["storage_key"], base_info.get("file_hash")),
                submitted=False, redis=get_sync_redis(), label="기준 버전",
            )
    result = analyze(
        prepared=new,
        head_document=head.document if head else None,
        base_document=base.document if base else None,
        head_label=(head_info or {}).get("label", ""),
        mask_key=settings.PII_MASK_KEY,
    )
    paragraphs = finalize_blocks(new.document)
    content = {
        "hash": content_hash(paragraphs),
        "version": CONTENT_HASH_VERSION,
        "paragraph_count": sum(1 for p in paragraphs if not p.is_noise),
    }
    payload = {
        "version_id": analysis_id,
        "status": AnalysisStatus.COMPLETED,
        "error": None,
        **result.as_dict(),
        "placeholder": False,
    }
    if head_info and record.get("document_grade") and head_info.get("document_grade") != record["document_grade"]:
        payload["minor"] = NOT_MINOR.as_dict()
    return payload, content, {**_new_rows_extra(analysis_id, record, new.document), "minor_policy_version": MINOR_POLICY_VERSION}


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


@celery_app.task(
    bind=True,
    name="documents.analyze_version",
    autoretry_for=(RedisError,),
    retry_backoff=True,
    max_retries=STORAGE_RETRIES,
)
def analyze_version(self, analysis_id: int) -> str:
    """분석하고 결과 상태(COMPLETED·FAILED·SKIPPED·MISSING)를 돌려준다. 몇 번 실행해도 결과가 같다."""
    redis = get_sync_redis()
    key = analysis_key(analysis_id)

    def start(record):
        result = record.get("result", {})
        if result.get("status") in FINISHED:
            return None
        if result.get("status") == AnalysisStatus.RUNNING and record.get("analysis_task_id") not in (None, self.request.id):
            return None
        record["analysis_task_id"] = self.request.id
        # 시작 횟수. 우리가 부른 재시도(self.retry, 저장소·Redis 오류)는 retries만큼 정상적으로 다시 시작한다.
        # 그보다 많이 시작했으면 끝나지 못하고 큐로 돌아온 것(워커가 죽음)이다.
        starts = record.get("starts", 0) + 1
        record["starts"] = starts
        if starts > self.request.retries + 1 + MAX_REDELIVERIES:
            record["result"] = _failed(analysis_id, CRASHED_MESSAGE)
            return record
        record["result"] = {**result, "version_id": analysis_id, "status": AnalysisStatus.RUNNING}
        record["started_at"] = time.time()  # 멈춘 분석 정리(maintenance)가 RUNNING을 이 시각부터 잰다
        return record

    record = update_record(redis, key, start)
    if record is None:
        exists = redis.exists(key)
        if exists:
            dispatch_pending_impact(redis, analysis_id)
        return "SKIPPED" if exists else "MISSING"  # 끝난 분석이거나 기록이 만료·취소됨
    if record["result"]["status"] == AnalysisStatus.FAILED:
        logger.error("분석이 반복해서 중단되어 실패로 끝냅니다: analysis_id=%s starts=%s", analysis_id, record["starts"])
        return AnalysisStatus.FAILED

    extra: dict = {}
    try:
        payload, content, extra = _run_analysis(analysis_id, record)
    except FileNotFoundError:
        logger.warning("분석할 파일이 없습니다: analysis_id=%s", analysis_id)
        payload, content = _failed(analysis_id, MISSING_FILE_MESSAGE), None
    except ParseError as exc:  # 사용자용 문구 그대로 (InjectionBlocked 포함)
        payload, content = _failed(analysis_id, str(exc)), None
    except SoftTimeLimitExceeded:
        payload, content = _failed(analysis_id, TIMEOUT_MESSAGE), None
    except StorageError as exc:
        if self.request.retries < STORAGE_RETRIES:
            raise self.retry(exc=exc, countdown=2 ** (self.request.retries + 1)) from exc
        logger.exception("저장소 오류로 분석 실패: analysis_id=%s", analysis_id)
        payload, content = _failed(analysis_id, UNKNOWN_ERROR_MESSAGE), None
    except Exception:
        logger.exception("분석 실패: analysis_id=%s", analysis_id)
        payload, content = _failed(analysis_id, UNKNOWN_ERROR_MESSAGE), None

    if content:
        extra["content"] = content
    if payload["status"] == AnalysisStatus.COMPLETED:
        extra.update(impact_dispatch={}, impact_queued_at=time.time())
    written = _set_result(redis, key, payload, **extra)
    if written and payload["status"] == AnalysisStatus.COMPLETED:
        dispatch_pending_impact(redis, analysis_id)
    return payload["status"]
