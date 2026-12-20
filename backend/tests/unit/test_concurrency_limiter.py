"""Unit tests for concurrency_limiter.py — fully offline, no real Ollama or
network I/O. Exercises real asyncio scheduling (no mocked event loop), so
these genuinely verify acquire/release/queueing/cancellation behavior, not
just that the code was called."""

import asyncio

import pytest

from app.services.ai.concurrency_limiter import (
    ConcurrencyLimitExceededError,
    ConcurrencyLimiter,
)


def _limiter(**overrides) -> ConcurrencyLimiter:
    defaults = dict(name="test", max_concurrent=2, max_queued=2, max_queue_wait_seconds=0.3)
    defaults.update(overrides)
    return ConcurrencyLimiter(**defaults)


async def test_single_acquire_release_tracks_in_flight() -> None:
    limiter = _limiter()
    assert limiter.in_flight == 0
    async with limiter.acquire():
        assert limiter.in_flight == 1
    assert limiter.in_flight == 0


async def test_allows_up_to_max_concurrent_at_once() -> None:
    limiter = _limiter(max_concurrent=3, max_queued=0, max_queue_wait_seconds=1.0)
    entered = 0
    max_seen = 0

    async def worker():
        nonlocal entered, max_seen
        async with limiter.acquire():
            entered += 1
            max_seen = max(max_seen, entered)
            await asyncio.sleep(0.05)
            entered -= 1

    await asyncio.gather(*[worker() for _ in range(3)])
    assert max_seen == 3
    assert limiter.in_flight == 0


async def test_request_beyond_concurrent_and_queue_limit_is_rejected_immediately() -> None:
    limiter = _limiter(max_concurrent=1, max_queued=1, max_queue_wait_seconds=1.0)

    holder_entered = asyncio.Event()
    release_holder = asyncio.Event()

    async def holder():
        async with limiter.acquire():
            holder_entered.set()
            await release_holder.wait()

    async def queued_waiter():
        async with limiter.acquire():
            pass

    holder_task = asyncio.create_task(holder())
    await holder_entered.wait()

    waiter_task = asyncio.create_task(queued_waiter())
    await asyncio.sleep(0.05)  # let it register as waiting
    assert limiter.waiting == 1

    # A third caller arrives while 1 is in-flight and 1 is already queued
    # (max_queued=1) -- must be rejected immediately, no wait at all.
    with pytest.raises(ConcurrencyLimitExceededError, match="queue is full"):
        async with limiter.acquire():
            pass  # pragma: no cover -- must never be reached

    release_holder.set()
    await holder_task
    await waiter_task
    assert limiter.in_flight == 0
    assert limiter.waiting == 0


async def test_queue_wait_timeout_raises_and_releases_no_slot() -> None:
    limiter = _limiter(max_concurrent=1, max_queued=5, max_queue_wait_seconds=0.1)

    holder_entered = asyncio.Event()

    async def holder():
        async with limiter.acquire():
            holder_entered.set()
            await asyncio.sleep(1.0)  # held well beyond the queued caller's wait budget

    holder_task = asyncio.create_task(holder())
    await holder_entered.wait()

    with pytest.raises(ConcurrencyLimitExceededError, match="timed out"):
        async with limiter.acquire():
            pass  # pragma: no cover

    assert limiter.waiting == 0
    # The timed-out waiter must never have taken a slot -- holder still
    # holds the only one.
    assert limiter.in_flight == 1

    holder_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holder_task
    assert limiter.in_flight == 0


async def test_slot_released_when_caller_raises_inside_block() -> None:
    limiter = _limiter()

    class _Boom(Exception):
        pass

    with pytest.raises(_Boom):
        async with limiter.acquire():
            assert limiter.in_flight == 1
            raise _Boom("real failure inside the held slot")

    assert limiter.in_flight == 0


async def test_slot_released_when_caller_is_cancelled_while_holding_it() -> None:
    limiter = _limiter(max_concurrent=1)
    started = asyncio.Event()

    async def worker():
        async with limiter.acquire():
            started.set()
            await asyncio.sleep(10)  # would hang forever if not cancelled

    task = asyncio.create_task(worker())
    await started.wait()
    assert limiter.in_flight == 1

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # The slot must be free immediately after cancellation -- a cancelled
    # task must never hold a slot indefinitely.
    assert limiter.in_flight == 0
    async with limiter.acquire():
        assert limiter.in_flight == 1


async def test_waiter_cancelled_before_acquiring_never_holds_a_slot() -> None:
    limiter = _limiter(max_concurrent=1, max_queued=5, max_queue_wait_seconds=5.0)
    holder_entered = asyncio.Event()

    async def holder():
        async with limiter.acquire():
            holder_entered.set()
            await asyncio.sleep(10)

    holder_task = asyncio.create_task(holder())
    await holder_entered.wait()

    async def waiter():
        async with limiter.acquire():
            pass  # pragma: no cover -- cancelled before ever getting here

    waiter_task = asyncio.create_task(waiter())
    await asyncio.sleep(0.05)
    assert limiter.waiting == 1

    waiter_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter_task

    assert limiter.waiting == 0
    assert limiter.in_flight == 1  # still just the holder -- waiter never acquired

    holder_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holder_task
    assert limiter.in_flight == 0


def test_rejects_invalid_construction_args() -> None:
    with pytest.raises(ValueError):
        ConcurrencyLimiter(name="x", max_concurrent=0, max_queued=1, max_queue_wait_seconds=1.0)
    with pytest.raises(ValueError):
        ConcurrencyLimiter(name="x", max_concurrent=1, max_queued=-1, max_queue_wait_seconds=1.0)
    with pytest.raises(ValueError):
        ConcurrencyLimiter(name="x", max_concurrent=1, max_queued=1, max_queue_wait_seconds=0)
