"""Celery 앱. 작업 함수는 app/worker/tasks/ 아래에 두고 include에 등록한다.

설정을 고른 이유 (문서 파싱은 몇 초~몇십 초 걸리고 메모리를 많이 쓴다):
- acks_late + reject_on_worker_lost: 작업이 끝난 뒤에 "처리 완료"를 알린다. 워커가 도중에 죽으면 작업이 큐로 돌아간다.
  대신 같은 작업이 두 번 돌 수 있으니 작업은 몇 번 실행해도 결과가 같게 만든다.
- prefetch_multiplier=1: 워커가 작업을 미리 여러 개 가져가 쌓아 두지 않는다 (긴 작업 뒤에 짧은 작업이 묶여 기다리지 않게).
- visibility_timeout: Redis 브로커는 이 시간 안에 완료 신호가 없으면 다른 워커에 다시 준다. 가장 긴 작업(time_limit)보다 길게.
- 큐 분리: parse(무거운 파싱, 동시 실행 1~2개)와 default(알림·정리 같은 가벼운 작업)를 따로 둔다.
- max_memory_per_child: 작업이 끝난 뒤 자식 프로세스 메모리가 이 값을 넘으면 새로 띄운다 (Docling·torch가 쥔 메모리 회수).
  건수 기준(max_tasks_per_child)은 쓰지 않는다. 메모리가 괜찮아도 모델을 다시 올리느라 다음 작업이 느려진다.
- 결과 저장(result backend)은 쓰지 않는다. 작업 결과는 우리가 정한 형식으로 Redis·DB에 직접 저장한다.
"""

from celery import Celery
from celery.schedules import crontab
from kombu import Queue

from app.core.config import settings

PARSE_QUEUE = "parse"
DEFAULT_QUEUE = "default"
EMBEDDING_QUEUE = "embedding"
# 파싱 한 건의 최대 시간 (kordoc 시간 제한 180초 + Docling 여유)
TASK_TIME_LIMIT = 10 * 60
# 자식 프로세스 메모리 상한 (KB). 실측 전 추정값 3GB → 운영에서 파싱 한 건 뒤 메모리를 보고 EC2 사양에 맞춰 조정
MAX_MEMORY_PER_CHILD_KB = 3 * 1024 * 1024
# 임베딩 한 건(모델 로드 + 모델 여러 개 순차 처리)은 파싱보다 오래 걸린다. embed_version 작업에만 적용한다.
EMBEDDING_TIME_LIMIT = 30 * 60

celery_app = Celery(
    "heady",
    broker=settings.CELERY_BROKER_URL or settings.REDIS_URL,
    include=[
        "app.worker.tasks.documents", "app.worker.tasks.impact", "app.worker.tasks.maintenance",
        "app.worker.tasks.embedding",
    ],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    worker_max_memory_per_child=MAX_MEMORY_PER_CHILD_KB,
    task_time_limit=TASK_TIME_LIMIT,
    task_soft_time_limit=TASK_TIME_LIMIT - 60,
    broker_transport_options={"visibility_timeout": max(TASK_TIME_LIMIT, EMBEDDING_TIME_LIMIT) * 2},
    broker_connection_retry_on_startup=True,
    task_default_queue=DEFAULT_QUEUE,
    # 큐 이름과 routing_key를 같게 묶어야 task_routes의 queue 지정대로 들어간다
    task_queues=(
        Queue(DEFAULT_QUEUE, routing_key=DEFAULT_QUEUE),
        Queue(PARSE_QUEUE, routing_key=PARSE_QUEUE),
        Queue(EMBEDDING_QUEUE, routing_key=EMBEDDING_QUEUE),
    ),
    task_default_routing_key=DEFAULT_QUEUE,
    task_routes={
        "documents.embed_version": {"queue": EMBEDDING_QUEUE},
        "documents.embed_missing": {"queue": EMBEDDING_QUEUE},
        "documents.*": {"queue": PARSE_QUEUE},
    },
    timezone="Asia/Seoul",
    enable_utc=True,
)

# Celery Beat 예약 작업 (app/worker/tasks/maintenance.py). Beat 프로세스는 하나만 띄운다 (docker-compose.prod.yml의 beat).
# 리마인드(1시간마다, 48시간 지난 미응답 알림)는 알림 쪽 send_due_reminders가 준비되면 여기에 더한다.
celery_app.conf.beat_schedule = {
    "expire-stuck-analyses": {
        "task": "maintenance.expire_stuck_analyses",
        "schedule": 5 * 60,
    },
    "cleanup-abandoned-uploads": {
        "task": "maintenance.cleanup_abandoned_uploads",
        "schedule": crontab(hour=4, minute=0),  # timezone(Asia/Seoul) 기준 새벽 4시
    },
    # 청크가 없는 HEAD 버전(큐 등록 실패, 도입 전 승인분)의 임베딩을 다시 요청한다 (worker/tasks/embedding.py)
    "embed-missing-versions": {
        "task": "documents.embed_missing",
        "schedule": 30 * 60,
    },
}
