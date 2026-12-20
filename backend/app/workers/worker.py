"""arq worker entrypoint — run with: arq app.workers.worker.WorkerSettings"""

import asyncio
import logging

from arq import cron

from app.core.config import get_settings
from app.db.session import engine
from app.db.superuser_guard import enforce_database_identity, wait_for_database
from app.services.ai import gpu_guard, model_warmup
from app.workers.pool import arq_redis_settings
from app.workers.tasks import (
    speaking_review_sweep_task,
    evaluate_speaking_submission_task,
    verify_capture_task,
    process_slide_deck_task,
    process_speaking_session_turn_task,
    recovery_sweep_task,
    training_audio_retention_task,
)

settings = get_settings()

# Local-AI provider audit (2026-10-28) finding: unlike main.py (the API
# process), this worker entrypoint never called logging.basicConfig() —
# the root logger stayed at Python's default WARNING level, so every
# tlearn.* INFO log (ai_usage, ollama_embedding_timing,
# ollama_retrieval_timing, ingestion detail) was silently dropped in
# `docker logs tlearn-worker`. Only WARNING/ERROR lines (e.g. an
# OllamaChatError timeout, or ingestion's logger.exception on failure)
# were ever visible there. Mirrors main.py's exact call so AI-provider-call
# evidence is actually auditable from worker logs, not just inferred from
# DB state.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("tlearn.worker")


async def on_startup(ctx: dict) -> None:
    # Day 5M (D4.2): the worker refuses to start with a PostgreSQL superuser database identity outside development (fail closed).
    await wait_for_database(engine, max_wait_seconds=settings.startup_db_wait_seconds, component="worker")  # R16-D07
    await enforce_database_identity(engine, environment=settings.environment, explicit=settings.environment_is_explicit, component="worker")
    # Load the scoring model in the background so the first student never pays the cold start; nothing waits for it and a failure is only logged.
    gpu_guard.activate()
    model_warmup.activate()
    ctx["model_warmup"] = asyncio.create_task(model_warmup.ensure_model_ready(timeout=model_warmup.STARTUP_TIMEOUT_SECONDS))
    # LOCAL-PRONUNCIATION-PROTOTYPE: pays the ~1.56GB model-loading cost
    # once at worker startup, outside any single submission's job_timeout
    # budget (Stage 1 measured a cold load of up to ~100s combined, which
    # would otherwise eat into the 300s per-job budget alongside Vosk+
    # Ollama) -- see SPEAKING_STAGE1_FEASIBILITY_REPORT.md section 3/7.
    # No-op entirely when the feature flag is off, and never crashes
    # worker startup if the heavy deps aren't installed in this image or
    # the model fails to load -- the per-submission stage in pipeline.py
    # already degrades gracefully (status="dependencies_unavailable"/
    # "error") if warmup here didn't succeed.
    if not settings.speech_pronunciation_enabled:
        return
    try:
        from app.services.speaking.pronunciation.factory import get_pronunciation_engine

        get_pronunciation_engine().warmup()
        logger.info("Pronunciation engine warmed up successfully at worker startup")
    except Exception:  # noqa: BLE001
        logger.exception(
            "Pronunciation engine warmup failed at worker startup -- the "
            "per-submission stage will attempt (and may fail) lazily instead"
        )


def build_cron_jobs() -> list:
    """The daily retention job, plus the recovery sweep ONLY when at least one recovery flag (SPEAKING_PROCESSING_REAPER_ENABLED / SPEAKING_RUN_REAPER_ENABLED / TRAINING_RECONCILIATION_ENABLED)
    is ON when the worker starts. With every flag OFF (the default) the cron list is exactly what it was before this change."""
    from app.core.config import get_settings

    s = get_settings()
    jobs = [cron(training_audio_retention_task, hour={3}, minute={17}, run_at_startup=False)]
    jobs.append(cron(speaking_review_sweep_task, second=20, run_at_startup=False))   # Speaking review: every minute; a no-op while routing is not enabled
    if s.speaking_processing_reaper_enabled or s.speaking_run_reaper_enabled or s.training_reconciliation_enabled:
        step = max(int(s.recovery_sweep_interval_minutes), 1)
        jobs.append(cron(recovery_sweep_task, minute=set(range(0, 60, step)), run_at_startup=False))
    return jobs


class WorkerSettings:
    functions = [
        process_slide_deck_task,
        evaluate_speaking_submission_task,
        verify_capture_task,
        process_speaking_session_turn_task,
        recovery_sweep_task,
        speaking_review_sweep_task,
    ]
    # Master 4.2 (D1): 24-month retention of training audio, once a day (no-op while the Training Data feature is off or nothing has expired)
    cron_jobs = build_cron_jobs()
    redis_settings = arq_redis_settings()
    on_startup = on_startup
    max_jobs = 5
    # R16-D09: arq's default heartbeat is hourly, so the Admin health page could show a dead worker as alive for up to
    # an hour. The key now refreshes every minute (and expires ~1 min after the worker stops).
    health_check_interval = 60
