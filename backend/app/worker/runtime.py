"""Process-local worker connections; async engines use no connection pool."""

from functools import lru_cache

from redis import Redis
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings


@lru_cache(maxsize=1)
def get_sync_redis() -> Redis:
    # redis-py 연결 풀은 fork된 자식 프로세스에서 알아서 새로 연결한다
    return Redis.from_url(settings.REDIS_URL, decode_responses=True)


def create_worker_engine():
    """Each asyncio.run invocation owns and disposes its own engine."""
    return create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
