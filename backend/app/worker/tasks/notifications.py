"""알림 예약 작업 (default 큐). 일정은 celery_app.beat_schedule.

send_due_reminders (매시 정각)
    영향 팀 변경 알림을 받고 2일이 지나도 작업 필요 여부를 응답하지 않은 알림을 한 번 리마인드한다.
    reminded_at을 표시해 목록 맨 위로 올리고, 접속 중인 사용자에게는 Redis → API 웹소켓으로 바로 알린다.
    규칙은 app/notifications/service.send_due_reminders에 있다.
"""

import asyncio
from functools import partial

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.db import models  # noqa: F401  모든 매퍼를 등록해 조인 대상 모델을 찾게 한다
from app.notifications import relay, service
from app.worker.celery_app import celery_app


async def _send_due_reminders() -> dict[str, int]:
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    redis = Redis.from_url(settings.REDIS_URL, decode_responses=True)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            return await service.send_due_reminders(db, partial(relay.publish, redis))
    finally:
        await redis.aclose()
        await engine.dispose()


@celery_app.task(name="notifications.send_due_reminders")
def send_due_reminders() -> dict[str, int]:
    return asyncio.run(_send_due_reminders())
