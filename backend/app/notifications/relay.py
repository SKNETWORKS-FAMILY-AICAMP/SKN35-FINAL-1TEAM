"""워커 → API 웹소켓 중계 (Redis Pub/Sub).

웹소켓 연결은 API 프로세스 메모리(manager)에만 있어 Celery 워커가 직접 보낼 수 없다.
워커는 publish로 채널에 {"user_id", "event"}를 올리고, API 프로세스마다 run_relay가 받아 자기 연결에 보낸다.
Pub/Sub은 받는 쪽이 없으면 메시지를 버린다. 놓친 이벤트는 다음 목록 조회로 보완되는 것만 이 채널로 보낸다.
"""

import asyncio
import json
import logging

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.notifications.manager import manager

logger = logging.getLogger(__name__)

CHANNEL = "notifications:events"
MAX_RETRY_SECONDS = 30


async def publish(redis: Redis, user_id: int, event: dict) -> None:
    await redis.publish(CHANNEL, json.dumps({"user_id": user_id, "event": event}))


async def deliver(raw: str) -> None:
    try:
        message = json.loads(raw)
        user_id, event = int(message["user_id"]), dict(message["event"])
    except (ValueError, KeyError, TypeError):
        logger.warning("알림 중계 메시지 형식 오류: %.200s", raw)
        return
    await manager.send_to_user(user_id, event)


async def run_relay(redis: Redis) -> None:
    """API 수명 동안 채널을 구독한다. Redis가 끊기면 점점 늘어나는 간격으로 다시 연결한다."""
    retry = 1
    while True:
        try:
            async with redis.pubsub(ignore_subscribe_messages=True) as pubsub:
                await pubsub.subscribe(CHANNEL)
                retry = 1
                async for message in pubsub.listen():
                    if message.get("type") == "message":
                        await deliver(message["data"])
        except asyncio.CancelledError:
            raise
        except (RedisError, OSError) as exc:
            logger.warning("알림 중계 구독 끊김, %s초 뒤 재연결: %s", retry, exc)
            await asyncio.sleep(retry)
            retry = min(retry * 2, MAX_RETRY_SECONDS)
