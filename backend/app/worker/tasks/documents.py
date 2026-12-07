"""문서 작업. 지금은 업로드 직후 미리 파싱하기 하나.

prepare_upload(storage_key)
    저장소의 업로드 파일 → 파싱 → 개인정보 마스킹 → 인젝션 검사 → 본문 해시
    → Redis documents:prepared:* 에 저장 (형식은 app/worker/prepared.py)
    사용자가 문서·승인자를 고르는 동안 미리 끝내 두고, "분석 시작" 때 다시 파싱하지 않게 한다.

DB는 쓰지 않는다. 승인 요청 전 업로드는 버려질 수 있는 임시 상태라 Redis(24시간)에만 둔다.
Redis는 동기 클라이언트를 쓴다 (app.db.redis의 비동기 클라이언트는 FastAPI 이벤트 루프 전용).
"""

import logging
from functools import lru_cache

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.pipeline.analyze import ParseError, cache_signature, prepare
from app.pipeline.chunking.hashing import content_hash
from app.pipeline.normalizing.normalize import finalize_blocks
from app.storage import get_storage
from app.worker.celery_app import celery_app
from app.worker.prepared import (
    PREPARED_TTL,
    RUNNING_TTL,
    completed_record,
    failed_record,
    parse_record,
    prepared_key,
    running_record,
)

logger = logging.getLogger(__name__)

UNKNOWN_ERROR_MESSAGE = "문서를 분석하지 못했습니다. 잠시 후 다시 시도해 주세요."


@lru_cache(maxsize=1)
def get_sync_redis() -> Redis:
    # redis-py 연결 풀은 fork된 자식 프로세스에서 알아서 새로 연결한다
    return Redis.from_url(settings.REDIS_URL, decode_responses=True)


@celery_app.task(
    name="documents.prepare_upload",
    autoretry_for=(RedisError,),
    retry_backoff=True,
    max_retries=3,
)
def prepare_upload(storage_key: str) -> str:
    """미리 파싱하고 결과 상태(COMPLETED·FAILED·SKIPPED)를 돌려준다. 몇 번 실행해도 결과가 같다."""
    redis = get_sync_redis()
    storage = get_storage()
    try:
        with storage.open(storage_key) as path:
            signature = cache_signature(
                path, kordoc_cli=settings.KORDOC_CLI, mask_key=settings.PII_MASK_KEY
            )
            key = prepared_key(storage_key, signature)
            existing = parse_record(redis.get(key))
            if existing is not None and existing["status"] != "RUNNING":
                return "SKIPPED"  # 이미 끝난 결과가 있다 (중복 실행·재시도)
            redis.set(key, running_record(), ex=RUNNING_TTL)
            try:
                prepared = prepare(
                    path, kordoc_cli=settings.KORDOC_CLI, mask_key=settings.PII_MASK_KEY
                )
            except ParseError as exc:
                # 읽을 수 없는 파일, AI 지시로 보이는 문장 (InjectionBlocked) → 사용자용 문구 그대로
                redis.set(key, failed_record(str(exc)), ex=PREPARED_TTL)
                return "FAILED"
            except Exception:
                logger.exception("미리 파싱 실패: %s", storage_key)
                redis.set(key, failed_record(UNKNOWN_ERROR_MESSAGE), ex=PREPARED_TTL)
                return "FAILED"
            paragraphs = finalize_blocks(prepared.document)
            redis.set(
                key,
                completed_record(
                    prepared.dumps(),
                    content_hash(paragraphs),
                    sum(1 for p in paragraphs if not p.is_noise),
                ),
                ex=PREPARED_TTL,
            )
            return "COMPLETED"
    except FileNotFoundError:
        # 업로드가 만료·취소돼 파일이 지워졌다. 다시 해도 소용없으니 재시도하지 않는다
        logger.warning("미리 파싱할 파일이 없습니다: %s", storage_key)
        return "FAILED"
    except ParseError as exc:
        # 지원하지 않는 형식, 마스킹 키·kordoc 설정 없음 (cache_signature 단계)
        logger.warning("미리 파싱 불가: %s (%s)", storage_key, exc)
        return "FAILED"
