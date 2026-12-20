"""Generic bounded-concurrency limiter with a bounded wait queue — built to
cap how many `OllamaChatProvider.generate_structured()` calls are in flight
against the single shared Ollama/GPU instance at once (AI Tutor chat +
Writing grading in the `api` process, Speaking evaluation in the `worker`
process — see `AI_PROVIDER_DEPENDENCY_AUDIT.md` §10/§11 for the measured
60s-timeout-under-concurrency investigation this exists to address).

Per-process only — NOT a distributed lock, NOT Redis-backed. Each Python
process that constructs one of these gets its own independent instance
with its own budget; the TOTAL concurrent load across multiple processes
is NOT bounded by this mechanism. Confirmed via `docker inspect` during
the §11 investigation: the `api` service runs `uvicorn ... --reload` with
no `--workers N` flag (exactly one process) and the `worker` service runs
exactly one `arq` process — so in this deployment there are exactly two
OS processes total that could call `OllamaChatProvider`, each independently
limited. If this is ever scaled to multiple `api`/`worker` replicas or
`uvicorn --workers N > 1`, this limiter's protection no longer holds
system-wide — a Redis-based distributed semaphore would be required, which
was deliberately NOT added here (not proven necessary yet, see §11 for the
explicit reasoning); revisit if real multi-process scaling is adopted.

Never used to fabricate or substitute a result — on overload, the caller
always sees a real, typed `ConcurrencyLimitExceededError`, never a fake
success.
"""

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator


class ConcurrencyLimitExceededError(RuntimeError):
    """Raised in exactly two cases, both "honest overload, fail fast or
    fail bounded" — never silently dropped and never retried internally:
    (1) the wait queue is already at `max_queued` when a new caller shows
    up (rejected immediately, no wait at all); (2) a caller waited in the
    queue for longer than `max_queue_wait_seconds` without acquiring a
    free slot (bounded wait, not an unbounded queue)."""


class ConcurrencyLimiter:
    """`max_concurrent` slots, a wait queue bounded at `max_queued`
    waiters, and a bounded max wait time per queued caller
    (`max_queue_wait_seconds`). `name` is only for error messages/logging.

    Safety guarantees (see `acquire()`): a slot is always released on
    success, on any exception raised by the caller's own work, and on
    cancellation of the caller's own work while holding the slot — a
    cancelled or failed task never holds a slot indefinitely. A caller
    that is cancelled *while still waiting* to acquire a slot never
    acquires one at all (nothing to release)."""

    def __init__(
        self, *, name: str, max_concurrent: int, max_queued: int, max_queue_wait_seconds: float
    ) -> None:
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be >= 1")
        if max_queued < 0:
            raise ValueError("max_queued must be >= 0")
        if max_queue_wait_seconds <= 0:
            raise ValueError("max_queue_wait_seconds must be > 0")
        self.name = name
        self.max_concurrent = max_concurrent
        self.max_queued = max_queued
        self.max_queue_wait_seconds = max_queue_wait_seconds
        self._semaphore = asyncio.Semaphore(max_concurrent)
        # Callers currently blocked trying to acquire `_semaphore` —
        # mutated only at synchronous points (no `await` between a check
        # and its matching increment/decrement), so this plain int is safe
        # under asyncio's single-threaded cooperative scheduling without a
        # separate lock.
        self._waiting_count = 0

    @property
    def in_flight(self) -> int:
        """Slots currently held. Reads `asyncio.Semaphore`'s private
        `_value` counter — there is no public API for this — observability
        only, never relied on for correctness (acquire()/release() above
        are the only correctness-critical paths)."""
        return self.max_concurrent - self._semaphore._value  # noqa: SLF001

    @property
    def waiting(self) -> int:
        return self._waiting_count

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[None]:
        acquired = False

        # Fast path: a free slot right now (the common, uncontended case)
        # is acquired directly, with no queue bookkeeping and no
        # `asyncio.wait_for`/timer machinery involved at all -- `max_queued`
        # must never reject a caller who doesn't actually need to wait,
        # including the `max_queued=0` ("never queue, only ever run
        # max_concurrent at once") configuration. `Semaphore.acquire()`
        # only actually suspends when `_value <= 0` (see its stdlib
        # implementation) -- when a slot is free, this line runs to
        # completion synchronously, so there is no `await` gap here for
        # another task to race into between the check and the acquire.
        # This also matters for callers that patch `time.monotonic()`
        # expecting an exact call count: `asyncio.wait_for` always touches
        # the event loop's clock once (to schedule its timeout callback)
        # even when it resolves instantly, which the slow path below still
        # does, but the fast path never needs to.
        if self._semaphore._value > 0:  # noqa: SLF001
            await self._semaphore.acquire()
            acquired = True
        else:
            if self._waiting_count >= self.max_queued:
                raise ConcurrencyLimitExceededError(
                    f"{self.name}: request queue is full ({self._waiting_count}/{self.max_queued} "
                    "already waiting) — rejecting immediately instead of queueing further."
                )
            self._waiting_count += 1
            try:
                try:
                    await asyncio.wait_for(
                        self._semaphore.acquire(), timeout=self.max_queue_wait_seconds
                    )
                    acquired = True
                except asyncio.TimeoutError as exc:
                    raise ConcurrencyLimitExceededError(
                        f"{self.name}: timed out after {self.max_queue_wait_seconds}s waiting "
                        f"for a free slot ({self.max_concurrent} max concurrent already in use)."
                    ) from exc
            finally:
                self._waiting_count -= 1

        try:
            yield
        finally:
            if acquired:
                self._semaphore.release()
