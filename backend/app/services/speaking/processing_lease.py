"""Worker lease for a Speaking submission being processed (F-4). A tiny Redis key written when a worker starts a job; it EXPIRES BY ITSELF.

Why a lease and not just the age: the stuck-processing reaper must not fail a submission whose worker is genuinely busy (a long queue wait followed by a late start).
`LEASE_TTL_SECONDS` is deliberately a little longer than arq's default `job_timeout` (300 s, asserted in a test): a worker that is still alive can never hold a job longer than that,
so once the key is gone the job is over - finished, cancelled (the pipeline already marks FAILED on cancellation) or killed. Redis unavailable at write time is ignored (the reaper then
sees no lease, which is safe because it also requires the full 15-minute age); Redis unavailable at READ time makes the reaper skip (fail closed).
"""
import asyncio
import logging
import uuid

from app.core.rate_limit import get_redis

logger = logging.getLogger("tlearn.processing_lease")
ARQ_DEFAULT_JOB_TIMEOUT_SECONDS = 300
LEASE_TTL_SECONDS = ARQ_DEFAULT_JOB_TIMEOUT_SECONDS + 60


def lease_key(submission_id: uuid.UUID | str) -> str:
    return f"speaking:proc_lease:{submission_id}"


async def touch_lease(submission_id: uuid.UUID | str) -> None:
    try:
        await asyncio.wait_for(get_redis().set(lease_key(submission_id), "1", ex=LEASE_TTL_SECONDS), timeout=2)
    except Exception:  # noqa: BLE001 -- never let the lease break processing
        logger.warning("could not write the processing lease for %s", submission_id)


async def has_lease(submission_id: uuid.UUID | str) -> bool:
    """True if a worker lease exists. Raises when Redis cannot be read (the caller fails closed)."""
    return bool(await asyncio.wait_for(get_redis().exists(lease_key(submission_id)), timeout=2))
