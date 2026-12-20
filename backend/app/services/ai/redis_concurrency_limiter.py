"""Redis-backed distributed concurrency limiter — the system-wide successor
to `concurrency_limiter.py`'s in-memory `ConcurrencyLimiter`.

Why this exists (AI_PROVIDER_DEPENDENCY_AUDIT.md §12.1): the in-memory
limiter only ever bounded concurrency WITHIN one process. A real combined
load test (5 concurrent AI Tutor/Writing requests in the `api` process + 3
real Speaking submissions in the `worker` process, run at the same time
against the same GPU) proved this empirically — 2/3 Speaking submissions
hit the raw 60s Ollama HTTP timeout even though NEITHER process's own
limiter ever reported being full, because up to 8 real generate() calls
were running on the GPU at once. This module coordinates the SAME total
budget across every process that imports it, via Redis state instead of
process memory.

## Data model

Two Redis sorted sets per semaphore `name`:
- `ollama_sem:{name}:active`   — members are unique owner tokens currently
  holding a slot; score is the slot's lease expiry (epoch ms, server time).
- `ollama_sem:{name}:waiting`  — members are unique owner tokens currently
  queued for a slot; score is that waiting ticket's own expiry (epoch ms,
  server time) — this IS the caller's `max_queue_wait_seconds` budget,
  encoded as a score so it self-expires with no client-side deadline
  tracking needed at all (see `_promote` below).

All "now" and all expiry math happens INSIDE the Lua scripts via Redis's
own `TIME` command — never a client's local `time.time()`. This is
deliberate: client processes run in different containers, and comparing
one container's wall clock against another's score would be a real
clock-skew bug waiting to happen. Every expiry decision is made by the one
party everyone already agrees on: the Redis server itself.

## Atomicity

Every state transition that checks-then-mutates (reserve a slot, promote a
waiting ticket to active) is a single Lua script (`EVAL`/`EVALSHA`) — Redis
executes a script as one atomic unit, so two processes racing for the last
slot can never both believe they got it. Plain `ZREM` (release, abandon a
waiting ticket) is already atomic as a single Redis command and needs no
script. A member is never removed from the wrong owner's entry by
construction: `owner_token` is a fresh UUID per attempt, so `ZREM key
owner_token` can only ever remove that exact caller's own entry, never
anyone else's — there is no "compare-then-delete" race to get wrong here.

## Lease / renewal / process death

An active slot's lease defaults to `lease_seconds` (15s) — deliberately
much shorter than `DEFAULT_TIMEOUT_SECONDS` (60s, the real Ollama HTTP
call's own timeout) so a process that dies mid-request does not hold a
slot hostage for up to 60+ seconds; the slot self-expires (pruned by the
next `reserve`/`promote` call from ANY process) within `lease_seconds` of
the holder going silent. While a real Ollama call is genuinely still in
flight, a background task renews the lease every `renew_interval_seconds`
(5s, i.e. 1/3 of the lease) for as long as the `acquire()` context manager
body is still running — cancelled and awaited before release, in `finally`,
so it can never outlive the slot it renews. If a renewal attempt ever
reports the lease was already lost (e.g. an extreme GC pause longer than
`lease_seconds`), this logs a warning but does NOT abort the in-flight
HTTP call already in progress — killing a live, possibly-about-to-succeed
request over a renewal hiccup would destroy real work to fix a rare,
already-bounded edge case; the accepted trade-off is a brief, bounded
window where real concurrency could exceed `max_concurrent` by a small
margin, which is documented here rather than hidden.

## Fail-closed on Redis unavailability

If Redis cannot be reached at ANY point during acquisition (initial
reserve, waiting-ticket reserve, or a promote poll), this raises
`RedisSemaphoreUnavailableError` (a `ConcurrencyLimitExceededError`
subclass, so every existing call site that already handles that exception
— `ollama_chat_provider.py`'s own `except ConcurrencyLimitExceededError`
— handles this too, with no caller changes needed) and the real Ollama
call is NEVER made. This is a deliberate fail-closed design: an unverifiable
slot is treated the same as "no slot available," never as "assume it's
fine and call Ollama anyway" and never as a silent fallback to the old
in-memory limiter. A Redis failure during RELEASE (after the real work
already completed) is logged, not raised — the slot simply self-expires
via its lease TTL; failing an already-successful answer over best-effort
cleanup would be worse than a bounded, self-healing slot leak.
"""

import asyncio
import logging
import os
import socket
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.services.ai.concurrency_limiter import ConcurrencyLimitExceededError

logger = logging.getLogger("tlearn.ai_usage")

# Prunes `KEYS[1]` of expired members (score <= server now), then adds
# `ARGV[1]` with score = server_now + ARGV[2] IF the set has fewer than
# ARGV[3] members after pruning. Returns 1 on success, 0 if full. Reused
# for both the active-set reservation (ARGV[2]=lease_ms, ARGV[3]=
# max_concurrent) and the waiting-set reservation (ARGV[2]=queue_wait_ms,
# ARGV[3]=max_queued) -- structurally identical "reserve a slot in set X
# if under its own limit" operation either way.
_RESERVE_SCRIPT = """
local time_result = redis.call('TIME')
local now_ms = tonumber(time_result[1]) * 1000 + math.floor(tonumber(time_result[2]) / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now_ms)
local count = redis.call('ZCARD', KEYS[1])
if count < tonumber(ARGV[3]) then
  redis.call('ZADD', KEYS[1], now_ms + tonumber(ARGV[2]), ARGV[1])
  return 1
else
  return 0
end
"""

# Prunes BOTH sets of expired members, then: if our own waiting ticket no
# longer exists (it expired and was just pruned, or was never there), this
# IS the "timed out waiting" signal -- no client-side deadline math
# anywhere. Otherwise, promotes to active if there's room.
_PROMOTE_SCRIPT = """
local time_result = redis.call('TIME')
local now_ms = tonumber(time_result[1]) * 1000 + math.floor(tonumber(time_result[2]) / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now_ms)
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now_ms)
local ticket = redis.call('ZSCORE', KEYS[2], ARGV[1])
if not ticket then
  return -2
end
local count = redis.call('ZCARD', KEYS[1])
if count < tonumber(ARGV[2]) then
  redis.call('ZREM', KEYS[2], ARGV[1])
  redis.call('ZADD', KEYS[1], now_ms + tonumber(ARGV[3]), ARGV[1])
  return 1
else
  return 0
end
"""

# Extends ARGV[1]'s lease in KEYS[1] only if it's still actually there
# (never resurrects an already-expired/stolen slot). Returns 1 if renewed,
# 0 if the lease was already lost.
_RENEW_SCRIPT = """
local score = redis.call('ZSCORE', KEYS[1], ARGV[1])
if score then
  local time_result = redis.call('TIME')
  local now_ms = tonumber(time_result[1]) * 1000 + math.floor(tonumber(time_result[2]) / 1000)
  redis.call('ZADD', KEYS[1], now_ms + tonumber(ARGV[2]), ARGV[1])
  return 1
else
  return 0
end
"""


class RedisSemaphoreUnavailableError(ConcurrencyLimitExceededError):
    """Raised when Redis cannot be reached while trying to acquire a slot
    — fail closed (see module docstring). A subclass of
    `ConcurrencyLimitExceededError` so it is handled by every existing
    caller of the old in-memory limiter's exception without any changes
    there."""


def _make_owner_token() -> str:
    # Readable prefix purely for operational debugging (inspecting the
    # Redis sorted sets directly during an incident shows which
    # container/process holds which slot) -- uniqueness itself comes
    # entirely from the uuid4 suffix, so this never affects correctness.
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:12]}"


class RedisConcurrencyLimiter:
    """Drop-in replacement for `concurrency_limiter.ConcurrencyLimiter`'s
    `acquire()` interface, backed by Redis instead of an in-process
    `asyncio.Semaphore` — see module docstring for the full design."""

    def __init__(
        self,
        *,
        redis: Redis,
        name: str,
        max_concurrent: int,
        max_queued: int,
        max_queue_wait_seconds: float,
        lease_seconds: float,
        renew_interval_seconds: float,
        poll_interval_seconds: float,
    ) -> None:
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be >= 1")
        if max_queued < 0:
            raise ValueError("max_queued must be >= 0")
        if max_queue_wait_seconds <= 0:
            raise ValueError("max_queue_wait_seconds must be > 0")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be > 0")
        if renew_interval_seconds <= 0 or renew_interval_seconds >= lease_seconds:
            raise ValueError("renew_interval_seconds must be > 0 and < lease_seconds")
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be > 0")

        self.name = name
        self.max_concurrent = max_concurrent
        self.max_queued = max_queued
        self.max_queue_wait_seconds = max_queue_wait_seconds
        self.lease_seconds = lease_seconds
        self.renew_interval_seconds = renew_interval_seconds
        self.poll_interval_seconds = poll_interval_seconds

        self._redis = redis
        self._active_key = f"ollama_sem:{name}:active"
        self._waiting_key = f"ollama_sem:{name}:waiting"
        self._lease_ms = int(lease_seconds * 1000)
        self._queue_wait_ms = int(max_queue_wait_seconds * 1000)

        self._reserve = redis.register_script(_RESERVE_SCRIPT)
        self._promote = redis.register_script(_PROMOTE_SCRIPT)
        self._renew = redis.register_script(_RENEW_SCRIPT)

    async def get_in_flight_count(self) -> int:
        """Observability/test-only — not used on any production code path.
        Two round trips (prune, then count); approximate under concurrent
        mutation, fine for metrics, never relied on for correctness."""
        now_ms = int(time.time() * 1000)
        await self._redis.zremrangebyscore(self._active_key, "-inf", now_ms)
        return int(await self._redis.zcard(self._active_key))

    async def get_waiting_count(self) -> int:
        """Observability/test-only — see `get_in_flight_count`."""
        now_ms = int(time.time() * 1000)
        await self._redis.zremrangebyscore(self._waiting_key, "-inf", now_ms)
        return int(await self._redis.zcard(self._waiting_key))

    async def _renew_loop(self, owner_token: str) -> None:
        try:
            while True:
                await asyncio.sleep(self.renew_interval_seconds)
                try:
                    renewed = await self._renew(
                        keys=[self._active_key], args=[owner_token, self._lease_ms]
                    )
                except RedisError:
                    logger.warning(
                        "%s: lease renewal for %s failed to reach Redis -- continuing the "
                        "in-flight request regardless (never aborted over a renewal hiccup); "
                        "the slot may self-expire and be reused if this persists past %ss",
                        self.name, owner_token, self.lease_seconds,
                    )
                    continue
                if not renewed:
                    logger.warning(
                        "%s: lease for %s was already lost (expired before this renewal) -- "
                        "the in-flight request is NOT aborted; this is a bounded, documented "
                        "edge case (see module docstring), not a crash",
                        self.name, owner_token,
                    )
        except asyncio.CancelledError:
            pass

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[None]:
        owner_token = _make_owner_token()

        try:
            acquired = await self._reserve(
                keys=[self._active_key],
                args=[owner_token, self._lease_ms, self.max_concurrent],
            )
        except RedisError as exc:
            raise RedisSemaphoreUnavailableError(
                f"{self.name}: could not reach Redis to acquire a shared slot -- refusing to "
                "call Ollama without a confirmed slot (fail closed, no fallback to a local-"
                "only limiter)."
            ) from exc

        if not acquired:
            try:
                queued = await self._reserve(
                    keys=[self._waiting_key],
                    args=[owner_token, self._queue_wait_ms, self.max_queued],
                )
            except RedisError as exc:
                raise RedisSemaphoreUnavailableError(
                    f"{self.name}: could not reach Redis to join the wait queue -- refusing "
                    "to call Ollama without a confirmed slot (fail closed)."
                ) from exc
            if not queued:
                raise ConcurrencyLimitExceededError(
                    f"{self.name}: request queue is full (>= {self.max_queued} already "
                    "waiting across all processes) -- rejecting immediately instead of "
                    "queueing further."
                )

            promoted = False
            try:
                while True:
                    await asyncio.sleep(self.poll_interval_seconds)
                    try:
                        result = await self._promote(
                            keys=[self._active_key, self._waiting_key],
                            args=[owner_token, self.max_concurrent, self._lease_ms],
                        )
                    except RedisError as exc:
                        raise RedisSemaphoreUnavailableError(
                            f"{self.name}: could not reach Redis while waiting for a slot -- "
                            "refusing to call Ollama without a confirmed slot (fail closed)."
                        ) from exc
                    if result == 1:
                        promoted = True
                        break
                    if result == -2:
                        break  # our own waiting ticket expired -- timed out
            finally:
                if not promoted:
                    try:
                        await self._redis.zrem(self._waiting_key, owner_token)
                    except RedisError:
                        # Best-effort only -- if this also can't reach Redis, the
                        # ticket self-expires via its own score shortly anyway.
                        logger.warning(
                            "%s: failed to clean up abandoned waiting ticket %s -- it will "
                            "self-expire via its own TTL", self.name, owner_token,
                        )
            if not promoted:
                raise ConcurrencyLimitExceededError(
                    f"{self.name}: timed out after {self.max_queue_wait_seconds}s waiting for "
                    f"a free slot across all processes ({self.max_concurrent} max concurrent "
                    "already in use)."
                )

        renew_task = asyncio.create_task(self._renew_loop(owner_token))
        try:
            yield
        finally:
            renew_task.cancel()
            try:
                await renew_task
            except asyncio.CancelledError:
                pass
            try:
                await self._redis.zrem(self._active_key, owner_token)
            except RedisError:
                logger.warning(
                    "%s: failed to release slot %s -- it will self-expire via its lease TTL "
                    "(%ss), never held indefinitely", self.name, owner_token, self.lease_seconds,
                )
