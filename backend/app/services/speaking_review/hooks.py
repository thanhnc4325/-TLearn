"""The only points where the existing Speaking code touches the review stage. Each one is isolated: whatever goes wrong here is logged and repaired by the one-minute sweep, and can never change or
fail the Student's own submission."""
from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import AsyncSessionLocal
from app.services.speaking_review import service

logger = logging.getLogger("tlearn.speaking_review")


async def enrol_in_transaction(db: AsyncSession, *, submission_id: uuid.UUID, student_id: uuid.UUID, model_option_id: str | None) -> None:
    """Same transaction as the new submission (a savepoint isolates a failure)."""
    try:
        async with db.begin_nested():
            if await service.is_enabled(db):
                await service.enrol(db, submission_id=submission_id, student_id=student_id, model_option_id=model_option_id)
    except Exception:  # noqa: BLE001
        logger.exception("review enrolment failed for submission %s (the sweep will repeat it)", submission_id)


async def processing_started(submission_id: uuid.UUID) -> None:
    try:
        async with AsyncSessionLocal() as db:
            if await service.current_config(db) is not None:
                await service.mark_processing(db, submission_id)
    except Exception:  # noqa: BLE001
        logger.exception("review: could not record the start of processing for %s", submission_id)


async def processing_finished(submission_id: uuid.UUID) -> None:
    try:
        async with AsyncSessionLocal() as db:
            if await service.current_config(db) is not None:
                await service.advance(db, submission_id)
    except Exception:  # noqa: BLE001
        logger.exception("review: could not route submission %s (the sweep will repeat it)", submission_id)


async def sweep() -> dict:
    async with AsyncSessionLocal() as db:
        return await service.sweep(db)
