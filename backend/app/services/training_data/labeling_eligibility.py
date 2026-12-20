"""Consent & labeling workflow (2026-12-14): WHY a Student Speaking submission is (or is not) a labeling candidate. READ-ONLY.

This module decides nothing and writes nothing. The two paths that can create a candidate keep their own fail-closed checks:
  * automatic  -> `auto_submission_service.submit_if_eligible` (feature flag + G-10 policy lock + standing participation)
  * per recording -> `student_consent_service.grant` (the Student consents to ONE recording on the "Chương trình cải thiện AI" page)
It re-evaluates the same facts and reports EVERY failing condition (not only the first) with stable reason codes, so an Owner/Admin can see why
a consented Student's recording did not reach the Teacher queue. Admin-only (RBAC in the API layer); no audio, transcript or evaluation text is returned.

Reason codes (owner directive names first; `category` says who can change it):
  student      STUDENT_AI_TRAINING_CONSENT_MISSING   no participation decision and no per-recording consent
               STUDENT_AI_TRAINING_CONSENT_DECLINED  the Student chose "Tôi không tham gia lúc này"
               STUDENT_CONSENT_WITHDRAWN             participation withdrawn, or this recording's own consent withdrawn / declined
               CONSENT_VERSION_NOT_ACCEPTED          granted under a policy text that is no longer the approved one (RECONSENT_REQUIRED)
               LOGIN_SERVICE_CONSENT_NOT_EFFECTIVE   the Student's own login consent (service processing) is not effective
               LOGIN_AI_TRAINING_CONSENT_NOT_EFFECTIVE  the Student's own login consent (AI training) is not effective
  submission   SUBMISSION_NOT_FOUND / NOT_A_STUDENT_SUBMISSION
               SUBMISSION_NOT_COMPLETED              not COMPLETED, or no transcript / evaluation
               AUDIO_UNAVAILABLE                     the audio file is missing from storage
               LEGACY_SCORING_NOT_ELIGIBLE           recorded before the CURRENT student policy was approved (legacy-era data is never included retroactively)
               CAPTURE_TIME_UNTRUSTED                no trusted capture timestamp (owner decision D2)
               DUPLICATE_SUBMISSION                  a training sample already exists for this recording (it is already a candidate; no second one)
               RETENTION_POLICY_BLOCKED              older than the retention period
  governance   POLICY_NOT_APPROVED                   no APPROVED student policy (a draft text never opens collection - legal gate G-03 / D-26)
               ADULT_NOT_VERIFIED                    no Admin adult attestation (D-14)
               SCHEMA_NOT_READY                      the governance / participation migrations are missing
  system       AUTO_SUBMISSION_DISABLED              automatic path: the feature flag is OFF (owner decision D-25)
               STANDING_PARTICIPATION_NOT_PERMITTED  automatic path: the approved policy does not permit standing participation (G-10)
The two `system` codes block only the AUTOMATIC path; the Student can still consent to the recording individually.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.enums import SpeakingSubmissionStatus, TrainingConsentStatus, TrainingSourceType, UserRole
from app.models.speaking import SpeakingSubmission
from app.models.training_data import TrainingConsent, TrainingSample
from app.models.user import User
from app.services.speaking.exact_scoring import scoring_version_of
from app.services.training_data import consent_states as cst
from app.services.training_data import participation_service as part
from app.services.training_data import policy_service as policies
from app.services.training_data import service as svc
from app.services.training_data.domain import DomainError
from app.services.training_data.retention_service import RETENTION_MONTHS, months_before

CS = TrainingConsentStatus

CATEGORY = {
    "STUDENT_AI_TRAINING_CONSENT_MISSING": "student", "STUDENT_AI_TRAINING_CONSENT_DECLINED": "student", "STUDENT_CONSENT_WITHDRAWN": "student",
    "CONSENT_VERSION_NOT_ACCEPTED": "student", "LOGIN_SERVICE_CONSENT_NOT_EFFECTIVE": "student", "LOGIN_AI_TRAINING_CONSENT_NOT_EFFECTIVE": "student",
    "SUBMISSION_NOT_FOUND": "submission", "NOT_A_STUDENT_SUBMISSION": "submission", "SUBMISSION_NOT_COMPLETED": "submission", "AUDIO_UNAVAILABLE": "submission",
    "LEGACY_SCORING_NOT_ELIGIBLE": "submission", "CAPTURE_TIME_UNTRUSTED": "submission", "DUPLICATE_SUBMISSION": "submission", "RETENTION_POLICY_BLOCKED": "submission",
    "POLICY_NOT_APPROVED": "governance", "ADULT_NOT_VERIFIED": "governance", "SCHEMA_NOT_READY": "governance",
    "AUTO_SUBMISSION_DISABLED": "system", "STANDING_PARTICIPATION_NOT_PERMITTED": "system",
}
SYSTEM_ONLY = ("AUTO_SUBMISSION_DISABLED", "STANDING_PARTICIPATION_NOT_PERMITTED")

# auto_submission_service reason (first failing check) -> the code reported here. Kept next to the codes so a new auto reason fails the unit test.
AUTO_REASON_TO_CODE = {
    "feature_off": "AUTO_SUBMISSION_DISABLED", "schema_not_ready": "SCHEMA_NOT_READY", "not_ready": "SUBMISSION_NOT_COMPLETED", "not_a_student": "NOT_A_STUDENT_SUBMISSION",
    "already_submitted": "DUPLICATE_SUBMISSION", "policy_not_approved": "POLICY_NOT_APPROVED", "not_consented": "STUDENT_AI_TRAINING_CONSENT_MISSING",
    "declined": "STUDENT_AI_TRAINING_CONSENT_DECLINED", "withdrawn": "STUDENT_CONSENT_WITHDRAWN", "adult_not_verified": "ADULT_NOT_VERIFIED",
    "policy_changed": "CONSENT_VERSION_NOT_ACCEPTED", "service_consent_not_effective": "LOGIN_SERVICE_CONSENT_NOT_EFFECTIVE",
    "ai_training_consent_not_effective": "LOGIN_AI_TRAINING_CONSENT_NOT_EFFECTIVE", "capture_time_untrusted": "CAPTURE_TIME_UNTRUSTED",
    "recorded_before_policy_approval": "LEGACY_SCORING_NOT_ELIGIBLE", "recording_consent_withdrawn": "STUDENT_CONSENT_WITHDRAWN",
    "retention_expired": "RETENTION_POLICY_BLOCKED", "standing_participation_not_permitted_by_policy": "STANDING_PARTICIPATION_NOT_PERMITTED",
    "audio_missing": "AUDIO_UNAVAILABLE",
}


def _admin(user: User) -> None:
    if user.role.value != "admin":
        raise DomainError("forbidden", "requires role admin")


async def _run_exists(db: AsyncSession, submission_id: uuid.UUID) -> bool | None:
    """A completed `original` evaluation run (model provenance) exists. None = the run table is missing in this database."""
    if not await db.scalar(text("select to_regclass('speaking_evaluation_runs') is not null")):
        return None
    return bool(await db.scalar(text("select exists (select 1 from speaking_evaluation_runs where submission_id = cast(:s as uuid) "
                                     "and run_kind = 'original' and status = 'completed')"), {"s": str(submission_id)}))


async def evaluate(db: AsyncSession, submission_id: uuid.UUID) -> dict:
    """Every failing condition for ONE submission. Pure read; never writes, never commits."""
    from app.services import consent_service
    from app.services.storage_service import StorageService
    from app.services.training_data import auto_submission_service as auto

    reasons: list[str] = []
    sub = await db.get(SpeakingSubmission, submission_id)
    if sub is None:
        return _result(submission_id, ["SUBMISSION_NOT_FOUND"], facts={})
    owner = await db.get(User, sub.user_id) if sub.user_id is not None else None
    if owner is None or owner.role.value != "student":
        return _result(submission_id, ["NOT_A_STUDENT_SUBMISSION"], facts={})
    facts: dict = {"submission_status": sub.status.value if hasattr(sub.status, "value") else str(sub.status),
                   "scoring_version": scoring_version_of(sub.evaluation) if sub.evaluation else None,
                   "has_model_run": await _run_exists(db, sub.id)}

    # submission facts
    if sub.status != SpeakingSubmissionStatus.COMPLETED or not sub.transcript_text or not sub.evaluation:
        reasons.append("SUBMISSION_NOT_COMPLETED")
    if not sub.audio_file_path or not StorageService().exists(sub.audio_file_path):
        reasons.append("AUDIO_UNAVAILABLE")
    if sub.submitted_at is not None and sub.submitted_at < months_before(datetime.now(UTC), RETENTION_MONTHS):
        reasons.append("RETENTION_POLICY_BLOCKED")

    ready = await part.participation_ready(db)
    if not ready:
        reasons.append("SCHEMA_NOT_READY")
        return _result(submission_id, reasons, facts=facts)

    existing = await db.scalar(select(TrainingSample).where(TrainingSample.source_type == TrainingSourceType.STUDENT, TrainingSample.source_record_id == sub.id))
    if existing is not None:
        reasons.append("DUPLICATE_SUBMISSION")
        facts["sample_id"], facts["sample_status"] = str(existing.id), existing.status.value

    # governance
    policy = await policies.current_policy(db, "student")
    if policy is None:
        reasons.append("POLICY_NOT_APPROVED")
    if await policies.adult_status(db, owner.id) != "adult":
        reasons.append("ADULT_NOT_VERIFIED")
    captured_at = await policies.student_capture_time(db, sub.id)
    facts["capture_time_trusted"] = captured_at is not None
    if captured_at is None:
        reasons.append("CAPTURE_TIME_UNTRUSTED")
    elif policy is not None and captured_at < policy.approved_at:
        reasons.append("LEGACY_SCORING_NOT_ELIGIBLE")
    elif policy is None:
        reasons.append("LEGACY_SCORING_NOT_ELIGIBLE")   # nothing recorded while no policy was approved can ever be included retroactively

    # the Student's own decisions (standing participation, then this recording's own consent)
    row = await part.latest(db, owner.id)
    state = cst.derive(row.status.value if row else None, row.policy_version if row else None, row.policy_text_sha256 if row else None,
                       policy.version if policy else None, policy.text_sha256 if policy else None)
    facts["student_participation_state"] = state
    rec = await db.scalar(select(TrainingConsent).where(TrainingConsent.source_record_type == svc.RECORD_TYPE, TrainingConsent.source_record_id == sub.id)
                          .order_by(TrainingConsent.seq.desc()).limit(1))
    facts["recording_consent"] = rec.status.value if rec is not None else None
    rec_effective = await svc.effective_consent_granted(db, sub.id)
    facts["recording_consent_effective"] = rec_effective
    if rec is not None and rec.status in (CS.WITHDRAWN, CS.DECLINED):
        reasons.append("STUDENT_CONSENT_WITHDRAWN")
    elif not rec_effective:
        if state == cst.NOT_DECIDED:
            reasons.append("STUDENT_AI_TRAINING_CONSENT_MISSING")
        elif state == cst.DECLINED:
            reasons.append("STUDENT_AI_TRAINING_CONSENT_DECLINED")
        elif state == cst.WITHDRAWN:
            reasons.append("STUDENT_CONSENT_WITHDRAWN")
        elif state == cst.RECONSENT_REQUIRED:
            reasons.append("CONSENT_VERSION_NOT_ACCEPTED")
    if not await consent_service.service_consent_effective(db, owner.id):
        reasons.append("LOGIN_SERVICE_CONSENT_NOT_EFFECTIVE")
    if not await consent_service.training_consent_effective(db, owner.id):
        reasons.append("LOGIN_AI_TRAINING_CONSENT_NOT_EFFECTIVE")

    # the automatic path only (the per-recording path does not need these)
    if not rec_effective:
        if not get_settings().training_auto_submission_enabled:
            reasons.append("AUTO_SUBMISSION_DISABLED")
        if not await auto.standing_participation_permitted(db):
            reasons.append("STANDING_PARTICIPATION_NOT_PERMITTED")
    return _result(submission_id, reasons, facts=facts)


def _result(submission_id: uuid.UUID, reasons: list[str], *, facts: dict) -> dict:
    seen: list[str] = []
    for r in reasons:
        if r not in seen:
            seen.append(r)
    blocking = [r for r in seen if r != "DUPLICATE_SUBMISSION"]
    return {
        "submission_id": str(submission_id),
        "already_candidate": "DUPLICATE_SUBMISSION" in seen,
        # a NEW candidate could be created now (by either path) only when nothing blocks; a recording that is already a candidate is reported as such
        "eligible": not seen,
        "reasons": [{"code": r, "category": CATEGORY[r]} for r in seen],
        "blocks_only_automatic_path": bool(blocking) and all(r in SYSTEM_ONLY for r in blocking),
        "facts": facts,
    }


async def submission_eligibility(db: AsyncSession, *, admin: User, submission_id: uuid.UUID) -> dict:
    _admin(admin)
    return await evaluate(db, submission_id)


async def pipeline_diagnostics(db: AsyncSession, *, admin: User, limit: int = 200) -> dict:
    """Owner/Admin diagnostics: flags, programme state, consent state counts, queue counts, and the reason codes of the most recent COMPLETED Student
    submissions (counts only + submission ids; no audio, transcript, score or e-mail)."""
    _admin(admin)
    from app.services.training_data import auto_submission_service as auto
    from app.services.training_data import consent_overview

    s = get_settings()
    policy = await policies.current_policy(db, "student") if await part.participation_ready(db) else None
    subs = (await db.scalars(select(SpeakingSubmission.id).join(User, User.id == SpeakingSubmission.user_id).where(
        User.role == UserRole.STUDENT, SpeakingSubmission.status == SpeakingSubmissionStatus.COMPLETED)
        .order_by(SpeakingSubmission.submitted_at.desc()).limit(min(max(limit, 1), 1000)))).all()
    by_code: dict[str, int] = {}
    examples: dict[str, list[str]] = {}
    eligible = candidates = 0
    for sid in subs:
        r = await evaluate(db, sid)
        eligible += 1 if r["eligible"] else 0
        candidates += 1 if r["already_candidate"] else 0
        for x in r["reasons"]:
            by_code[x["code"]] = by_code.get(x["code"], 0) + 1
            if len(examples.setdefault(x["code"], [])) < 5:
                examples[x["code"]].append(r["submission_id"])
    queue = {}
    if await policies.governance_ready(db):
        rows = (await db.execute(select(TrainingSample.status, func.count()).where(TrainingSample.source_type == TrainingSourceType.STUDENT)
                                 .group_by(TrainingSample.status))).all()
        queue = {k.value: int(v) for k, v in rows}
    return {
        "generated_at": datetime.now(UTC),
        "flags": {"training_data_api_enabled": s.training_data_api_enabled, "training_auto_submission_enabled": s.training_auto_submission_enabled},
        "program": {"student_policy_approved": policy is not None, "student_policy_version": policy.version if policy else None,
                    "standing_participation_permitted": await auto.standing_participation_permitted(db)},
        "consent_summary": await consent_overview.summary(db, admin=admin),
        "student_samples_by_status": queue,
        "recent_completed_student_submissions": {"evaluated": len(subs), "eligible_now": eligible, "already_candidates": candidates,
                                                 "reason_counts": dict(sorted(by_code.items(), key=lambda kv: -kv[1])), "example_submission_ids": examples},
    }
