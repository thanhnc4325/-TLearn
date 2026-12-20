"""Keeps the scoring model ready so that a COLD START is never paid inside the 60 s scoring budget.

Measured on DEV (docs/final_acceptance/final_demo/AI_SPEAKING_RELIABILITY_REPORT.md): the real scoring prompt needs 15-25 s on a loaded model, but loading the model takes 10-70 s and the very
first prompt after an Ollama update took 112 s more. The two timeouts of 2026-12-14 were that start-up cost, not the scoring. So the scoring timeout stays as it is and the start-up cost is
paid separately, before the scoring request.

Active ONLY in the worker process (`activate()` is called by its start-up hook): the API and the unit tests never contact Ollama through this module. Every function here is best effort: if
the model cannot be prepared the caller simply continues and the scoring call itself reports the honest failure.
"""
from __future__ import annotations

import asyncio
import logging
import time

import httpx

from app.core.config import get_settings
from app.services.ai import gpu_guard

logger = logging.getLogger("tlearn.model_warmup")

STARTUP_TIMEOUT_SECONDS = 600.0      # background task: may outlive one very slow first start
PER_JOB_TIMEOUT_SECONDS = 150.0      # inside one job: 150 + Vosk + scoring (60 s) + one bounded retry stays under arq's 300 s job limit

_active = False
_lock: asyncio.Lock | None = None


def activate() -> None:
    global _active
    _active = True


def is_active() -> bool:
    return _active


def _get_lock() -> asyncio.Lock:
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


async def loaded_models(*, timeout: float = 3.0) -> list[str] | None:
    """Names of the models Ollama currently holds in memory; None when Ollama cannot be reached."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(f"{get_settings().ollama_chat_base_url.rstrip('/')}/api/ps")
            r.raise_for_status()
            return [str(m.get("model") or m.get("name")) for m in r.json().get("models", [])]
    except (httpx.HTTPError, ValueError):
        return None


async def _warm(model: str, timeout: float) -> bool:
    s = get_settings()
    started = time.monotonic()
    async with _get_lock():                                 # jobs that arrive during one warm-up wait for it instead of starting a second one
        loaded = await loaded_models()
        if loaded is not None and model in loaded:
            return True
        await gpu_guard.check_before_request()
        # One generated token: loads the weights AND runs the first prompt evaluation (where the one-time GPU start-up cost was measured).
        payload = {"model": model, "prompt": "Hello", "stream": False, "think": False, "keep_alive": s.ollama_chat_keep_alive or "5m", "options": {"num_predict": 1}}
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await gpu_guard.guarded(client.post(f"{s.ollama_chat_base_url.rstrip('/')}/api/generate", json=payload))
            r.raise_for_status()
    logger.info("model warm-up finished model=%s seconds=%.1f", model, time.monotonic() - started)
    return True


async def ensure_model_ready(*, timeout: float = PER_JOB_TIMEOUT_SECONDS) -> bool:
    """Called before a scoring request. Costs one fast GET when the model is already loaded."""
    if not _active:
        return False
    model = get_settings().ollama_chat_model
    try:
        return await asyncio.wait_for(_warm(model, timeout), timeout=timeout)
    except (TimeoutError, httpx.HTTPError, ValueError, gpu_guard.GpuPaused) as exc:
        logger.warning("model warm-up failed model=%s error=%s: the scoring request will report its own result", model, type(exc).__name__)
        return False
