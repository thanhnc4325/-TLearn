from arq import ArqRedis, create_pool
from arq.connections import RedisSettings

from app.core.config import get_settings

settings = get_settings()

_pool: ArqRedis | None = None


def arq_redis_settings() -> RedisSettings:
    """ARQ connection settings derived from the SAME URL the rest of the app uses
    (`settings.redis_connection_url`), so a Redis password configured via REDIS_URL applies to
    the job queue too. Without REDIS_URL the URL is `redis://<host>:<port>/0`, i.e. exactly the
    previous `RedisSettings(host, port)` (database 0, no auth) -- no behaviour change."""
    return RedisSettings.from_dsn(settings.redis_connection_url)


_redis_settings = arq_redis_settings  # backwards-compatible alias


async def get_arq_pool() -> ArqRedis:
    global _pool
    if _pool is None:
        _pool = await create_pool(_redis_settings())
    return _pool
