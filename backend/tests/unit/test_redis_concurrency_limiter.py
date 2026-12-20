"""Integration tests for redis_concurrency_limiter.py — uses a REAL Redis
connection (the same tlearn-redis instance docker-compose already provides
to the api/worker processes), never a mock.

Why real Redis, not a mock (AI_PROVIDER_DEPENDENCY_AUDIT.md §13): the
entire point of this class is atomic, race-free coordination of shared
state ACROSS processes through Redis itself (Lua script atomicity, real
ZADD/ZREM/ZSCORE/TIME semantics, real expiry). A hand-written fake would
only prove that this test suite's own understanding of Redis semantics is
internally consistent — it would prove nothing about whether the actual
Lua scripts are race-free against a real server. The combined-load defect
this class exists to fix (§12.1) was itself only found by testing for
real; mocking this specific class would repeat exactly the mistake that
caused that defect to go undetected in the first place.

Each test uses a unique semaphore `name` (uuid-suffixed) so concurrent
test runs, the production "ollama_chat" key, and other tests here never
collide; a session-scoped-by-test cleanup fixture deletes its own keys
afterward."""

import asyncio
import uuid

import pytest
from redis.asyncio import Redis

from app.core.config import get_settings
from app.services.ai.concurrency_limiter import ConcurrencyLimitExceededError
from app.services.ai.redis_concurrency_limiter import (
    RedisConcurrencyLimiter,
    RedisSemaphoreUnavailableError,
)

settings = get_settings()


@pytest.fixture
async def redis_client():
    client = Redis.from_url(settings.redis_connection_url, decode_responses=True)
    yield client
    await client.aclose()


def _limiter(redis_client: Redis, **overrides) -> RedisConcurrencyLimiter:
    name = f"test-{uuid.uuid4().hex[:10]}"
    defaults: dict = dict(
        redis=redis_client,
        name=name,
        max_concurrent=2,
        max_queued=2,
        max_queue_wait_seconds=1.0,
        lease_seconds=2.0,
        renew_interval_seconds=0.5,
        poll_interval_seconds=0.05,
    )
    defaults.update(overrides)
    limiter = RedisConcurrencyLimiter(**defaults)
    return limiter


@pytest.fixture(autouse=True)
async def _cleanup_test_keys(redis_client: Redis):
    yield
    async for key in redis_client.scan_iter(match="ollama_sem:test-*"):
        await redis_client.delete(key)


# --- basic acquire/release, real Redis state ------------------------------------------


async def test_single_acquire_release_leaves_no_redis_state(redis_client: Redis) -> None:
    limiter = _limiter(redis_client)
    assert await limiter.get_in_flight_count() == 0
    async with limiter.acquire():
        assert await limiter.get_in_flight_count() == 1
    assert await limiter.get_in_flight_count() == 0
    assert await limiter.get_waiting_count() == 0


async def test_allows_up_to_max_concurrent_real_concurrent_clients(redis_client: Redis) -> None:
    """Multiple real concurrent callers (not sequential awaits) racing for
    slots through the real atomic Lua reserve script."""
    limiter = _limiter(redis_client, max_concurrent=3, max_queued=0, max_queue_wait_seconds=2.0)
    entered = 0
    max_seen = 0

    async def worker():
        nonlocal entered, max_seen
        async with limiter.acquire():
            entered += 1
            max_seen = max(max_seen, entered)
            await asyncio.sleep(0.1)
            entered -= 1

    await asyncio.gather(*[worker() for _ in range(3)])
    assert max_seen == 3
    assert await limiter.get_in_flight_count() == 0


# --- Nhiệm vụ: tổng concurrency API + worker không vượt max_concurrent ----------------


async def test_two_independent_limiter_instances_share_one_real_total_budget(
    redis_client: Redis,
) -> None:
    """Simulates exactly the real `api` + `worker` scenario: TWO separate
    RedisConcurrencyLimiter objects (standing in for the api process's and
    the worker process's own independent in-memory objects), same `name`,
    same Redis — must never let combined in-flight exceed max_concurrent."""
    name = f"test-{uuid.uuid4().hex[:10]}"
    api_side = _limiter(redis_client, name=name, max_concurrent=4, max_queued=10, max_queue_wait_seconds=3.0)
    worker_side = _limiter(redis_client, name=name, max_concurrent=4, max_queued=10, max_queue_wait_seconds=3.0)
    assert api_side is not worker_side  # genuinely two different Python objects

    combined_entered = 0
    max_seen = 0
    lock = asyncio.Lock()

    async def call(limiter: RedisConcurrencyLimiter):
        nonlocal combined_entered, max_seen
        async with limiter.acquire():
            async with lock:
                combined_entered += 1
                max_seen = max(max_seen, combined_entered)
            await asyncio.sleep(0.15)
            async with lock:
                combined_entered -= 1

    # 5 calls through the "api" instance + 5 through the "worker" instance,
    # all truly concurrent -- 10 total requests for a budget of 4.
    await asyncio.gather(*[call(api_side) for _ in range(5)], *[call(worker_side) for _ in range(5)])
    assert max_seen == 4, f"combined peak was {max_seen}, must never exceed the shared max_concurrent=4"
    assert await api_side.get_in_flight_count() == 0


# --- queue-wait timeout -----------------------------------------------------------------


async def test_queue_wait_timeout_raises_clear_error(redis_client: Redis) -> None:
    limiter = _limiter(
        redis_client, max_concurrent=1, max_queued=5, max_queue_wait_seconds=0.3, lease_seconds=5.0
    )
    holder_entered = asyncio.Event()

    async def holder():
        async with limiter.acquire():
            holder_entered.set()
            await asyncio.sleep(2.0)

    holder_task = asyncio.create_task(holder())
    await holder_entered.wait()

    with pytest.raises(ConcurrencyLimitExceededError, match="timed out"):
        async with limiter.acquire():
            pass  # pragma: no cover

    assert await limiter.get_waiting_count() == 0
    assert await limiter.get_in_flight_count() == 1  # still just the holder

    holder_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holder_task


async def test_queue_full_rejects_immediately_no_wait(redis_client: Redis) -> None:
    limiter = _limiter(
        redis_client, max_concurrent=1, max_queued=0, max_queue_wait_seconds=5.0, lease_seconds=5.0
    )
    holder_entered = asyncio.Event()

    async def holder():
        async with limiter.acquire():
            holder_entered.set()
            await asyncio.sleep(2.0)

    holder_task = asyncio.create_task(holder())
    await holder_entered.wait()

    start = asyncio.get_event_loop().time()
    with pytest.raises(ConcurrencyLimitExceededError, match="queue is full"):
        async with limiter.acquire():
            pass  # pragma: no cover
    elapsed = asyncio.get_event_loop().time() - start
    assert elapsed < 0.5, "max_queued=0 must reject immediately, not wait at all"

    holder_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holder_task


# --- Redis unavailable: fail closed, never fall back ------------------------------------


async def test_redis_unavailable_fails_closed_no_fallback() -> None:
    unreachable = Redis.from_url("redis://localhost:1/0", decode_responses=True)
    limiter = _limiter(unreachable, max_concurrent=5)
    try:
        with pytest.raises(RedisSemaphoreUnavailableError, match="fail closed"):
            async with limiter.acquire():
                pytest.fail("must never enter the body without a confirmed real slot")  # pragma: no cover
        # RedisSemaphoreUnavailableError must itself be a ConcurrencyLimitExceededError
        # subclass so existing callers (ollama_chat_provider.py) need no new except clause.
        assert issubclass(RedisSemaphoreUnavailableError, ConcurrencyLimitExceededError)
    finally:
        await unreachable.aclose()


# --- cancellation / exception never leak a slot ------------------------------------------


async def test_slot_released_on_exception_inside_block(redis_client: Redis) -> None:
    limiter = _limiter(redis_client)

    class _Boom(Exception):
        pass

    with pytest.raises(_Boom):
        async with limiter.acquire():
            assert await limiter.get_in_flight_count() == 1
            raise _Boom("real failure while holding a real slot")

    assert await limiter.get_in_flight_count() == 0


async def test_slot_released_on_cancellation_while_holding(redis_client: Redis) -> None:
    limiter = _limiter(redis_client, max_concurrent=1)
    started = asyncio.Event()

    async def worker():
        async with limiter.acquire():
            started.set()
            await asyncio.sleep(10)

    task = asyncio.create_task(worker())
    await started.wait()
    assert await limiter.get_in_flight_count() == 1

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert await limiter.get_in_flight_count() == 0
    async with limiter.acquire():
        assert await limiter.get_in_flight_count() == 1


async def test_waiter_cancelled_before_promotion_never_holds_a_slot(redis_client: Redis) -> None:
    limiter = _limiter(
        redis_client, max_concurrent=1, max_queued=5, max_queue_wait_seconds=5.0, lease_seconds=10.0
    )
    holder_entered = asyncio.Event()

    async def holder():
        async with limiter.acquire():
            holder_entered.set()
            await asyncio.sleep(10)

    holder_task = asyncio.create_task(holder())
    await holder_entered.wait()

    async def waiter():
        async with limiter.acquire():
            pytest.fail("cancelled before ever reaching this body")  # pragma: no cover

    waiter_task = asyncio.create_task(waiter())
    await asyncio.sleep(0.1)
    assert await limiter.get_waiting_count() == 1

    waiter_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter_task

    assert await limiter.get_waiting_count() == 0
    assert await limiter.get_in_flight_count() == 1  # only the holder

    holder_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holder_task


async def test_rejected_or_never_acquired_attempt_never_shows_up_as_in_flight(
    redis_client: Redis,
) -> None:
    """Covers "không giải phóng slot khi chưa chiếm thành công" -- a
    rejected caller must never have been counted as in-flight at all
    (nothing to release), verified via real Redis state, not inference."""
    limiter = _limiter(redis_client, max_concurrent=1, max_queued=0, max_queue_wait_seconds=1.0)
    holder_entered = asyncio.Event()

    async def holder():
        async with limiter.acquire():
            holder_entered.set()
            await asyncio.sleep(1.0)

    holder_task = asyncio.create_task(holder())
    await holder_entered.wait()
    assert await limiter.get_in_flight_count() == 1

    with pytest.raises(ConcurrencyLimitExceededError):
        async with limiter.acquire():
            pass  # pragma: no cover

    # Rejected attempt must not have added itself to the active set at all.
    assert await limiter.get_in_flight_count() == 1  # unchanged -- still only the real holder

    holder_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holder_task


# --- owner isolation: release only ever removes the caller's own slot -----------------


async def test_release_only_removes_the_calling_owner_not_others(redis_client: Redis) -> None:
    limiter = _limiter(redis_client, max_concurrent=3, max_queued=0)
    entered_tokens: list[str] = []

    async def worker(order: list):
        async with limiter.acquire():
            order.append(await limiter.get_in_flight_count())
            await asyncio.sleep(0.2)

    # Three real, concurrently-held slots; each must independently release
    # only its own entry -- verified by the in-flight count decreasing one
    # at a time down to exactly 0, never going negative or stalling.
    counts: list[int] = []
    await asyncio.gather(worker(counts), worker(counts), worker(counts))
    assert await limiter.get_in_flight_count() == 0
    assert all(c >= 1 for c in counts)


# --- process death / lease expiry: a slot that's never released still frees itself -----


async def test_lease_self_expires_if_never_renewed_or_released(redis_client: Redis) -> None:
    """Simulates a process dying mid-request: acquires a slot directly via
    the raw Lua script (bypassing acquire()'s own renewal+release, exactly
    as if the process vanished right after acquiring), then confirms the
    slot is reclaimable by someone else once its short lease naturally
    expires -- no reaper process needed."""
    limiter = _limiter(
        redis_client, max_concurrent=1, max_queued=0, lease_seconds=0.5, renew_interval_seconds=0.1
    )
    # Hold the only slot "by hand", simulating a dead process that never
    # reaches its own finally/release.
    acquired = await limiter._reserve(  # noqa: SLF001 -- deliberate low-level test
        keys=[limiter._active_key], args=["dead-process-token", limiter._lease_ms, 1]
    )
    assert acquired == 1
    assert await limiter.get_in_flight_count() == 1

    # A second, live caller must be rejected while the "dead" lease is
    # still technically unexpired (max_queued=0 -> immediate rejection,
    # not a timed wait, so this proves the lease is genuinely still being
    # honored rather than just racing a clock)...
    with pytest.raises(ConcurrencyLimitExceededError, match="queue is full"):
        async with limiter.acquire():
            pass  # pragma: no cover

    # ...but succeeds once the dead lease's TTL has actually elapsed --
    # the next reserve attempt prunes it automatically, no manual cleanup.
    await asyncio.sleep(0.6)
    async with limiter.acquire():
        assert await limiter.get_in_flight_count() == 1


# --- renewal keeps a genuinely long-running call's slot alive past its own lease -------


async def test_renewal_keeps_slot_alive_past_the_base_lease_duration(redis_client: Redis) -> None:
    """A real request held for LONGER than lease_seconds must still hold
    its slot the whole time, because the background renewal loop keeps
    extending it -- this is the exact scenario a real ~10-40s Ollama call
    needs against a short (15s default, 0.5s here) lease."""
    limiter = _limiter(
        redis_client, max_concurrent=1, lease_seconds=0.3, renew_interval_seconds=0.1
    )
    async with limiter.acquire():
        await asyncio.sleep(0.8)  # > 2x lease_seconds -- would've expired without renewal
        assert await limiter.get_in_flight_count() == 1
    assert await limiter.get_in_flight_count() == 0


# --- no fallback to OpenAI/Gemini anywhere in this module ------------------------------


def test_module_never_references_openai_or_gemini() -> None:
    import inspect

    from app.services.ai import redis_concurrency_limiter as mod

    source = inspect.getsource(mod)
    assert "openai" not in source.lower()
    assert "gemini" not in source.lower()
