"""Automatic submission of a scored STUDENT recording to Teacher review (final integration round).

Called by the speaking pipeline AFTER the evaluation was committed (never before, never able to change the student's result). Everything is decided by the backend; nothing comes from the client.

A recording is offered ONLY when all of these hold (each failure is a stable reason code, stored as an append-only `auto_submission_excluded` event; no personal data in the detail):
  student account (owner)                    -> `not_a_student`           the submission is COMPLETED with a transcript and an evaluation
  standing participation effective           -> `not_consented` | `declined` | `withdrawn` | `policy_changed` (granted under an older policy/hash)
  account Service Processing consent effective -> `service_consent_not_effective`      (E2E 2026-12-09: both login consents of the student must be effective;
  account AI-Training consent effective        -> `ai_training_consent_not_effective`   nothing is ever granted on the student's behalf)
  approved student policy exists             -> `policy_not_approved`
  latest adult attestation is `adult`        -> `adult_not_verified`
  trusted capture time exists (D2)           -> `capture_time_untrusted`   (the server submission time is NOT proof of the recording time; none exists today, so nothing is submitted until a capture design is approved)
  recording made after the policy approval   -> `recorded_before_policy_approval`   (compared with the trusted capture time, never with `submitted_at`)
  this recording was not individually withdrawn / declined earlier -> `recording_consent_withdrawn`
  retention (24 months) still valid          -> `retention_expired`
  the audio file still exists                -> `audio_missing`
  not already submitted                      -> (silent no-op: `already_submitted`)
The whole unit (per-recording consent under the CURRENT approved policy, the immutable sample, the audit event) is ONE transaction guarded by a transaction-level advisory lock plus the unique constraints
(one sample per recording; one `auto_submitted` event per recording), so retries and concurrent workers can never create a second item.
OFF unless `settings.training_auto_submission_enabled`; degrades to a no-op on a database without the migrations.
"""

import asyncio
import hashlib
import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.enums import SpeakingSubmissionStatus, TrainingConsentStatus, TrainingSourceType, TrainingTaskType
from app.models.speaking import SpeakingSubmission
from app.models.speaking_content import SpeakingReferenceSentence
from app.models.training_data import TrainingConsent, TrainingSample
from app.models.training_governance import SubmissionEvent, TrainingParticipation
from app.models.user import User
from app.services.speaking.exact_scoring import RUBRIC_VERSION, scoring_version_of
from app.services.storage_service import StorageService
from app.services.training_data import participation_service as part
from app.services.training_data import policy_service as policies
from app.services.training_data import service as svc
from app.services.training_data.audio_store import UPLOADS_PREFIX
from app.services.training_data.retention_service import RETENTION_MONTHS, months_before

logger = logging.getLogger("tlearn.training_auto_submission")
CS = TrainingConsentStatus


async def _event(db: AsyncSession, event_type: str, *, record_id: uuid.UUID | None, sample_id: uuid.UUID | None = None, actor_id: uuid.UUID | None = None,
                 actor_kind: str = "system", detail: dict | None = None) -> None:
    db.add(SubmissionEvent(event_type=event_type, source_record_id=record_id, sample_id=sample_id, actor_user_id=actor_id, actor_kind=actor_kind, detail=detail or {}))


async def _exclude(db: AsyncSession, record_id: uuid.UUID, user_id: uuid.UUID, reason: str) -> dict:
    """Records the (safe, code-only) reason once per distinct reason: a scoring retry that is excluded for the same reason adds no second event."""
    last = await db.scalar(select(SubmissionEvent.detail["reason"].astext).where(
        SubmissionEvent.source_record_id == record_id, SubmissionEvent.event_type == "auto_submission_excluded").order_by(SubmissionEvent.id.desc()).limit(1))
    if last != reason:
        await _event(db, "auto_submission_excluded", record_id=record_id, actor_id=user_id, detail={"reason": reason})
    await db.commit()
    return {"outcome": "excluded", "reason": reason, "sample_id": None}


async def _run_row(db: AsyncSession, submission_id: uuid.UUID) -> dict | None:
    """The persisted run that produced the stored evaluation (only the model-selected path has one): ids and model identity, never the evaluation text."""
    try:
        row = (await db.execute(text(
            "select id::text, actual_model_ref, left(actual_model_digest, 64), prompt_profile, left(prompt_hash, 64) from speaking_evaluation_runs "
            "where submission_id = cast(:s as uuid) and run_kind = 'original' and status = 'completed' order by completed_at desc nulls last limit 1"), {"s": str(submission_id)})).first()
    except Exception:  # noqa: BLE001 -- the run table needs its own migration; absence is not an error
        await db.rollback()
        return None
    return None if row is None else {"run_id": row[0], "model_ref": row[1], "model_digest": row[2], "prompt_profile": row[3], "prompt_hash": row[4]}


async def sample_inputs(db: AsyncSession, sub: SpeakingSubmission, policy_version: str) -> dict:
    """What a Teacher needs next to the recording, built the SAME way whether the student's standing participation (auto submission) or an explicit per-recording consent put it in the queue:
    the reference answer (from the sentence, or the exact text the persisted word matching used), the scoring/rubric version and the persisted model run. Facts only; nothing here decides eligibility."""
    ref = await db.get(SpeakingReferenceSentence, sub.reference_sentence_id) if sub.reference_sentence_id is not None else None
    run = await _run_row(db, sub.id)
    version = scoring_version_of(sub.evaluation)
    context = {"topic": sub.topic, "scoring_version": version, "rubric_version": RUBRIC_VERSION, "policy_version": policy_version}
    if ref is not None:
        context.update({"reference_text": ref.sentence_text, "reference_sentence_id": str(ref.id), "cefr_level": ref.cefr_level})
    else:   # the sentence row may have been removed since: the persisted exact_match_v2 breakdown still carries the exact text the word matching used
        kept = (((sub.evaluation or {}).get("scoring") or {}).get("word_match") or {}).get("reference_text")
        if kept:
            context["reference_text"] = kept
    return {"context": context, "difficulty": ref.cefr_level if ref is not None else None, "ai_model_snapshot": run, "scoring_version": version}


async def standing_participation_permitted(db: AsyncSession) -> bool:
    """G-10: true only while the currently approved student policy has `permits_standing_participation`. Fail closed: false before migration
    k9h4f6a8c0d2 (the function does not exist) and false when no student policy is approved."""
    if not await db.scalar(text("select to_regprocedure('public.training_standing_participation_permitted()') is not null")):
        return False
    return bool(await db.scalar(text("select training_standing_participation_permitted()")))


async def submit_if_eligible(db: AsyncSession, submission_id: uuid.UUID) -> dict:
    """Idempotent. Returns {"outcome": "submitted" | "excluded" | "skipped", "reason": code | None, "sample_id": uuid | None}."""
    if not get_settings().training_auto_submission_enabled:
        return {"outcome": "skipped", "reason": "feature_off", "sample_id": None}
    if not await part.participation_ready(db):
        return {"outcome": "skipped", "reason": "schema_not_ready", "sample_id": None}
    sub = await db.get(SpeakingSubmission, submission_id)
    if sub is None or sub.status != SpeakingSubmissionStatus.COMPLETED or not sub.transcript_text or not sub.evaluation:
        return {"outcome": "skipped", "reason": "not_ready", "sample_id": None}          # a failed / unfinished scoring never becomes a training item
    user = await db.get(User, sub.user_id)
    if user is None or user.role.value != "student":
        return {"outcome": "skipped", "reason": "not_a_student", "sample_id": None}      # teacher self-scores never enter student training data
    # serialise concurrent workers / retries for THIS recording (released at commit / rollback)
    await db.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"auto-submit:{submission_id}"})
    existing = await db.scalar(select(TrainingSample.id).where(TrainingSample.source_type == TrainingSourceType.STUDENT, TrainingSample.source_record_id == submission_id,
                                                               TrainingSample.task_type == TrainingTaskType.SPEAKING_SCORING))
    if existing is not None:
        await db.commit()
        return {"outcome": "skipped", "reason": "already_submitted", "sample_id": existing}

    policy = await policies.current_policy(db, "student")
    if policy is None:
        return await _exclude(db, submission_id, user.id, "policy_not_approved")
    pr = await part.latest(db, user.id)
    if pr is None:
        return await _exclude(db, submission_id, user.id, "not_consented")
    if pr.status == CS.DECLINED:
        return await _exclude(db, submission_id, user.id, "declined")
    if pr.status == CS.WITHDRAWN:
        return await _exclude(db, submission_id, user.id, "withdrawn")
    if await policies.adult_status(db, user.id) != "adult":
        return await _exclude(db, submission_id, user.id, "adult_not_verified")
    if not await part.effective(db, user.id):
        return await _exclude(db, submission_id, user.id, "policy_changed")
    from app.services import consent_service

    if not await consent_service.service_consent_effective(db, user.id):
        return await _exclude(db, submission_id, user.id, "service_consent_not_effective")
    if not await consent_service.training_consent_effective(db, user.id):
        return await _exclude(db, submission_id, user.id, "ai_training_consent_not_effective")
    captured_at = await policies.student_capture_time(db, submission_id)      # D2: the server submission time is NOT proof of the recording time
    if captured_at is None:
        return await _exclude(db, submission_id, user.id, "capture_time_untrusted")
    if captured_at < policy.approved_at:
        return await _exclude(db, submission_id, user.id, "recorded_before_policy_approval")
    prior = await db.scalar(select(TrainingConsent).where(TrainingConsent.source_record_type == svc.RECORD_TYPE, TrainingConsent.source_record_id == submission_id)
                            .order_by(TrainingConsent.seq.desc()).limit(1))
    if prior is not None and prior.status in (CS.WITHDRAWN, CS.DECLINED):
        return await _exclude(db, submission_id, user.id, "recording_consent_withdrawn")      # the student's own per-recording choice always wins
    if sub.submitted_at < months_before(datetime.now(UTC), RETENTION_MONTHS):
        return await _exclude(db, submission_id, user.id, "retention_expired")
    already_consented = await svc.effective_consent_granted(db, submission_id)
    if not already_consented and not await standing_participation_permitted(db):
        # Final security remediation G-10: the feature flag alone can never make the system write a per-recording consent for the student.
        # Only an APPROVED student policy that explicitly allows standing participation (frozen in the policy row, migration k9h4f6a8c0d2) can.
        return await _exclude(db, submission_id, user.id, "standing_participation_not_permitted_by_policy")
    try:
        data = await asyncio.to_thread(StorageService().read_bytes, sub.audio_file_path)
    except Exception:  # noqa: BLE001
        return await _exclude(db, submission_id, user.id, "audio_missing")

    inputs = await sample_inputs(db, sub, policy.version)         # BEFORE the consent row: a missing optional table makes it roll back, which must not discard the consent
    run, version = inputs["ai_model_snapshot"], inputs["scoring_version"]
    consent_row = None
    if not already_consented:
        consent_row = await svc.record_consent(db, user=user, submission_id=submission_id, status=CS.GRANTED, policy_version=policy.version,
                                               policy_text_sha256=policy.text_sha256, owner_id=user.id, commit=False)
    sample = await svc.create_sample(
        db, source_type=TrainingSourceType.STUDENT, task_type=TrainingTaskType.SPEAKING_SCORING, source_record_id=sub.id, owner_user_id=user.id,
        source_group=f"student:{user.id}", language="en", audio_ref=UPLOADS_PREFIX + sub.audio_file_path, audio_sha256=hashlib.sha256(data).hexdigest(),
        original_transcript=sub.transcript_text, original_transcript_words=sub.transcript_words, ai_evaluation=sub.evaluation, ai_model_snapshot=run,
        context=inputs["context"], difficulty=inputs["difficulty"], commit=False)
    await _event(db, "auto_submitted", record_id=sub.id, sample_id=sample.id, actor_id=user.id, detail={
        "participation_seq": pr.seq, "consent_seq": consent_row.seq if consent_row is not None else (prior.seq if prior is not None else None),
        "policy_version": policy.version, "policy_sha256": policy.text_sha256, "scoring_version": version, "run": run,
        "capture_basis": "trusted_capture_time", "captured_at": captured_at.isoformat(), "server_received_at": sub.submitted_at.isoformat()})
    await db.commit()
    return {"outcome": "submitted", "reason": None, "sample_id": sample.id}


async def safe_submit(db: AsyncSession, submission_id: uuid.UUID) -> None:
    """The pipeline entry: never raises (a failure here must not touch the already-committed student result); a cancellation still propagates."""
    try:
        res = await submit_if_eligible(db, submission_id)
        logger.info("auto submission %s -> %s%s", submission_id, res["outcome"], f" ({res['reason']})" if res["reason"] else "")
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.exception("auto submission failed for %s (the scored result is unaffected)", submission_id)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass


__all__ = ["submit_if_eligible", "safe_submit", "sample_inputs", "TrainingParticipation"]
