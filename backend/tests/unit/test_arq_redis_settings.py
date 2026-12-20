"""Round 2.1: the ARQ job queue must honour a Redis password configured via REDIS_URL, and must
behave exactly as before when no password/URL is configured."""

from unittest.mock import patch

from app.core.config import Settings
from app.workers import pool


def _settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


def test_without_redis_url_matches_previous_host_port_behaviour() -> None:
    with patch.object(pool, "settings", _settings(redis_host="redis", redis_port=6379)):
        rs = pool.arq_redis_settings()
    assert (rs.host, rs.port, rs.database, rs.password) == ("redis", 6379, 0, None)


def test_password_in_redis_url_reaches_arq() -> None:
    url = "redis://:s3cret-pw@redis:6379/0"
    with patch.object(pool, "settings", _settings(redis_url=url)):
        rs = pool.arq_redis_settings()
    assert rs.password == "s3cret-pw" and rs.host == "redis" and rs.port == 6379


def test_worker_settings_use_the_shared_helper() -> None:
    from app.workers.worker import WorkerSettings

    assert WorkerSettings.redis_settings.database == 0
