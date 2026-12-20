"""Retention and erasure of training audio (Master 4.2, owner decision D1/D2).

* D1: training recordings are kept for at most 24 months from the RECORDING time (student: the speaking submission's `submitted_at`; teacher: the sample's creation time).
* After expiry (or on an Admin erasure request) the audio file is really removed from disk, the removal is verified, an append-only `training_audio_deletions` row records the attempt/outcome, the sample
  becomes `audio_deleted` (never touched if it was REJECTED: its audio is still removed), an active claim stays as history but grants no access (`can_access_sample` refuses audio_deleted samples) and the sample can no longer be reviewed or added to a dataset. Locked dataset versions
  that contain such a sample are NOT modified; they are reported by `version_blockers` and must be replaced (D3).
* Idempotent (a sample whose audio is already `deleted`/`missing` is skipped), failure-safe (a failed removal is recorded and retried by the next run; nothing else changes) and non-destructive for
  everything that must be kept: the immutable sample row, transcript, labels, consent history and audit rows stay.
* Only files that a training sample's `audio_ref` points to are ever removed, through `resolve_audio_path` (root-confined).
"""

import calendar
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import TrainingSampleStatus, TrainingSourceType
from app.models.speaking import SpeakingSubmission
from app.models.training_data import TrainingSample
from app.models.training_governance import AudioDeletion
from app.models.user import User
from pathlib import Path

from app.services.training_data.audio_store import UPLOADS_PREFIX, training_root, uploads_root
from app.services.training_data.domain import DomainError
from app.services.training_data.policy_service import governance_ready

RETENTION_MONTHS = 24
S = TrainingSampleStatus
_TO_DELETED_FROM = (S.PENDING_TEACHER_REVIEW, S.PENDING_ADMIN, S.NEEDS_CORRECTION, S.APPROVED, S.WITHDRAWN)


def months_before(now: datetime, months: int) -> datetime:
    y, m = divmod(now.year * 12 + (now.month - 1) - months, 12)
    m += 1
    return now.replace(year=y, month=m, day=min(now.day, calendar.monthrange(y, m)[1]))


def _confined_path(audio_ref: str) -> Path:
    """Like `audio_store.resolve_audio_path` (same roots, same confinement) but WITHOUT requiring the file to exist: an already-missing file is outcome `missing`, not an error."""
    if not audio_ref or "\x00" in audio_ref:
        raise DomainError("not_found", "audio reference is invalid")
    root, rel = (uploads_root(), audio_ref[len(UPLOADS_PREFIX):]) if audio_ref.startswith(UPLOADS_PREFIX) else (training_root(), audio_ref)
    root = root.resolve()
    path = (root / rel).resolve()
    if path != root and root not in path.parents:
        raise DomainError("not_found", "audio reference escapes its root")
    return path


async def _already_removed(db: AsyncSession, sample_id: uuid.UUID) -> bool:
    return bool(await db.scalar(select(AudioDeletion.id).where(AudioDeletion.sample_id == sample_id, AudioDeletion.outcome.in_(("deleted", "missing"))).limit(1)))


async def expired_samples(db: AsyncSession, *, now: datetime | None = None, limit: int = 500) -> list[TrainingSample]:
    """Samples whose recording is older than 24 months and whose audio has not yet been removed."""
    if not await governance_ready(db):
        return []
    cutoff = months_before(now or datetime.now(UTC), RETENTION_MONTHS)
    done = select(AudioDeletion.sample_id).where(AudioDeletion.outcome.in_(("deleted", "missing")))
    student = (await db.scalars(
        select(TrainingSample).join(SpeakingSubmission, SpeakingSubmission.id == TrainingSample.source_record_id)
        .where(TrainingSample.source_type == TrainingSourceType.STUDENT, SpeakingSubmission.submitted_at < cutoff, TrainingSample.id.not_in(done))
        .order_by(SpeakingSubmission.submitted_at).limit(limit))).all()
    teacher = (await db.scalars(
        select(TrainingSample).where(TrainingSample.source_type == TrainingSourceType.TEACHER, TrainingSample.created_at < cutoff, TrainingSample.id.not_in(done))
        .order_by(TrainingSample.created_at).limit(limit))).all()
    return list(student) + list(teacher)


async def remove_sample_audio(db: AsyncSession, sample: TrainingSample, *, reason: str, actor_id: uuid.UUID | None = None) -> dict:
    """Remove the audio file of ONE sample, verify, record. Idempotent."""
    if reason not in ("retention", "erasure_request"):
        raise DomainError("fields_required", "reason must be retention or erasure_request")
    if not await governance_ready(db):
        raise DomainError("schema_not_ready", "the consent-governance migration (q8m3i5k7f9h1) has not been applied to this database")
    if await _already_removed(db, sample.id):
        return {"sample_id": str(sample.id), "outcome": "already_removed"}
    outcome, detail = "deleted", None
    try:
        path = _confined_path(sample.audio_ref)
        existed = path.is_file()
        if existed:
            path.unlink()
        if path.exists():
            raise OSError("file still present after unlink")
        outcome = "deleted" if existed else "missing"
    except (OSError, DomainError) as exc:
        outcome, detail = "failed", f"{type(exc).__name__}: {exc}"[:500]
    db.add(AudioDeletion(sample_id=sample.id, audio_ref=sample.audio_ref, audio_sha256=sample.audio_sha256, reason=reason, outcome=outcome, detail=detail, actor_user_id=actor_id))
    if outcome != "failed":
        if sample.status in _TO_DELETED_FROM:
            sample.status = S.AUDIO_DELETED
    await db.commit()
    return {"sample_id": str(sample.id), "outcome": outcome, "detail": detail}


async def run_expiry(db: AsyncSession, *, now: datetime | None = None, dry_run: bool = False, limit: int = 500) -> dict:
    """The scheduled job (arq cron in the worker, or an Admin call). `dry_run` reports without touching anything."""
    cands = await expired_samples(db, now=now, limit=limit)
    if dry_run:
        return {"dry_run": True, "retention_months": RETENTION_MONTHS, "candidates": [str(s.id) for s in cands], "removed": 0}
    results = [await remove_sample_audio(db, s, reason="retention") for s in cands]
    counts: dict[str, int] = {}
    for r in results:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    return {"dry_run": False, "retention_months": RETENTION_MONTHS, "candidates": len(cands), "outcomes": counts}


async def erase_sample(db: AsyncSession, *, admin: User, sample_id: uuid.UUID, reason: str) -> dict:
    """D2: an Admin executes a verified erasure request for ONE sample (the request itself arrives through the owner-approved channel, not through this system)."""
    if admin.role.value != "admin":
        raise DomainError("admin_required", "requires role admin")
    if not (reason or "").strip():
        raise DomainError("reason_required", "a reason (reference of the erasure request) is required")
    sample = await db.get(TrainingSample, sample_id)
    if sample is None:
        raise DomainError("not_found", "sample not found")
    return await remove_sample_audio(db, sample, reason="erasure_request", actor_id=admin.id)


async def deletion_history(db: AsyncSession, sample_id: uuid.UUID) -> list[dict]:
    if not await governance_ready(db):
        return []
    rows = (await db.scalars(select(AudioDeletion).where(AudioDeletion.sample_id == sample_id).order_by(AudioDeletion.id))).all()
    return [{"at": r.created_at, "reason": r.reason, "outcome": r.outcome, "detail": r.detail, "actor_user_id": str(r.actor_user_id) if r.actor_user_id else None} for r in rows]
