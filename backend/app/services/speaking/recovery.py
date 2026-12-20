"""Operational recovery for work that a crashed / interrupted process left behind (final-acceptance round). NOTHING here runs automatically.

* `reap_abandoned_rescore_runs`  a Teacher re-score runs synchronously inside ONE API request. If that request is cut (client/proxy/process death) the run row stays
  `in_progress` and the unique in-flight index (submission, user) then refuses every further re-score of that submission by that teacher. The reaper marks such a run
  `failed` (error `abandoned_timeout:reaper`) once it is older than a CONSERVATIVE age, with a compare-and-set on the status. It never touches a `completed` / `failed` row
  (the database guard makes those immutable anyway), never a run of another kind (an `original` run belongs to a submission that would be left inconsistent), and a zombie
  handler that finishes later is refused by the guard instead of overwriting anything. Quota is NOT refunded by this function (documented limitation).
* `reap_stuck_processing_submissions` (F-4, owner decision) a submission left in PROCESSING by a worker that was KILLED (SIGKILL / OOM / power loss; an ordinary cancellation or timeout is already marked FAILED
  by the pipeline). After the owner-set timeout (15 min, hard floor in code) AND with no live worker lease, it becomes FAILED with the plain message below. NO quota refund (owner decision), no new
  attempt is created or enqueued by the system (the student submits again, which is a NEW submission/attempt; the old one is kept untouched), nothing the worker already stored is deleted, no COMPLETED
  row can be touched (compare-and-set on `status = 'processing'`; the pipeline's own final write takes the row lock first and discards itself if it lost the race). The recovery is recorded
  as an append-only FAILED run row (`abandoned_processing:reaper`, timestamp, correlation id) so it is traceable.
* `reconcile_auto_submissions`   a worker that died between "scored" and the automatic hand-over leaves a COMPLETED student recording that was never considered. The
  reconciliation feeds such recordings (within an explicit, capped look-back window - never a backfill of old data) to the SAME `submit_if_eligible`, which re-checks everything
  (flag, participation, withdrawal, adult, policy + hash, trusted capture time, retention, per-recording consent) and is idempotent. D9 stays fail-closed: while
  `training_student_capture_time()` returns NULL every candidate is merely EXCLUDED with a reason code.

Both: dry run by default (read-only, allowed without the flag); a real run needs its own flag (default OFF); batch-limited; every outcome is returned for the caller to log.
"""
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings

logger = logging.getLogger("tlearn.recovery")

STUCK_PROCESSING_FLOOR_SECONDS = 900      # the owner-decided 15 minutes; configuration may only make it LONGER
STUCK_PROCESSING_MESSAGE = "Bài nói chưa được xử lý thành công. Bạn có thể gửi lại bài nói để thử lại."
MIN_REAP_AGE_FLOOR_SECONDS = 600          # never reap anything younger than 10 minutes, whatever the configuration says
MAX_RECONCILE_LOOKBACK = timedelta(days=7)
REAPABLE_KINDS = ("teacher_rescore",)


class RecoveryDisabled(Exception):
    """A non-dry run was requested while its feature flag is OFF."""


async def reap_abandoned_rescore_runs(db: AsyncSession, *, min_age_seconds: int | None = None, limit: int = 50, dry_run: bool = True) -> dict:
    s = get_settings()
    age = max(int(min_age_seconds if min_age_seconds is not None else s.speaking_run_reaper_min_age_seconds), MIN_REAP_AGE_FLOOR_SECONDS)
    if not dry_run and not s.speaking_run_reaper_enabled:
        raise RecoveryDisabled("SPEAKING_RUN_REAPER_ENABLED is OFF: only the dry run is available")
    limit = min(max(int(limit), 1), 500)
    rows = (await db.execute(text(
        "select id, submission_id, created_at from speaking_evaluation_runs where run_kind = any(:kinds) and status = 'in_progress' "
        "and created_at < now() - make_interval(secs => :age) order by created_at limit :n " + ("" if dry_run else "for update skip locked")),
        {"kinds": list(REAPABLE_KINDS), "age": age, "n": limit})).all()
    out = {"dry_run": dry_run, "min_age_seconds": age, "candidates": len(rows), "reaped": 0, "skipped": 0, "run_ids": [str(r[0]) for r in rows]}
    if dry_run:
        await db.rollback()
        return out
    for rid, sid, created in rows:
        res = await db.execute(text(
            "update speaking_evaluation_runs set status = 'failed', error = 'abandoned_timeout:reaper', completed_at = now() where id = :id and status = 'in_progress'"), {"id": rid})
        if res.rowcount == 1:
            out["reaped"] += 1
            logger.warning("run reaper: run %s (submission %s, created %s) abandoned in_progress -> failed", rid, sid, created)
        else:
            out["skipped"] += 1
    await db.commit()
    return out


async def reconcile_auto_submissions(db: AsyncSession, *, since: datetime, limit: int = 50, dry_run: bool = True) -> dict:
    s = get_settings()
    now = datetime.now(UTC)
    if since.tzinfo is None:
        raise ValueError("`since` must be timezone-aware")
    if since < now - MAX_RECONCILE_LOOKBACK:
        raise ValueError(f"look-back is capped at {MAX_RECONCILE_LOOKBACK.days} days: reconciliation is not a backfill")
    if not dry_run and not s.training_reconciliation_enabled:
        raise RecoveryDisabled("TRAINING_RECONCILIATION_ENABLED is OFF: only the dry run is available")
    from app.models.enums import SpeakingSubmissionStatus, TrainingSourceType, UserRole
    from app.models.speaking import SpeakingSubmission
    from app.models.training_data import TrainingSample
    from app.models.training_governance import SubmissionEvent
    from app.models.user import User
    from app.services.training_data import participation_service as part
    from app.services.training_data.auto_submission_service import submit_if_eligible

    if not await part.participation_ready(db):
        return {"dry_run": dry_run, "skipped": "schema_not_ready", "candidates": 0}
    handled = select(SubmissionEvent.source_record_id).where(SubmissionEvent.event_type.in_(("auto_submitted", "auto_submission_excluded")), SubmissionEvent.source_record_id.is_not(None))
    sampled = select(TrainingSample.source_record_id).where(TrainingSample.source_type == TrainingSourceType.STUDENT)
    ids = (await db.scalars(
        select(SpeakingSubmission.id).join(User, User.id == SpeakingSubmission.user_id)
        .where(SpeakingSubmission.status == SpeakingSubmissionStatus.COMPLETED, SpeakingSubmission.transcript_text.is_not(None), SpeakingSubmission.evaluation.is_not(None),
               SpeakingSubmission.submitted_at >= since, User.role == UserRole.STUDENT,
               SpeakingSubmission.id.not_in(handled), SpeakingSubmission.id.not_in(sampled))
        .order_by(SpeakingSubmission.submitted_at).limit(min(max(int(limit), 1), 500)))).all()
    out = {"dry_run": dry_run, "candidates": len(ids), "outcomes": {}}
    if dry_run:
        return out
    for sid in ids:
        res = await submit_if_eligible(db, sid)          # the single, idempotent, fail-closed decision point: nothing is re-implemented here
        key = res["outcome"] + (f":{res['reason']}" if res.get("reason") else "")
        out["outcomes"][key] = out["outcomes"].get(key, 0) + 1
    return out


async def reap_stuck_processing_submissions(db: AsyncSession, *, timeout_seconds: int | None = None, limit: int = 50, dry_run: bool = True, lease_checker=None) -> dict:
    """See the module docstring (F-4). `lease_checker(submission_id) -> awaitable bool` defaults to the Redis worker lease; if it cannot be read the whole run is skipped (fail closed)."""
    import uuid as _uuid

    from app.services.speaking.processing_lease import has_lease

    s = get_settings()
    age = max(int(timeout_seconds if timeout_seconds is not None else s.speaking_processing_timeout_seconds), STUCK_PROCESSING_FLOOR_SECONDS)
    if not dry_run and not s.speaking_processing_reaper_enabled:
        raise RecoveryDisabled("SPEAKING_PROCESSING_REAPER_ENABLED is OFF: only the dry run is available")
    check = lease_checker or has_lease
    limit = min(max(int(limit), 1), 500)
    rows = (await db.execute(text(
        "select id, user_id, submitted_at from speaking_submissions where status = 'processing' and submitted_at < now() - make_interval(secs => :age) "
        "order by submitted_at limit :n " + ("" if dry_run else "for update skip locked")), {"age": age, "n": limit})).all()
    out = {"dry_run": dry_run, "timeout_seconds": age, "candidates": 0, "recovered": 0, "skipped_live_lease": 0, "skipped_lost_race": 0, "submission_ids": []}
    live: set = set()
    for sid, _uid, _at in rows:
        try:
            if await check(sid):
                live.add(sid)
        except Exception:  # noqa: BLE001 -- cannot prove the worker is gone: do nothing at all
            logger.warning("stuck-processing reaper: worker lease unreadable, run skipped (fail closed)")
            await db.rollback()
            return {**out, "skipped": "lease_unreadable"}
    cands = [r for r in rows if r[0] not in live]
    out["candidates"] = len(cands)
    out["skipped_live_lease"] = len(live)
    out["submission_ids"] = [str(r[0]) for r in cands]
    if dry_run:
        await db.rollback()
        return out
    for sid, uid, _at in cands:
        res = await db.execute(text(
            "update speaking_submissions set status = 'failed', processing_error = :m where id = :id and status = 'processing' and submitted_at < now() - make_interval(secs => :age)"),
            {"m": STUCK_PROCESSING_MESSAGE, "id": sid, "age": age})
        if res.rowcount != 1:
            out["skipped_lost_race"] += 1                          # the worker finished (or another reaper won) between the SELECT and the UPDATE
            continue
        await db.execute(text(
            "insert into speaking_evaluation_runs (id, submission_id, user_id, run_kind, correlation_id, status, error, quota_charged, quota_refunded, prompt_profile, completed_at) "
            "values (cast(:i as uuid), :s, :u, 'original', cast(:c as uuid), 'failed', 'abandoned_processing:reaper', true, false, 'legacy', now())"),
            {"i": str(_uuid.uuid4()), "s": sid, "u": uid, "c": str(_uuid.uuid4())})
        out["recovered"] += 1
        logger.warning("stuck-processing reaper: submission %s PROCESSING -> FAILED (no quota refund)", sid)
    await db.commit()
    return out


async def recovery_sweep(db: AsyncSession) -> dict:
    """One scheduled pass: every recovery whose OWN flag is ON runs for real; nothing else. Used by the optional worker cron (registered only when a flag is ON at worker start-up)."""
    s = get_settings()
    out: dict = {}
    if s.speaking_processing_reaper_enabled:
        out["processing"] = await reap_stuck_processing_submissions(db, dry_run=False)
    if s.speaking_run_reaper_enabled:
        out["rescore"] = await reap_abandoned_rescore_runs(db, dry_run=False)
    if s.training_reconciliation_enabled:
        hours = min(max(int(s.training_reconciliation_lookback_hours), 1), int(MAX_RECONCILE_LOOKBACK.total_seconds() // 3600) - 1)
        out["reconcile"] = await reconcile_auto_submissions(db, since=datetime.now(UTC) - timedelta(hours=hours), dry_run=False)
    return out
