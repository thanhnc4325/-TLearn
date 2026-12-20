"""Student Training Data (Source A): per-recording consent -> sample creation -> withdrawal (Master 4.2).

Rules enforced here AND by database triggers (migration q8m3i5k7f9h1):
  * consent belongs to ONE recording; the owner only; no blanket or retroactive consent (D9: only recordings made after the policy approval time);
  * consent can only be GRANTED under the currently APPROVED student policy (exact version + exact SHA-256 shown to the student), by an account attested as an adult (D6);
  * states: none (never answered) / declined (D11) / granted / withdrawn (final); a consent given under an older policy version is no longer effective (D8) and must be confirmed again;
  * withdrawal is always possible; declining never affects Speaking Practice or scoring;
  * the AI evaluation stored on the submission is copied as an immutable original, never replaced by a teacher's score.
"""

import asyncio
import hashlib
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    SpeakingSubmissionStatus,
    TrainingConsentStatus,
    TrainingSampleStatus,
    TrainingSourceType,
    TrainingTaskType,
)
from app.models.speaking import SpeakingSubmission
from app.models.training_data import TrainingConsent, TrainingDatasetMember, TrainingSample
from app.models.training_governance import SubmissionEvent
from app.models.user import User
from app.services.storage_service import StorageService
from app.services.training_data import policy_service as policies
from app.services.training_data import service as svc
from app.services.training_data.audio_store import UPLOADS_PREFIX
from app.services.training_data.domain import DomainError

RECORD_TYPE = svc.RECORD_TYPE
S = TrainingSampleStatus


async def _owned_submission(db: AsyncSession, user: User, submission_id: uuid.UUID) -> SpeakingSubmission:
    sub = await db.get(SpeakingSubmission, submission_id)
    if sub is None or sub.user_id != user.id:
        raise DomainError("not_found", "recording not found")  # same answer for 'missing' and 'not yours'
    return sub


async def _latest(db: AsyncSession, submission_id: uuid.UUID) -> TrainingConsent | None:
    return await db.scalar(select(TrainingConsent).where(
        TrainingConsent.source_record_type == RECORD_TYPE, TrainingConsent.source_record_id == submission_id)
        .order_by(TrainingConsent.seq.desc()).limit(1))


async def _released_versions(db: AsyncSession, sample_id: uuid.UUID | None) -> int:
    if sample_id is None:
        return 0
    return int(await db.scalar(select(func.count()).select_from(TrainingDatasetMember)
                               .where(TrainingDatasetMember.sample_id == sample_id)) or 0)


async def _processing(db: AsyncSession, sample: TrainingSample | None) -> dict:
    """What happened / is happening to this recording, in student terms (no internal ids or teacher data)."""
    if sample is None:
        return {"state": "not_shared", "in_released_datasets": 0}
    n = await _released_versions(db, sample.id)
    from app.services.training_data.claims import active_claim

    claimed = sample.status == S.PENDING_TEACHER_REVIEW and await active_claim(db, sample.id) is not None   # whether a teacher has it open (never WHO)
    state = {
        S.PENDING_TEACHER_REVIEW: "under_teacher_review" if claimed else "awaiting_review", S.NEEDS_CORRECTION: "awaiting_review",
        S.PENDING_ADMIN: "teacher_reviewed", S.APPROVED: "approved_for_training", S.REJECTED: "not_used",
        S.WITHDRAWN: "withdrawn_pending_dataset_replacement" if n else "withdrawn_removed",
        S.AUDIO_DELETED: "audio_deleted",
    }[sample.status]
    return {"state": state, "in_released_datasets": n}


async def history(db: AsyncSession, *, user: User, submission_id: uuid.UUID) -> list[dict]:
    """Every consent decision (granted / declined / withdrawn) of THIS recording (append-only), oldest first, with the policy version and text hash."""
    await _owned_submission(db, user, submission_id)
    rows = (await db.scalars(select(TrainingConsent).where(
        TrainingConsent.source_record_type == RECORD_TYPE, TrainingConsent.source_record_id == submission_id)
        .order_by(TrainingConsent.seq))).all()
    return [{"consent": r.status.value, "at": r.created_at, "policy_version": r.policy_version, "policy_sha256": r.policy_text_sha256} for r in rows]


async def list_recordings(db: AsyncSession, *, user: User, limit: int = 50, offset: int = 0) -> list[dict]:
    """The student's own completed recordings with their consent state (own data only)."""
    subs = (await db.scalars(select(SpeakingSubmission).where(
        SpeakingSubmission.user_id == user.id, SpeakingSubmission.status == SpeakingSubmissionStatus.COMPLETED)
        .order_by(SpeakingSubmission.submitted_at.desc()).limit(min(max(limit, 1), 100)).offset(max(offset, 0)))).all()
    out = []
    for sub in subs:
        st = await status(db, user=user, submission_id=sub.id)
        out.append({"submission_id": sub.id, "topic": sub.topic, "recorded_at": sub.submitted_at,
                    "eligible": st["eligible"], "consent": st["consent"], "consent_at": st["consent_at"],
                    "consent_effective": st["consent_effective"], "needs_reconfirmation": st["needs_reconfirmation"],
                    "can_consent": st["eligibility"]["can_consent"], "reasons": st["eligibility"]["reasons"],
                    "processing": st["processing"]})
    return out


async def _eligibility(db: AsyncSession, user: User, sub: SpeakingSubmission, policy, sample: TrainingSample | None) -> dict:
    """Why this recording can / cannot be offered right now (all conditions are ALSO enforced at grant time and by the database)."""
    reasons: list[str] = []
    if user.role.value != "student":
        reasons.append("not_a_student")
    if policy is None:
        reasons.append("policy_not_approved")
    if sub.status != SpeakingSubmissionStatus.COMPLETED or not sub.transcript_text:
        reasons.append("recording_not_ready")
    if await policies.adult_status(db, user.id) != "adult":
        reasons.append("adult_not_verified")
    # Master brief 2026-12-10 (part 1B): BOTH account consents must be effective before a recording is offered to the review queue; nothing is ever granted on the student's behalf
    from app.services import consent_service

    if not await consent_service.service_consent_effective(db, user.id):
        reasons.append("service_consent_not_effective")
    if not await consent_service.training_consent_effective(db, user.id):
        reasons.append("ai_training_consent_not_effective")
    captured_at = await policies.student_capture_time(db, sub.id)
    if captured_at is None:
        reasons.append("capture_time_untrusted")
    elif policy is not None and policy.approved_at is not None and captured_at < policy.approved_at:
        reasons.append("recorded_before_policy_approval")
    if sample is not None and sample.status == S.WITHDRAWN:
        reasons.append("already_withdrawn")
    if sample is not None and sample.status == S.AUDIO_DELETED:
        reasons.append("audio_deleted")
    return {"can_consent": not reasons, "reasons": reasons}


async def status(db: AsyncSession, *, user: User, submission_id: uuid.UUID) -> dict:
    sub = await _owned_submission(db, user, submission_id)
    latest = await _latest(db, submission_id)
    sample = await db.scalar(select(TrainingSample).where(
        TrainingSample.source_type == TrainingSourceType.STUDENT, TrainingSample.source_record_id == submission_id))
    policy = await policies.current_policy(db, "student")
    effective = await svc.effective_consent_granted(db, submission_id)
    consent = latest.status.value if latest else "none"
    return {
        "submission_id": sub.id,
        "processing": await _processing(db, sample),
        "eligible": sub.status == SpeakingSubmissionStatus.COMPLETED and bool(sub.transcript_text),
        "eligibility": await _eligibility(db, user, sub, policy, sample),
        "consent": consent,
        "consent_at": latest.created_at if latest else None,
        "consent_policy_version": latest.policy_version if latest else None,
        "consent_policy_sha256": latest.policy_text_sha256 if latest else None,
        "consent_effective": effective,
        # Round 14 (decisions A/C): this consent has ONE purpose, Teacher review of this recording; AI training is a separate, account-level consent shown here for information only
        "consent_purpose": "teacher_review",
        "ai_training_consent_effective": await _ai_training(db, user),
        # re-confirming cannot cure a missing adult attestation (D6): that case is reported in `eligibility.reasons` (adult_not_verified), not as a stale-version problem
        "needs_reconfirmation": consent == "granted" and not effective and await policies.adult_status(db, user.id) == "adult",
        "sample_status": sample.status.value if sample else None,
        "policy": ({"version": policy.version, "title": policy.title, "text": policy.body, "sha256": policy.text_sha256,
                    "approved_at": policy.approved_at, "approved_for_use": True}
                   if policy is not None else
                   {"version": None, "title": None, "text": None, "sha256": None, "approved_at": None, "approved_for_use": False}),
    }


async def _ai_training(db: AsyncSession, user: User) -> bool:
    from app.services import consent_service

    return await consent_service.training_consent_effective(db, user.id)


def _need_student(user: User) -> None:
    if user.role.value != "student":
        raise DomainError("forbidden", "only the student who made the recording can consent")


async def grant(db: AsyncSession, *, user: User, submission_id: uuid.UUID, acknowledged: bool,
                policy_version: str, policy_sha256: str) -> dict:
    _need_student(user)
    policy = await policies.current_policy(db, "student")
    if policy is None:
        raise DomainError("policy_not_approved", "the training-consent policy has not been approved for use yet")
    if policy_version != policy.version or (policy_sha256 or "").lower() != policy.text_sha256 or acknowledged is not True:
        raise DomainError("policy_mismatch", "consent must acknowledge the current policy version and its exact text hash explicitly")
    sub = await _owned_submission(db, user, submission_id)
    sample = await db.scalar(select(TrainingSample).where(
        TrainingSample.source_type == TrainingSourceType.STUDENT, TrainingSample.source_record_id == submission_id))
    if sample is not None and sample.status == S.WITHDRAWN:
        # withdrawal is final for that sample (history is immutable); it is never silently revived
        raise DomainError("already_withdrawn", "consent was withdrawn for this recording; it cannot be offered again")
    elig = await _eligibility(db, user, sub, policy, sample)
    if elig["reasons"]:
        code = {"adult_not_verified": "adult_not_verified", "recorded_before_policy_approval": "recorded_before_policy_approval",
                "capture_time_untrusted": "capture_time_untrusted", "audio_deleted": "audio_deleted"}.get(elig["reasons"][0], "not_eligible")
        raise DomainError(code, "this recording cannot be offered for training: " + ", ".join(elig["reasons"]))
    # ONE transaction, serialised with the automatic path (same advisory lock key): the consent row, the immutable sample and the audit event exist together or not at all, and a retry or a double click
    # can never create a second item. (Earlier the consent was committed first: a failure in between left a granted consent with no sample, and the "already effective" shortcut then never repaired it.)
    from app.services.training_data.auto_submission_service import sample_inputs

    await db.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"auto-submit:{submission_id}"})
    sample = await db.scalar(select(TrainingSample).where(TrainingSample.source_type == TrainingSourceType.STUDENT, TrainingSample.source_record_id == submission_id))
    effective = await svc.effective_consent_granted(db, submission_id)
    if effective and sample is not None:
        await db.commit()
        return await status(db, user=user, submission_id=submission_id)   # already effective and already routed: idempotent, no second row, no second sample
    inputs = await sample_inputs(db, sub, policy.version) if sample is None else None          # BEFORE the consent row: an optional-table fallback inside rolls back
    data = await asyncio.to_thread(StorageService().read_bytes, sub.audio_file_path) if sample is None else None
    consent_row = None if effective else await svc.record_consent(
        db, user=user, submission_id=submission_id, status=TrainingConsentStatus.GRANTED, policy_version=policy.version,
        policy_text_sha256=policy.text_sha256, owner_id=sub.user_id, commit=False)
    if sample is None:
        sample = await svc.create_sample(
            db, source_type=TrainingSourceType.STUDENT, task_type=TrainingTaskType.SPEAKING_SCORING,
            source_record_id=sub.id, owner_user_id=user.id, source_group=f"student:{user.id}", language="en",
            audio_ref=UPLOADS_PREFIX + sub.audio_file_path, audio_sha256=hashlib.sha256(data).hexdigest(),
            original_transcript=sub.transcript_text, original_transcript_words=sub.transcript_words,
            ai_evaluation=sub.evaluation, ai_model_snapshot=inputs["ai_model_snapshot"],
            context=inputs["context"], difficulty=inputs["difficulty"], commit=False)
        captured_at = await policies.student_capture_time(db, sub.id)
        db.add(SubmissionEvent(event_type="student_submitted", source_record_id=sub.id, sample_id=sample.id, actor_user_id=user.id, actor_kind="student", detail={
            "mode": "explicit_per_recording_consent", "consent_seq": consent_row.seq if consent_row is not None else None, "policy_version": policy.version,
            "policy_sha256": policy.text_sha256, "scoring_version": inputs["scoring_version"], "run": inputs["ai_model_snapshot"], "capture_basis": "trusted_capture_time",
            "captured_at": captured_at.isoformat() if captured_at is not None else None, "server_received_at": sub.submitted_at.isoformat()}))
    await db.commit()
    return await status(db, user=user, submission_id=submission_id)


async def decline(db: AsyncSession, *, user: User, submission_id: uuid.UUID) -> dict:
    """D11: an explicit, append-only "no thanks". Never touches Speaking Practice, scoring or history. Not allowed after a grant (use withdraw)."""
    _need_student(user)
    sub = await _owned_submission(db, user, submission_id)
    policy = await policies.current_policy(db, "student")
    if policy is None:
        raise DomainError("policy_not_approved", "the training-consent policy has not been approved for use yet")
    latest = await _latest(db, submission_id)
    if latest is not None and latest.status == TrainingConsentStatus.DECLINED:
        return await status(db, user=user, submission_id=submission_id)
    if latest is not None:
        raise DomainError("not_eligible", "consent was already given or withdrawn for this recording; use withdraw")
    await svc.record_consent(db, user=user, submission_id=submission_id, status=TrainingConsentStatus.DECLINED,
                             policy_version=policy.version, policy_text_sha256=policy.text_sha256, owner_id=sub.user_id)
    return await status(db, user=user, submission_id=submission_id)


async def withdraw(db: AsyncSession, *, user: User, submission_id: uuid.UUID) -> dict:
    """Always possible (also when the policy was revoked or superseded). Uses the version/hash of the consent being withdrawn."""
    _need_student(user)
    sub = await _owned_submission(db, user, submission_id)
    latest = await _latest(db, submission_id)
    if latest is None or latest.status in (TrainingConsentStatus.WITHDRAWN, TrainingConsentStatus.DECLINED):
        return await status(db, user=user, submission_id=submission_id)    # nothing to withdraw
    await svc.record_consent(db, user=user, submission_id=submission_id, status=TrainingConsentStatus.WITHDRAWN,
                             policy_version=latest.policy_version, policy_text_sha256=latest.policy_text_sha256, owner_id=sub.user_id)
    return await status(db, user=user, submission_id=submission_id)


__all__ = ["status", "grant", "decline", "withdraw", "history", "list_recordings", "TrainingConsentStatus"]
