import uuid

from app.db.session import AsyncSessionLocal
from app.services.ai.ingestion_service import process_slide_deck
from app.services.speaking.conversation_service import process_turn
from app.services.speaking.pipeline import process_speaking_submission


async def process_slide_deck_task(ctx: dict, deck_id: str) -> None:
    async with AsyncSessionLocal() as db:
        await process_slide_deck(db, deck_id=uuid.UUID(deck_id))


async def evaluate_speaking_submission_task(
    ctx: dict, submission_id: str, model_option_id: str | None = None, run_kind: str | None = None
) -> None:
    from app.services.speaking_review import hooks as review_hooks

    await review_hooks.processing_started(uuid.UUID(submission_id))
    try:
        async with AsyncSessionLocal() as db:
            await process_speaking_submission(
                db, submission_id=uuid.UUID(submission_id), model_option_id=model_option_id, run_kind=run_kind
            )
    finally:
        # Routes the stored outcome (success -> designated Teacher, failure -> recoverable failure state). Never raises; the one-minute sweep repeats it if this worker dies here.
        await review_hooks.processing_finished(uuid.UUID(submission_id))


async def speaking_review_sweep_task(ctx: dict) -> dict:
    """Speaking review: every minute, finish any step that an interruption left behind (idempotent)."""
    from app.services.speaking_review import hooks as review_hooks

    return await review_hooks.sweep()


async def verify_capture_task(ctx: dict, session_id: str, submission_id: str, audio_ms: int) -> dict:
    """D9 track: verify a server-timed live capture and write the append-only attestation. No attestation is written when the recogniser is unavailable (= not trusted)."""
    from app.services.capture.service import verify_capture

    async with AsyncSessionLocal() as db:
        return await verify_capture(db, session_id=uuid.UUID(session_id), submission_id=uuid.UUID(submission_id), audio_ms=audio_ms)


async def process_speaking_session_turn_task(ctx: dict, turn_id: str) -> None:
    """AI Speaking Partner, Phase 2 — one arq job per turn (decision 4's
    safe default), mirroring `evaluate_speaking_submission_task`'s exact
    shape above."""
    async with AsyncSessionLocal() as db:
        await process_turn(db, turn_id=uuid.UUID(turn_id))


async def training_audio_retention_task(ctx: dict) -> dict:
    """Master 4.2 (D1): daily 24-month retention of training audio. Does nothing unless the Training Data feature is enabled; the run is idempotent, writes
    append-only deletion records and never touches the immutable sample/consent history."""
    import logging

    from app.core.config import get_settings

    if not get_settings().training_data_api_enabled:
        return {"skipped": "training data feature disabled"}
    from app.services.training_data import retention_service

    async with AsyncSessionLocal() as db:
        result = await retention_service.run_expiry(db, dry_run=False)
    logging.getLogger("tlearn.training_retention").info("training audio retention run: %s", result)
    return result


async def recovery_sweep_task(ctx: dict) -> dict:
    """F-1 / F-2 / F-4 recovery pass. Registered as a cron job ONLY when one of the recovery flags is ON at worker start-up (see WorkerSettings); each part runs only under its own flag."""
    import logging

    from app.services.speaking.recovery import recovery_sweep

    async with AsyncSessionLocal() as db:
        result = await recovery_sweep(db)
    logging.getLogger("tlearn.recovery").info("recovery sweep: %s", result)
    return result
