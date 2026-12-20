"""R17-A01: a rate-limit counter must never be left without an expiry.

Before the fix, enforce_rate_limit sent INCR and then, only for the first hit, a separate EXPIRE. If that EXPIRE failed or timed
out after INCR had succeeded, the counter kept no TTL, later hits never set one, and the bucket answered 429 for ever.

The fix counts every hit through one atomic Lua script (INCR, TTL, and EXPIRE only when the key has no TTL). These tests run
against a fake that executes the same steps atomically, with a controllable clock, and that reproduces Redis's real behaviour
that an error inside a script does NOT roll back the commands that already ran. The real script on real DEV Redis is exercised
by tools/r17_a01/dev_redis_probe.py (evidence/r17_a01_closure/).

Groups: A normal behaviour, B expiry/reply failures, C concurrency, D recovery, E D07 regression, F security and scope.
"""

import asyncio
import logging
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.core import rate_limit

WINDOW = 60


class _ScriptRedis:
    """Emulates _RATE_LIMIT_HIT_LUA. The body of eval runs without any await, like a script on the single Redis thread."""

    def __init__(self) -> None:
        self.now = 0
        self.data: dict[str, list] = {}  # key -> [count, expires_at or None]
        self.commands: list[str] = []
        self.eval_calls = 0
        self.fail_expire_times = 0  # make the EXPIRE inside the script fail this many times (after INCR has run)
        self.after_script = None  # optional coroutine factory run after the atomic body, before the reply reaches the client

    def _purge(self, key: str) -> None:
        entry = self.data.get(key)
        if entry and entry[1] is not None and entry[1] <= self.now:
            del self.data[key]

    def ttl_of(self, key: str) -> int:
        self._purge(key)
        if key not in self.data:
            return -2
        exp = self.data[key][1]
        return -1 if exp is None else exp - self.now

    def set_legacy(self, key: str, count: int) -> None:
        """A counter left by the former INCR-then-EXPIRE sequence: a count and no TTL."""
        self.data[key] = [count, None]

    async def eval(self, script, numkeys, key, window):
        assert script is rate_limit._RATE_LIMIT_HIT_LUA and numkeys == 1
        self.eval_calls += 1
        await asyncio.sleep(0)  # network round-trip: other coroutines may run here, but not inside the script
        # ---- atomic body ------------------------------------------------------------------------------------------
        self._purge(key)
        self.commands.append("INCR")
        entry = self.data.setdefault(key, [0, None])
        entry[0] += 1
        hits = entry[0]
        self.commands.append("TTL")
        ttl = self.ttl_of(key)
        if ttl < 0:
            self.commands.append("EXPIRE")
            if self.fail_expire_times > 0:
                self.fail_expire_times -= 1
                raise ResponseError("ERR simulated EXPIRE failure inside the script")  # INCR is NOT rolled back
            entry[1] = self.now + int(window)
            ttl = int(window)
        # ---- end of atomic body ------------------------------------------------------------------------------------
        if self.after_script is not None:
            await self.after_script()
        return [hits, ttl]


class _Reply:
    """A Redis that answers the script with a fixed reply, or raises, or hangs."""

    def __init__(self, reply=None, exc=None, hang=False):
        self.reply, self.exc, self.hang = reply, exc, hang

    async def eval(self, *args):
        if self.hang:
            await asyncio.sleep(30)
        if self.exc is not None:
            raise self.exc
        return self.reply


async def _hit(fake, ident="user@example.com", *, bucket="t", limit=3, window=WINDOW, fail_closed=True):
    with patch("app.core.rate_limit.get_redis", return_value=fake):
        await rate_limit.enforce_rate_limit(bucket, ident, limit=limit, window_seconds=window, fail_closed=fail_closed)


async def _status(fake, **kw) -> int:
    try:
        await _hit(fake, **kw)
        return 200
    except rate_limit.RateLimitUnavailableError:
        return 503
    except HTTPException as exc:
        return exc.status_code


def _key(ident="user@example.com", bucket="t"):
    return rate_limit._rl_key(bucket, ident)


# ============================================================================================ A. normal behaviour
async def test_a1_first_hit_creates_counter_with_window_ttl():
    r = _ScriptRedis()
    await _hit(r)
    assert r.data[_key()][0] == 1
    assert r.ttl_of(_key()) == WINDOW


async def test_a2_ttl_is_not_extended_by_later_hits():
    r = _ScriptRedis()
    await _hit(r, limit=100)
    r.now = 25
    await _hit(r, limit=100)
    r.now = 50
    await _hit(r, limit=100)
    assert r.ttl_of(_key()) == WINDOW - 50  # fixed window from the first hit
    assert r.commands.count("EXPIRE") == 1


async def test_a3_limit_semantics_unchanged_and_retry_after_is_remaining_ttl():
    r = _ScriptRedis()
    assert [await _status(r) for _ in range(3)] == [200, 200, 200]
    r.now = 20
    with pytest.raises(HTTPException) as exc:
        await _hit(r)
    assert exc.value.status_code == 429
    assert exc.value.headers["Retry-After"] == str(WINDOW - 20)


async def test_a4_counter_expires_and_window_restarts():
    r = _ScriptRedis()
    for _ in range(5):
        await _status(r)
    r.now = WINDOW  # the window has elapsed
    assert await _status(r) == 200
    assert r.data[_key()][0] == 1 and r.ttl_of(_key()) == WINDOW


async def test_a5_buckets_and_identifiers_are_isolated():
    r = _ScriptRedis()
    for _ in range(4):
        await _status(r, bucket="forgot:email")
    assert await _status(r, bucket="forgot:email") == 429
    assert await _status(r, bucket="forgot:ip") == 200
    assert await _status(r, ident="other@example.com", bucket="forgot:email") == 200
    assert await _status(r, ident="USER@example.com ", bucket="forgot:email") == 429  # same normalised identifier


async def test_a6_ttl_zero_in_last_half_second_is_valid_and_retry_after_at_least_one():
    # Redis rounds TTL to whole seconds, so a live key in its last 500 ms reports 0. That is a valid reply, not a failure.
    with pytest.raises(HTTPException) as exc:
        await _hit(_Reply(reply=[9, 0]))
    assert exc.value.status_code == 429 and exc.value.headers["Retry-After"] == "1"


# ============================================================================================ B. expiry / reply failures
@pytest.mark.parametrize("fail_closed", [True, False])
async def test_b1_expire_failing_inside_script_never_succeeds_silently_and_self_repairs(fail_closed):
    r = _ScriptRedis()
    r.fail_expire_times = 1
    status = await _status(r, fail_closed=fail_closed)
    assert status == (503 if fail_closed else 200)  # an expiry failure is a limiter failure, handled per bucket mode
    assert r.data[_key()] == [1, None]  # Redis keeps the INCR: this is exactly the R17-A01 state
    assert await _status(r, fail_closed=fail_closed) == 200  # next hit: no failure injected
    assert r.data[_key()][0] == 2  # counter NOT reset
    assert r.ttl_of(_key()) == WINDOW  # ... and the missing TTL has been repaired


@pytest.mark.parametrize(
    "exc",
    [RedisConnectionError("connection reset"), RedisTimeoutError("timeout"), OSError("unreachable"), ResponseError("NOSCRIPT")],
)
async def test_b2_script_call_errors_fail_closed_or_open(exc):
    assert await _status(_Reply(exc=exc), fail_closed=True) == 503
    assert await _status(_Reply(exc=exc), fail_closed=False) == 200


@pytest.mark.parametrize(
    "reply",
    [
        None, 1, "1", [], [1], [1, 2, 3], ("x", 5), [None, 5], [0, 5], [-1, 5], [True, 5], [1.5, 5],
        [1, None], [1, "60"], [1, -1], [1, -2], [1, True], [1, 2.5], {"hits": 1, "ttl": 5},
    ],
)
async def test_b3_malformed_reply_counter_or_ttl_is_a_failure_never_a_success(reply):
    assert await _status(_Reply(reply=reply), fail_closed=True) == 503
    assert await _status(_Reply(reply=reply), fail_closed=False) == 200  # fail-open buckets keep their documented behaviour


async def test_b4_hanging_redis_is_bounded(monkeypatch):
    monkeypatch.setattr(rate_limit, "RATE_LIMIT_REDIS_TIMEOUT_SECONDS", 0.05)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    assert await _status(_Reply(hang=True), fail_closed=True) == 503
    assert loop.time() - t0 < 2


async def test_b5_client_timeout_after_server_ran_script_leaves_counter_with_ttl(monkeypatch):
    # The reply is lost after the script ran on the server (client-side timeout). The server state is still consistent.
    monkeypatch.setattr(rate_limit, "RATE_LIMIT_REDIS_TIMEOUT_SECONDS", 0.05)
    r = _ScriptRedis()

    async def slow_reply():
        await asyncio.sleep(1)

    r.after_script = slow_reply
    assert await _status(r, fail_closed=True) == 503
    assert r.data[_key()][0] == 1 and r.ttl_of(_key()) == WINDOW


@pytest.mark.parametrize("window", [0, -5, None, "60", True, 1.5])
async def test_b6_invalid_window_never_reaches_redis(window):
    r = _ScriptRedis()
    assert await _status(r, window=window, fail_closed=True) == 503
    assert await _status(r, window=window, fail_closed=False) == 200
    assert r.eval_calls == 0 and r.data == {}  # EXPIRE 0 would delete the key; never sent


# ============================================================================================ C. concurrency
async def test_c1_concurrent_first_hits_count_exactly_and_set_one_expiry():
    r = _ScriptRedis()
    statuses = await asyncio.gather(*[_status(r, limit=5) for _ in range(25)])
    assert sorted(statuses) == [200] * 5 + [429] * 20
    assert r.data[_key()][0] == 25
    assert r.commands.count("EXPIRE") == 1
    assert r.ttl_of(_key()) == WINDOW


async def test_c2_concurrent_hits_on_legacy_key_repair_once_without_reset():
    r = _ScriptRedis()
    r.set_legacy(_key(), 7)
    statuses = await asyncio.gather(*[_status(r, limit=5) for _ in range(10)])
    assert statuses == [429] * 10
    assert r.data[_key()][0] == 17
    assert r.commands.count("EXPIRE") == 1


# ============================================================================================ D. recovery
async def test_d1_legacy_permanent_counter_is_given_a_ttl_without_reset_then_expires():
    r = _ScriptRedis()
    r.set_legacy(_key(), 7)  # what R17-A01 left behind: over the limit, no TTL
    assert await _status(r) == 429  # still limited: the counter was NOT silently reset
    assert r.data[_key()][0] == 8 and r.ttl_of(_key()) == WINDOW
    r.now = WINDOW
    assert await _status(r) == 200  # lockout ends after one window instead of never
    assert r.data[_key()][0] == 1


async def test_d2_after_redis_outage_service_resumes_with_ttl():
    down = _Reply(exc=RedisConnectionError("down"))
    assert await _status(down, fail_closed=True) == 503
    r = _ScriptRedis()
    assert await _status(r, fail_closed=True) == 200
    assert r.ttl_of(_key()) == WINDOW


# ============================================================================================ E. D07 regression
async def test_e1_fail_closed_refusal_is_the_d07_503_with_retry_after_60():
    with pytest.raises(rate_limit.RateLimitUnavailableError) as exc:
        await _hit(_Reply(exc=RedisConnectionError("down")), fail_closed=True)
    assert exc.value.status_code == 503 and exc.value.headers["Retry-After"] == "60"


async def test_e2_fail_open_default_is_unchanged():
    assert await _status(_Reply(exc=RedisConnectionError("down")), fail_closed=False) == 200
    with patch("app.core.rate_limit.get_redis", return_value=_Reply(exc=RedisConnectionError("down"))):
        await rate_limit.enforce_rate_limit("login:email", "a@example.com", limit=1, window_seconds=60)  # default mode


async def test_e3_no_in_memory_fallback():
    # With Redis broken, no number of attempts ever reaches a 429 from some local counter: fail closed stays 503, open stays 200.
    down = _Reply(exc=RedisConnectionError("down"))
    assert {await _status(down, limit=1, fail_closed=True) for _ in range(5)} == {503}
    assert {await _status(down, limit=1, fail_closed=False) for _ in range(5)} == {200}


# ============================================================================================ F. security and scope
async def test_f1_logs_name_bucket_and_error_class_only(caplog):
    ident = "private.person@example.com"
    caplog.set_level(logging.WARNING, logger=rate_limit.logger.name)
    for fc in (True, False):
        await _status(_Reply(reply=[1, -1]), ident=ident, bucket="forgot:email", fail_closed=fc)
        await _status(_Reply(exc=RedisConnectionError(f"boom {ident}")), ident=ident, bucket="forgot:email", fail_closed=fc)
    text = caplog.text
    assert "forgot:email" in text
    assert ident not in text and "private" not in text and _key(ident, "forgot:email") not in text


def test_f2_script_touches_one_key_and_never_deletes_or_scans():
    lua = rate_limit._RATE_LIMIT_HIT_LUA.upper()
    for forbidden in ("DEL", "UNLINK", "FLUSH", "KEYS", "SCAN", "SET'", "PERSIST", "KEYS[2]"):
        assert forbidden not in lua.replace("KEYS[1]", "")
    assert "EXPIRE" in lua and "INCR" in lua and "TTL" in lua


async def test_f3_only_counting_commands_are_issued():
    r = _ScriptRedis()
    r.set_legacy(_key("x@example.com"), 3)
    for ident in ("a@example.com", "a@example.com", "x@example.com"):
        await _status(r, ident=ident)
    assert set(r.commands) <= {"INCR", "TTL", "EXPIRE"}


async def test_f4_key_is_hashed_not_raw_identifier():
    r = _ScriptRedis()
    await _hit(r, ident="secret.name@example.com")
    assert all("secret" not in k and "example" not in k for k in r.data)
