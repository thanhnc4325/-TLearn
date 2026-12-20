"""Round 17: unit tests of the Admin daily AI limit (resolution, caching, fail-closed enforcement) and of the slide-annotation validation.
Redis is a small stateful fake and the database read is patched; the compare-and-set Lua script itself and the database constraints are verified
against a REAL Redis / PostgreSQL on the scratch cluster (tools/round17/limit_cas_check.py, tools/round17/scratch_migration_checks.sql)."""
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core import rate_limit
from app.services import ai_limit_service, annotation_service


class _Redis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.fail_incr = False
        self.published: list[tuple[str, str]] = []

    async def get(self, key):
        return self.kv.get(key)

    async def incr(self, key):
        if self.fail_incr:
            raise RedisConnectionError("down")
        self.kv[key] = str(int(self.kv.get(key, "0")) + 1)
        return int(self.kv[key])

    async def expire(self, key, ttl):
        return True

    async def eval(self, script, numkeys, key, *args):
        if script == rate_limit._PUBLISH_LIMIT_LUA:
            seq, limit, _ttl = args
            cur = self.kv.get(key)
            if cur and int(cur.split(":")[0]) > int(seq):
                return 0
            self.kv[key] = f"{seq}:{limit}"
            self.published.append((seq, limit))
            return 1
        raise AssertionError("unexpected script")


@pytest.fixture
def redis():
    r = _Redis()
    with patch("app.core.rate_limit.get_redis", return_value=r):
        yield r


async def test_cached_limit_is_used_without_reading_the_database(redis) -> None:
    redis.kv[rate_limit.EFFECTIVE_LIMIT_CACHE_KEY] = "7:12"
    with patch("app.core.rate_limit._load_effective_limit_from_db", AsyncMock()) as load:
        assert await rate_limit.get_effective_daily_limit() == 12
    load.assert_not_awaited()


async def test_cache_miss_reads_the_database_and_publishes(redis) -> None:
    with patch("app.core.rate_limit._load_effective_limit_from_db", AsyncMock(return_value=(3, 25))):
        assert await rate_limit.get_effective_daily_limit() == 25
    assert redis.kv[rate_limit.EFFECTIVE_LIMIT_CACHE_KEY] == "3:25"


async def test_publish_never_replaces_a_newer_value(redis) -> None:
    await rate_limit.publish_effective_limit(9, 40)
    await rate_limit.publish_effective_limit(8, 5)      # a slow reader holding an older row
    assert redis.kv[rate_limit.EFFECTIVE_LIMIT_CACHE_KEY] == "9:40"


async def test_enforcement_uses_the_admin_limit(redis) -> None:
    redis.kv[rate_limit.EFFECTIVE_LIMIT_CACHE_KEY] = "4:2"
    await rate_limit.check_and_increment_ai_quota("u1")
    await rate_limit.check_and_increment_ai_quota("u1")
    with pytest.raises(HTTPException) as exc:
        await rate_limit.check_and_increment_ai_quota("u1")
    assert exc.value.status_code == 429 and "giới hạn 2 " in exc.value.detail
    await rate_limit.check_and_increment_ai_quota("u2")   # per user


async def test_limit_unreadable_fails_closed_with_503_and_charges_nothing(redis) -> None:
    with patch("app.core.rate_limit._load_effective_limit_from_db", AsyncMock(side_effect=rate_limit.QuotaUnavailableError("db down"))):
        with pytest.raises(HTTPException) as exc:
            await rate_limit.check_and_increment_ai_quota("u1")
    assert exc.value.status_code == 503
    assert not any(k.startswith("ai_quota:u1") for k in redis.kv)


async def test_redis_failure_fails_closed_with_503(redis) -> None:
    redis.kv[rate_limit.EFFECTIVE_LIMIT_CACHE_KEY] = "1:50"
    redis.fail_incr = True
    with pytest.raises(HTTPException) as exc:
        await rate_limit.check_and_increment_ai_quota("u1")
    assert exc.value.status_code == 503


async def test_missing_settings_table_means_environment_default() -> None:
    from sqlalchemy.exc import ProgrammingError

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, *a, **k):
            raise ProgrammingError("select", {}, Exception('relation "ai_daily_limit_settings" does not exist'))

    with patch("app.db.session.AsyncSessionLocal", return_value=_Session()):
        assert await rate_limit._load_effective_limit_from_db() == (0, rate_limit.settings.max_ai_requests_per_day_per_user)


async def test_other_database_errors_fail_closed() -> None:
    class _Session:
        async def __aenter__(self):
            raise OSError("connection refused")

        async def __aexit__(self, *a):
            return False

    with patch("app.db.session.AsyncSessionLocal", return_value=_Session()):
        with pytest.raises(rate_limit.QuotaUnavailableError):
            await rate_limit._load_effective_limit_from_db()


@pytest.mark.parametrize("limit, reason, ok", [
    (0, "valid reason", False), (1001, "valid reason", False), (1, "abcd", False), (1, "    abcd    ", False), (50, "x" * 501, False),
    (1, "valid", True), (1000, "valid reason", True), (None, "back to default", True),
])
async def test_set_limit_validation(limit, reason, ok) -> None:
    db = AsyncMock()
    db.add = lambda row: None
    with patch("app.services.ai_limit_service.get_config", AsyncMock(return_value={"ok": True})), \
         patch("app.core.rate_limit.publish_effective_limit", AsyncMock()):
        if ok:
            db.refresh = AsyncMock(side_effect=lambda row: setattr(row, "seq", 1))
            assert await ai_limit_service.set_limit(db, admin=type("A", (), {"id": None})(), daily_limit=limit, reason=reason) == {"ok": True}
        else:
            with pytest.raises(HTTPException) as exc:
                await ai_limit_service.set_limit(db, admin=type("A", (), {"id": None})(), daily_limit=limit, reason=reason)
            assert exc.value.status_code == 422
            db.commit.assert_not_awaited()


async def test_set_limit_reports_503_when_the_cache_cannot_be_updated() -> None:
    db = AsyncMock()
    db.add = lambda row: None
    db.refresh = AsyncMock(side_effect=lambda row: setattr(row, "seq", 2))
    with patch("app.core.rate_limit.publish_effective_limit", AsyncMock(side_effect=RedisConnectionError("down"))):
        with pytest.raises(HTTPException) as exc:
            await ai_limit_service.set_limit(db, admin=type("A", (), {"id": None})(), daily_limit=10, reason="valid reason")
    assert exc.value.status_code == 503
    db.commit.assert_awaited_once()   # the row is stored (source of truth); the message says when it applies


# ------------------------------------------------------------------------------------------- annotation validation
@pytest.mark.parametrize("kind, points, ok", [
    ("pen", [{"x": 0, "y": 0}, {"x": 1, "y": 1}], True),
    ("pen", [{"x": 0.5, "y": 0.5}], False),                                   # a stroke needs two points
    ("text", [{"x": 0.5, "y": 0.5}], True),
    ("text", [{"x": 0.5, "y": 0.5}, {"x": 0.6, "y": 0.6}], False),            # text = exactly one anchor
    ("pen", [{"x": -0.01, "y": 0.5}, {"x": 0.5, "y": 0.5}], False),           # outside the slide
    ("pen", [{"x": 0.5, "y": 1.01}, {"x": 0.5, "y": 0.5}], False),
    ("pen", [{"x": float("nan"), "y": 0.5}, {"x": 0.5, "y": 0.5}], False),
    ("pen", [{"x": 0.1, "y": 0.1}] * 2001, False),                            # too long
    ("pen", [{"x": 0.1}, {"x": 0.2, "y": 0.2}], False),
    ("pen", [], False),
])
def test_annotation_points_validation(kind, points, ok) -> None:
    if ok:
        assert annotation_service._validate_points(kind, points)
    else:
        with pytest.raises(HTTPException) as exc:
            annotation_service._validate_points(kind, points)
        assert exc.value.status_code == 422


def test_annotation_points_are_rounded() -> None:
    assert annotation_service._validate_points("pen", [{"x": 0.123456, "y": 0.5}, {"x": 1, "y": 0}])[0] == {"x": 0.1235, "y": 0.5}


@pytest.mark.parametrize("kind, text, expect", [
    ("text", "  hello  ", "hello"), ("text", "   ", None), ("text", None, None), ("text", "x" * 501, None),
    ("pen", None, "NONE_OK"), ("pen", "text on a stroke", None),
])
def test_annotation_text_validation(kind, text, expect) -> None:
    if expect is None:
        with pytest.raises(HTTPException):
            annotation_service._validate_text(kind, text)
    elif expect == "NONE_OK":
        assert annotation_service._validate_text(kind, text) is None
    else:
        assert annotation_service._validate_text(kind, text) == expect
