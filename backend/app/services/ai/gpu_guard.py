"""Keeps AI work on the single GPU inside the Owner's temperature limits: soft warning 80 C, hard stop 83 C. The limits are constants on purpose: no setting or API can relax them.

  * one Speaking scoring at a time (`scoring_slot`); once the card has reached 80 C, even for a moment DURING a scoring, the next one waits until it has cooled to RESUME_C. (The sensor drops several
    degrees the second a generation ends, so looking only at the moment of the next start would miss it: measured.)
  * no GPU work without a reliable temperature (Owner decision 2026-12-17): EVERY request to Ollama is refused, because all of them run on the same card: Speaking, Speaking session and Writing scoring,
    the AI tutor, conversation replies, embeddings and the model warm-up. A Speaking scoring in the queue first waits LOST_SIGNAL_SECONDS for a reading; a request that is already running is cancelled
    when the readings stay away for RUNNING_LOST_SIGNAL_SECONDS.
  * at 83 C no request to Ollama is started and a running one is cancelled (closing the connection makes Ollama stop generating). The submission keeps its recording and can be scored again.

Measured reason: 82 C was reached by scoring ONE submission after another without a pause for four minutes, so limiting concurrency alone does not protect the card.

The containers cannot see the GPU, so a small read-only monitor on the host (`backend/scripts/gpu_temperature_monitor.py`) publishes the nvidia-smi temperature on 127.0.0.1. If the monitor is not running
the temperature is UNKNOWN: no AI request is sent, a recording is kept for a retry and the Admin overview says "unmonitored".

Active only in the worker and API processes (`activate()` at start-up): unit tests never contact the host."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import TypeVar

import httpx

from app.core.config import get_settings

logger = logging.getLogger("tlearn.gpu_guard")
T = TypeVar("T")

WARN_C = 80
STOP_C = 83
RESUME_C = 65                    # after a warning the next scoring starts here. Measured: 82 -> 71 C takes 3 s (only the sensor), 65 C about 15 s (the heat sink too); resuming at 75 C reached 83 C again
POLL_SECONDS = 1.0
LOST_SIGNAL_SECONDS = 20.0       # no reading at all: a scoring waits this long for the monitor (a restart of it takes a second or two) and is then refused
RUNNING_LOST_SIGNAL_SECONDS = 10.0   # no reading while a request is running: the 83 C stop could not work, so it is cancelled
PLAUSIBLE_C = range(1, 121)      # anything else is a broken sensor, not a temperature
START_BUDGET_SECONDS = 150.0     # queue + cooling together; with Vosk and the 60 s scoring this stays under arq's 300 s job limit

_active = False
_warned = False                  # the warning limit was reached since the card last cooled to RESUME_C (per process; Speaking is scored by the one worker process)
_last_unknown_log = 0.0
_queue = asyncio.Lock()           # first come, first served inside the worker: the Redis limiter alone picks a random waiter, so one submission could be overtaken until its budget ran out


class GpuPaused(RuntimeError):
    """No AI work on the GPU now. The submission keeps its recording and can be scored again."""


class GpuTooHot(GpuPaused):
    pass


class GpuUnmonitored(GpuPaused):
    """No reliable temperature: no AI request is started or continued without one."""


class ScoringBusy(GpuPaused):
    """No scoring could start within the budget (queue too long or card still hot). Nothing was charged or recorded."""


def pause_of(exc: BaseException | None) -> GpuPaused | None:
    """The GPU pause behind a failure, if that is what caused it."""
    while exc is not None:
        if isinstance(exc, GpuPaused):
            return exc
        exc = exc.__cause__
    return None


def activate() -> None:
    global _active
    _active = True


def is_active() -> bool:
    return _active


async def temperature() -> int | None:
    """Degrees C, or None when the monitor cannot be reached or has no fresh reading."""
    global _last_unknown_log
    for _ in range(2):           # one missed reading is not yet "unknown"
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                r = await client.get(get_settings().gpu_monitor_url)
                r.raise_for_status()
                value = r.json()["temperatureC"]
                if type(value) is int and value in PLAUSIBLE_C:
                    return value
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError):
            continue
    if time.monotonic() - _last_unknown_log > 60 or not _last_unknown_log:
        _last_unknown_log = time.monotonic()
        logger.warning("GPU temperature unknown: the host monitor does not answer or has no valid reading; no AI request is sent until it does")
    return None


def _observe(temp: int | None) -> None:
    """Remembers the soft warning and logs it once per heating period."""
    global _warned
    if temp is None:
        return
    if temp >= WARN_C and not _warned:
        _warned = True
        logger.warning("GPU temperature warning: %d C (warning %d C, hard stop %d C); the next scoring waits until the card has cooled to %d C", temp, WARN_C, STOP_C, RESUME_C)
    elif temp <= RESUME_C:
        _warned = False


def state_of(temp: int | None) -> str:
    return "unmonitored" if temp is None else "stopped" if temp >= STOP_C else "warning" if temp >= WARN_C else "ok"


async def check_before_request() -> None:
    """Every request to Ollama: refused at the hard stop and without a temperature, logged at the soft warning."""
    if not _active:
        return
    temp = await temperature()
    _observe(temp)
    if temp is None:
        logger.error("no reliable GPU temperature: the AI request is refused")
        raise GpuUnmonitored("no GPU temperature")
    if temp >= STOP_C:
        logger.error("GPU HARD STOP: %d C (limit %d C); the AI request is refused", temp, STOP_C)
        raise GpuTooHot(f"GPU at {temp} C")


async def check_running(last_reading: float) -> float:
    """One look at the sensor while a request runs; returns the time of the last reading. Raises at the hard stop, or when the readings have stayed away too long."""
    if not _active:
        return last_reading
    temp = await temperature()
    _observe(temp)
    now = time.monotonic()
    if temp is None:
        if now - last_reading >= RUNNING_LOST_SIGNAL_SECONDS:
            logger.error("no GPU temperature for %.0f s; the running AI request is cancelled", now - last_reading)
            raise GpuUnmonitored("GPU temperature lost while the request was running")
        return last_reading
    if temp >= STOP_C:
        logger.error("GPU HARD STOP: %d C (limit %d C); the running AI request is cancelled", temp, STOP_C)
        raise GpuTooHot(f"GPU at {temp} C")
    return now


async def guarded(call: Awaitable[T], last_reading: float | None = None) -> T:
    """Runs one Ollama request (or one step of a stream, with the time of the last reading before it) and cancels it if the card reaches the hard stop meanwhile or the sensor is lost."""
    if not _active:
        return await call
    task = asyncio.ensure_future(call)
    last_reading = time.monotonic() if last_reading is None else last_reading
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=POLL_SECONDS)
            if done:
                return task.result()
            try:
                last_reading = await check_running(last_reading)
            except GpuPaused:
                if task.done():          # finished while the sensor was being read: the answer exists, nothing is left to stop
                    return task.result()
                raise
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def wait_until_cool(deadline: float) -> None:
    """Returns only with a READING: any below the warning, or one at or below RESUME_C after a warning. Losing the sensor is not cooling down: without readings the scoring is refused."""
    temp = await temperature()
    _observe(temp)
    if temp is not None and not _warned:
        return
    logger.info("scoring waits: GPU at %s C (cooling to %d C, or waiting for the monitor)", temp, RESUME_C)
    started = last_reading = time.monotonic()
    while temp is None or _warned:
        now = time.monotonic()
        if temp is not None:
            last_reading = now
        elif now - last_reading >= LOST_SIGNAL_SECONDS:
            logger.error("no reliable GPU temperature for %.0f s; the scoring is refused", now - last_reading)
            raise GpuUnmonitored("no GPU temperature")
        if now >= deadline:
            raise ScoringBusy(f"GPU still at {temp} C")
        await asyncio.sleep(POLL_SECONDS)
        temp = await temperature()
        _observe(temp)
    logger.info("GPU at %s C after %.0f s; scoring starts", temp, time.monotonic() - started)


async def pause_between_attempts(budget: float = 30.0) -> None:
    """Before the one format retry of a scoring: two generations in a row would heat the card without a break."""
    if _active:
        await wait_until_cool(time.monotonic() + budget)


def _scoring_limiter(budget: float):  # noqa: ANN202
    from app.core.rate_limit import get_redis
    from app.services.ai.redis_concurrency_limiter import RedisConcurrencyLimiter

    s = get_settings()
    return RedisConcurrencyLimiter(redis=get_redis(), name=f"{s.ollama_redis_semaphore_name}:speaking_scoring", max_concurrent=1, max_queued=s.ollama_chat_max_queued, max_queue_wait_seconds=budget,
                                   lease_seconds=s.ollama_semaphore_lease_seconds, renew_interval_seconds=s.ollama_semaphore_renew_interval_seconds, poll_interval_seconds=s.ollama_semaphore_poll_interval_seconds)


@asynccontextmanager
async def scoring_slot(*, budget: float = START_BUDGET_SECONDS) -> AsyncIterator[None]:
    """One Speaking scoring at a time across every worker process, started only on a card that is KNOWN to be below the warning limit."""
    from app.services.ai.concurrency_limiter import ConcurrencyLimitExceededError

    if not _active:
        yield
        return
    deadline = time.monotonic() + budget
    try:
        await asyncio.wait_for(_queue.acquire(), timeout=budget)
    except TimeoutError as exc:
        raise ScoringBusy("the scoring queue did not move within the budget") from exc
    try:
        slot = _scoring_limiter(max(deadline - time.monotonic(), 0.01)).acquire()
        try:
            await slot.__aenter__()
        except ConcurrencyLimitExceededError as exc:
            raise ScoringBusy(str(exc)) from exc
        try:
            await wait_until_cool(deadline)
            yield
        finally:
            await slot.__aexit__(None, None, None)
    finally:
        _queue.release()
