"""Training-data persistence/services (DS-1). Every function commits exactly its own unit of work.
NOT wired to any API route and NOT usable on a database until the migration is approved/applied."""

import hashlib
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    TrainingConsentStatus,
    TrainingDatasetVersionStatus,
    TrainingReviewDecision,
    TrainingReviewStage,
    TrainingSampleStatus,
    TrainingSourceType,
    TrainingTaskType,
)
from app.models.training_data import (
    TrainingAiReveal,
    TrainingBenchmarkExclusion,
    TrainingConsent,
    TrainingDataset,
    TrainingDatasetMember,
    TrainingDatasetVersion,
    TrainingSample,
    TrainingSampleAnnotation,
    TrainingSampleReview,
    TrainingSampleRevision,
    TrainingSampleScore,
)
from app.models.training_governance import DatasetVersionReplacement
from app.models.user import User
from app.services.ai.model_registry.lifecycle import canonical_sha256
from app.services.evaluation import rubric
from app.services.training_data import domain
from app.services.training_data.domain import DomainError, SampleFacts
from app.services.training_data.policy_service import (
    governance_ready,
    staff_consent_effective,
    staff_recording_effective,
    teacher_capture_time,
)

S = TrainingSampleStatus
RECORD_TYPE = "speaking_submission"


def compute_original_sha256(*, audio_sha256: str, transcript: str | None, words: list | None,
                            ai_evaluation: dict | None, context: dict | None) -> str:
    """Fingerprint of the immutable originals of a sample (shared by every source)."""
    return canonical_sha256(
        {"audio": audio_sha256, "transcript": transcript, "words": words, "ai": ai_evaluation, "ctx": context}
    )


def _need_role(user: User, *roles: str) -> None:
    if user.role.value not in roles:
        raise DomainError("forbidden", f"requires role {'/'.join(roles)}")


async def effective_consent_granted(db: AsyncSession, record_id: uuid.UUID) -> bool:
    """Master 4.2 (G2/D8): the latest consent of the recording is `granted` AND was given under the currently approved student
    policy version with the exact approved text hash. A consent given under an older/revoked version is NOT effective."""
    if not await governance_ready(db):
        return False
    return bool(await db.scalar(select(func.training_student_consent_effective(record_id))))


async def record_consent(
    db: AsyncSession, *, user: User, submission_id: uuid.UUID, status: TrainingConsentStatus,
    policy_version: str, policy_text_sha256: str, owner_id: uuid.UUID, commit: bool = True,
) -> TrainingConsent:
    """The caller (API layer) must have loaded the submission and passes its owner id; only the
    OWNER may grant, decline or withdraw. Consent is per recording, never per account. The database
    re-checks policy version/hash, owner, adult attestation and recording time (trigger)."""
    if user.id != owner_id:
        raise DomainError("forbidden", "only the recording's owner can give or withdraw consent")
    row = TrainingConsent(
        user_id=user.id, source_record_type=RECORD_TYPE, source_record_id=submission_id,
        status=status, policy_version=policy_version, policy_text_sha256=policy_text_sha256,
    )
    db.add(row)
    await db.flush()
    if status == TrainingConsentStatus.WITHDRAWN:
        await _withdraw_samples(db, submission_id)
    if commit:
        await db.commit()
    return row


async def _withdraw_samples(db: AsyncSession, submission_id: uuid.UUID) -> int:
    samples = (
        await db.scalars(
            select(TrainingSample).where(
                TrainingSample.source_type == TrainingSourceType.STUDENT,
                TrainingSample.source_record_id == submission_id,
                TrainingSample.status != S.WITHDRAWN,
                TrainingSample.status != S.REJECTED,
            )
        )
    ).all()
    for s in samples:
        s.status = S.WITHDRAWN
    return len(samples)


async def create_sample(
    db: AsyncSession, *, source_type: TrainingSourceType, task_type: TrainingTaskType,
    source_record_id: uuid.UUID, owner_user_id: uuid.UUID | None, source_group: str, language: str,
    audio_ref: str, audio_sha256: str, original_transcript: str | None = None,
    original_transcript_words: list | None = None, ai_evaluation: dict | None = None,
    ai_model_snapshot: dict | None = None, context: dict | None = None, difficulty: str | None = None, commit: bool = True,
) -> TrainingSample:
    """STUDENT samples exist only for recordings with an effective granted consent (checked here
    AND by a DB trigger); historical recordings without consent can never enter."""
    if source_type == TrainingSourceType.STUDENT and not await effective_consent_granted(db, source_record_id):
        raise DomainError("consent_required", "no effective consent for this recording")
    original_sha = compute_original_sha256(
        audio_sha256=audio_sha256, transcript=original_transcript, words=original_transcript_words,
        ai_evaluation=ai_evaluation, context=context,
    )
    sample = TrainingSample(
        source_type=source_type, task_type=task_type, source_record_id=source_record_id,
        owner_user_id=owner_user_id, source_group=source_group, language=language, difficulty=difficulty,
        audio_ref=audio_ref, audio_sha256=audio_sha256, original_transcript=original_transcript,
        original_transcript_words=original_transcript_words, ai_evaluation=ai_evaluation,
        ai_model_snapshot=ai_model_snapshot, context=context, original_sha256=original_sha,
        status=domain.INITIAL_STATUS[source_type],
    )
    db.add(sample)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return sample


async def _facts(db: AsyncSession, s: TrainingSample, *, reviewer_id: uuid.UUID | None = None) -> SampleFacts:
    consent = await effective_consent_granted(db, s.source_record_id) if s.source_type == TrainingSourceType.STUDENT else False
    revs = (await db.scalars(select(TrainingSampleRevision).where(TrainingSampleRevision.sample_id == s.id))).all()
    # Round 14: for a Teacher's own transition the transcript check is about THAT reviewer's work (an independent second review cannot lean on the first reviewer's correction)
    verified = any(r.corrected_transcript is not None and (reviewer_id is None or r.author_user_id == reviewer_id) for r in revs)
    complete_independent = False
    for r in revs:
        if r.independent and (reviewer_id is None or r.author_user_id == reviewer_id):
            dims = set((await db.scalars(select(TrainingSampleScore.dimension).where(TrainingSampleScore.revision_id == r.id))).all())
            if dims == set(rubric.DIMENSIONS):
                complete_independent = True
    submitted = bool(
        await db.scalar(
            select(func.count()).select_from(TrainingSampleReview).where(
                TrainingSampleReview.sample_id == s.id,
                TrainingSampleReview.stage == TrainingReviewStage.TEACHER,
                TrainingSampleReview.decision == TrainingReviewDecision.SUBMITTED,
            )
        )
    )
    kinds = frozenset((await db.scalars(select(TrainingSampleAnnotation.kind).where(TrainingSampleAnnotation.sample_id == s.id))).all())
    return SampleFacts(
        source_type=s.source_type, task_type=s.task_type, status=s.status, consent_granted=consent,
        has_verified_transcript=verified, has_complete_independent_scores=complete_independent,
        teacher_submitted=submitted, context=s.context, annotation_kinds=kinds,
        external_transcript_verified=s.source_type == TrainingSourceType.EXTERNAL and s.original_transcript is not None,
    )


SAMPLE_NOT_EDITABLE = "sample_not_editable"
_NOT_EDITABLE_MSG = "sample_not_editable: mẫu không ở trạng thái cho phép chỉnh sửa."


async def _in_locked_version(db: AsyncSession, sample_id: uuid.UUID) -> bool:
    """True when the sample is a member of a LOCKED dataset version (read-only check)."""
    n = await db.scalar(
        select(func.count()).select_from(TrainingDatasetMember)
        .join(TrainingDatasetVersion, TrainingDatasetVersion.id == TrainingDatasetMember.version_id)
        .where(TrainingDatasetMember.sample_id == sample_id,
               TrainingDatasetVersion.status == TrainingDatasetVersionStatus.LOCKED)
    )
    return bool(n)


async def _lock_editable_sample(
    db: AsyncSession, *, sample_id: uuid.UUID, actor: User
) -> TrainingSample:
    """Authoritative editability gate for every teacher write to a sample's labels (G1, D-Q2).

    Order matters:
      1. take a row lock on the sample (`FOR UPDATE`) and force-refresh the ORM instance
         (`populate_existing`) so the status checked below is the committed one, not a value
         cached in the session's identity map by an earlier read. `_transition` (submit / Admin
         decision) and `claims.claim_sample` lock the same row, so a concurrent submit or approval
         either commits first (then we see the new status and refuse) or waits for us to commit;
      2. authorisation (`claims.can_access_sample`: owner of a teacher-source sample, live and
         unexpired claimant of a student-source sample, Admin; withdrawn => denied for non-admin)
         -- an unauthorised actor always gets 404 and never learns the sample's state;
      3. editability: only `pending_teacher_review` accepts edits (`needs_correction` does NOT: the
         approved D-Q4 re-claim workflow is not implemented, so no verifiable path exists);
      4. a sample that is a member of a LOCKED dataset version is never editable (defence in depth).
    The caller must perform its write and COMMIT in the same transaction; the lock is released then
    (or when the request's session closes without commit)."""
    # local import: `claims` imports this module at load time
    from app.services.training_data.claims import can_access_sample

    sample = await db.scalar(
        select(TrainingSample).where(TrainingSample.id == sample_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if sample is None or not await can_access_sample(db, actor, sample):
        raise DomainError("not_found", "sample not found")
    if sample.status != S.PENDING_TEACHER_REVIEW or await _in_locked_version(db, sample.id):
        raise DomainError(SAMPLE_NOT_EDITABLE, _NOT_EDITABLE_MSG)
    if actor.role.value == "teacher":
        # Round 14 (decision B): a Teacher who already submitted their independent review cannot add to it; while the pair waits for criteria or an adjudicator, nobody edits labels
        from app.services.training_data import gold_review

        if gold_review.applies(sample) and await gold_review.ready(db):
            st = await gold_review.state(db, sample)
            if st["stage"] in ("awaiting_criteria", "needs_adjudication", "complete") or any(r.reviewer_user_id == actor.id for r in st["_reviews"]):
                raise DomainError(SAMPLE_NOT_EDITABLE, _NOT_EDITABLE_MSG)
    return sample


async def save_revision(
    db: AsyncSession, *, sample_id: uuid.UUID, author: User, corrected_transcript: str | None,
    scores: dict[str, float] | None = None, comment: str | None = None, independent: bool = False,
) -> TrainingSampleRevision:
    """Append-only. `independent=True` is only honest before the author has seen the AI result;
    the DB trigger rejects it after a reveal. Only allowed while the sample is editable
    (see `_lock_editable_sample`); otherwise `sample_not_editable` (HTTP 409)."""
    _need_role(author, "teacher", "admin")
    if scores is not None:
        rubric.validate_scores(scores)  # 0.5 steps, exact dimensions
    await _lock_editable_sample(db, sample_id=sample_id, actor=author)
    n = (await db.scalar(select(func.coalesce(func.max(TrainingSampleRevision.revision_no), 0)).where(TrainingSampleRevision.sample_id == sample_id))) + 1
    rev = TrainingSampleRevision(
        sample_id=sample_id, revision_no=n, author_user_id=author.id,
        corrected_transcript=corrected_transcript, comment=comment, independent=independent,
    )
    db.add(rev)
    await db.flush()
    for dim, value in (scores or {}).items():
        db.add(TrainingSampleScore(revision_id=rev.id, dimension=dim, score=value))
    await db.commit()
    return rev


ASSESSMENT_CRITERIA = ("content", "grammar", "vocabulary", "fluency")
ASSESSMENT_VERDICTS = ("agree", "too_high", "too_low", "wrong")
ASSESSMENT_ERROR_SOURCES = ("none", "asr", "model", "both")


def validate_assessment(payload: dict) -> dict:
    """Structured human assessment of an AI evaluation (final-workflow Phase 3). Pure validation, returns a normalised copy; nothing else may be stored under this kind.
    {aiCorrect: bool, asrCorrect: bool, errorSource: none|asr|model|both, criteria: {content|grammar|vocabulary|fluency: agree|too_high|too_low|wrong}, gold: bool, reason?: str<=1000}.
    `gold` only PROPOSES the sample as a reference label: it never approves anything (Teacher approval, consent, capture provenance and Admin approval still apply)."""
    if not isinstance(payload, dict):
        raise DomainError("invalid_assessment", "assessment must be an object")
    allowed = {"aiCorrect", "asrCorrect", "errorSource", "criteria", "gold", "reason"}
    extra = set(payload) - allowed
    if extra:
        raise DomainError("invalid_assessment", f"unknown fields: {sorted(extra)}")
    for k in ("aiCorrect", "asrCorrect", "gold"):
        if not isinstance(payload.get(k), bool):
            raise DomainError("invalid_assessment", f"{k} must be true or false")
    if payload.get("errorSource") not in ASSESSMENT_ERROR_SOURCES:
        raise DomainError("invalid_assessment", f"errorSource must be one of {ASSESSMENT_ERROR_SOURCES}")
    crit = payload.get("criteria")
    if not isinstance(crit, dict) or set(crit) != set(ASSESSMENT_CRITERIA) or any(v not in ASSESSMENT_VERDICTS for v in crit.values()):
        raise DomainError("invalid_assessment", f"criteria needs exactly {ASSESSMENT_CRITERIA}, each one of {ASSESSMENT_VERDICTS}")
    reason = payload.get("reason")
    if reason is not None and (not isinstance(reason, str) or len(reason) > 1000):
        raise DomainError("invalid_assessment", "reason must be text of at most 1000 characters")
    wrong_somewhere = (not payload["aiCorrect"]) or any(v != "agree" for v in crit.values()) or payload["errorSource"] != "none"
    if wrong_somewhere and not (reason or "").strip():
        raise DomainError("invalid_assessment", "a reason is required whenever the assessment disagrees with the AI result or reports an error")
    out = {"aiCorrect": payload["aiCorrect"], "asrCorrect": payload["asrCorrect"], "errorSource": payload["errorSource"], "criteria": dict(crit), "gold": payload["gold"]}
    if (reason or "").strip():
        out["reason"] = reason.strip()
    return out


async def add_annotation(db: AsyncSession, *, sample_id: uuid.UUID, author: User, kind: str, payload: dict) -> TrainingSampleAnnotation:
    """Append-only. Only allowed while the sample is editable (see `_lock_editable_sample`)."""
    _need_role(author, "teacher", "admin")
    if kind == "assessment":
        payload = validate_assessment(payload)
    await _lock_editable_sample(db, sample_id=sample_id, actor=author)
    a = TrainingSampleAnnotation(sample_id=sample_id, author_user_id=author.id, kind=kind, payload=payload)
    db.add(a)
    await db.commit()
    return a


async def reveal_ai_result(db: AsyncSession, *, sample_id: uuid.UUID, user: User) -> dict | None:
    """Returns the AI evaluation ONLY after `user` has recorded complete independent scores
    (service check + DB trigger); records the reveal so later 'independent' claims are refused."""
    _need_role(user, "teacher", "admin")
    # a reveal writes a row: it goes through the same gate
    sample = await _lock_editable_sample(db, sample_id=sample_id, actor=user)
    facts = await _facts(db, sample, reviewer_id=user.id)
    if sample.task_type == TrainingTaskType.SPEAKING_SCORING and not facts.has_complete_independent_scores:
        raise DomainError("blind_scoring_required", "submit your independent scores before viewing the AI result")
    already = await db.scalar(select(TrainingAiReveal.id).where(TrainingAiReveal.sample_id == sample_id, TrainingAiReveal.user_id == user.id))
    if already is None:
        db.add(TrainingAiReveal(sample_id=sample_id, user_id=user.id))
        await db.commit()
    return sample.ai_evaluation


async def _transition(
    db: AsyncSession, sample_id: uuid.UUID, to_status: TrainingSampleStatus, *, actor_role: str,
    user: User | None, stage: TrainingReviewStage | None, decision: TrainingReviewDecision | None,
    reason: str | None,
) -> TrainingSample:
    sample = await db.scalar(select(TrainingSample).where(TrainingSample.id == sample_id).with_for_update())
    if sample is None:
        raise DomainError("not_found", "sample not found")
    facts = await _facts(db, sample, reviewer_id=user.id if user and actor_role == "teacher" else None)
    domain.check_sample_transition(facts, to_status, actor=actor_role, reason=reason)
    # The review row must exist BEFORE the status changes: the DB trigger requires it (the unit of
    # work would otherwise emit the UPDATE first), so flush the history row explicitly.
    if stage and decision and user:
        db.add(TrainingSampleReview(sample_id=sample_id, stage=stage, decision=decision, reviewer_user_id=user.id, reason=reason))
        await db.flush()
    sample.status = to_status
    await db.commit()
    return sample


async def teacher_submit(db: AsyncSession, *, sample_id: uuid.UUID, teacher: User) -> TrainingSample:
    """Round 14 (owner decision B): for student/teacher-source data this records ONE independent Teacher review. The sample reaches the Admin only after a SECOND, different Teacher
    reviewed it and the pair agrees under approved criteria (or a third Teacher adjudicated). See `gold_review`."""
    _need_role(teacher, "teacher", "admin")
    from app.services.training_data import gold_review

    sample = await db.scalar(select(TrainingSample).where(TrainingSample.id == sample_id).with_for_update())
    if sample is None:
        raise DomainError("not_found", "sample not found")
    if gold_review.applies(sample) and await gold_review.ready(db):
        facts = await _facts(db, sample, reviewer_id=teacher.id)
        domain.check_sample_transition(facts, S.PENDING_ADMIN, actor="teacher")   # same content rules as before: consent, own transcript review, own complete independent scores
        return await gold_review.submit(db, sample=sample, teacher=teacher)
    return await _transition(db, sample_id, S.PENDING_ADMIN, actor_role="teacher", user=teacher,
                             stage=TrainingReviewStage.TEACHER, decision=TrainingReviewDecision.SUBMITTED, reason=None)


async def teacher_reject(db: AsyncSession, *, sample_id: uuid.UUID, teacher: User, reason: str | None) -> TrainingSample:
    """A teacher declines the recording as unsuitable for training (bad audio, unintelligible, wrong task ...). It never becomes an approved sample; the reason and the teacher are kept (review row).
    The Admin can still see the rejection. The sample guard (database) requires the teacher `rejected` review row with a reason."""
    _need_role(teacher, "teacher")
    return await _transition(db, sample_id, S.REJECTED, actor_role="teacher", user=teacher,
                             stage=TrainingReviewStage.TEACHER, decision=TrainingReviewDecision.REJECTED, reason=reason)


async def teacher_resume(db: AsyncSession, *, sample_id: uuid.UUID, teacher: User) -> TrainingSample:
    """After an Admin asks for corrections (`needs_correction`) the reviewing teacher reopens the sample
    (-> pending_teacher_review) to revise and resubmit. Same actor rule as every teacher transition."""
    _need_role(teacher, "teacher", "admin")
    return await _transition(db, sample_id, S.PENDING_TEACHER_REVIEW, actor_role="teacher", user=teacher,
                             stage=None, decision=None, reason=None)


_TOOK_PART = text(
    "select coalesce((select owner_user_id = :u from training_samples where id = :s), false)"
    " or exists (select 1 from training_sample_reviews where sample_id = :s and stage = 'teacher' and reviewer_user_id = :u)"
    " or exists (select 1 from training_sample_revisions where sample_id = :s and author_user_id = :u)"
    " or exists (select 1 from training_sample_annotations where sample_id = :s and author_user_id = :u)"
    " or exists (select 1 from training_ai_reveals where sample_id = :s and user_id = :u)"
    " or exists (select 1 from training_gold_evaluations where sample_id = :s and :u = any(reviewer_ids))"
    " or exists (select 1 from training_sample_adjudications where sample_id = :s and adjudicator_user_id = :u)"
)


async def took_part_in_sample(db: AsyncSession, *, sample_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    """True if this user id recorded, reviewed, corrected, annotated, revealed the AI result of, gold-reviewed or adjudicated the sample."""
    return bool(await db.scalar(_TOOK_PART, {"s": sample_id, "u": user_id}))


async def admin_decide(db: AsyncSession, *, sample_id: uuid.UUID, admin: User, decision: TrainingReviewDecision, reason: str | None = None) -> TrainingSample:
    _need_role(admin, "admin")
    target = {
        TrainingReviewDecision.APPROVED: S.APPROVED,
        TrainingReviewDecision.REJECTED: S.REJECTED,
        TrainingReviewDecision.NEEDS_CORRECTION: S.NEEDS_CORRECTION,
    }.get(decision)
    if target is None:
        raise DomainError("bad_decision", "admin decision must be approved/rejected/needs_correction")
    if await took_part_in_sample(db, sample_id=sample_id, user_id=admin.id):
        # Final security remediation G-04: separation of duties by the IMMUTABLE user id, whatever role the account holds today. The database
        # trigger `training_reviews_sod_guard` (migration k9h4f6a8c0d2) enforces the same rule for any writer.
        raise DomainError("self_approval_forbidden", "an Admin cannot decide on a sample they recorded, reviewed, corrected, annotated or adjudicated")
    return await _transition(db, sample_id, target, actor_role="admin", user=admin,
                             stage=TrainingReviewStage.ADMIN, decision=decision, reason=reason)


# ---- datasets -----------------------------------------------------------------------------------

async def create_dataset(db: AsyncSession, *, admin: User, name: str, task_type: TrainingTaskType, description: str | None = None) -> TrainingDataset:
    _need_role(admin, "admin")
    ds = TrainingDataset(name=name, task_type=task_type, description=description, created_by=admin.id)
    db.add(ds)
    await db.commit()
    return ds


async def create_version(db: AsyncSession, *, admin: User, dataset_id: uuid.UUID) -> TrainingDatasetVersion:
    _need_role(admin, "admin")
    n = (await db.scalar(select(func.coalesce(func.max(TrainingDatasetVersion.version_no), 0)).where(TrainingDatasetVersion.dataset_id == dataset_id))) + 1
    v = TrainingDatasetVersion(dataset_id=dataset_id, version_no=n, created_by=admin.id)
    db.add(v)
    await db.commit()
    return v


async def _exclusion_reason(db: AsyncSession, sample: TrainingSample) -> str | None:
    for kind, value in (("sample_id", str(sample.id)), ("audio_sha256", sample.audio_sha256), ("source_group", sample.source_group)):
        reason = await db.scalar(select(TrainingBenchmarkExclusion.reason).where(TrainingBenchmarkExclusion.kind == kind, TrainingBenchmarkExclusion.value == value))
        if reason:
            return f"{kind}: {reason}"
    return None


async def add_member(db: AsyncSession, *, admin: User, version_id: uuid.UUID, sample_id: uuid.UUID, commit: bool = True) -> TrainingDatasetMember:
    _need_role(admin, "admin")
    version = await db.get(TrainingDatasetVersion, version_id)
    if version is None or version.status != TrainingDatasetVersionStatus.DRAFT:
        raise DomainError("version_not_draft", "members can only be added to a draft version")
    dataset = await db.get(TrainingDataset, version.dataset_id)
    sample = await db.get(TrainingSample, sample_id)
    if sample is None or dataset is None:
        raise DomainError("not_found", "sample or dataset not found")
    consent = await effective_consent_granted(db, sample.source_record_id) if sample.source_type == TrainingSourceType.STUDENT else False
    domain.check_member_addable(
        sample_status=sample.status, sample_task=sample.task_type, dataset_task=dataset.task_type,
        source_type=sample.source_type, consent_granted=consent, excluded_reason=await _exclusion_reason(db, sample),
    )
    if sample.source_type == TrainingSourceType.STUDENT:
        from app.services.training_data import labeling_consent_service as labeling

        ok, why = await labeling.reviews_made_with_consent(db, sample.id)
        if not ok:   # E2E (2026-12-09): the same rule on EVERY way into a dataset (ingestion and the Admin member API)
            raise DomainError("teacher_labeling_consent_missing", why)
    if sample.source_type == TrainingSourceType.TEACHER:
        if not await staff_consent_effective(db, sample.owner_user_id):
            raise DomainError("consent_required", "no effective staff consent for this teacher recording")
        captured_at = await teacher_capture_time(db, sample.id)
        if captured_at is None:
            raise DomainError("teacher_capture_time_unknown", "a teacher recording has no trustworthy capture timestamp, so it is excluded from training (D9 is blocked)")
        if not await staff_recording_effective(db, sample.owner_user_id, captured_at):
            raise DomainError("recorded_before_policy_approval", "the teacher recording was captured before the staff policy was approved")
    gaps = domain.compatibility_gaps(await _facts(db, sample))
    if gaps:
        raise DomainError("incompatible_with_task", "missing for task: " + ", ".join(gaps))
    m = TrainingDatasetMember(version_id=version_id, sample_id=sample_id, audio_sha256=sample.audio_sha256,
                              source_group=sample.source_group, source_type=sample.source_type)
    db.add(m)
    if commit:
        await db.commit()
    else:
        await db.flush()        # the caller commits the member together with its audit event (one transaction)
    return m


async def _label_snapshot(db: AsyncSession, sample: TrainingSample) -> dict:
    revs = (await db.scalars(select(TrainingSampleRevision).where(TrainingSampleRevision.sample_id == sample.id).order_by(TrainingSampleRevision.revision_no))).all()
    transcript = sample.original_transcript
    scores: dict[str, float] = {}
    for r in revs:
        if r.corrected_transcript is not None:
            transcript = r.corrected_transcript
        rows = (await db.execute(select(TrainingSampleScore.dimension, TrainingSampleScore.score).where(TrainingSampleScore.revision_id == r.id))).all()
        if rows and r.independent:
            scores = {d: s for d, s in rows}
    out = {"transcript": transcript, "scores": dict(sorted(scores.items()))}
    from app.services.training_data import gold_review

    gold = await gold_review.final_label(db, sample)
    if gold is not None:      # Round 14: a gold item's label is the adjudication, or the consensus of two agreeing independent Teachers
        out = {"transcript": gold["transcript"], "scores": dict(sorted(gold["scores"].items())), "gold": {k: v for k, v in gold.items() if k not in ("transcript", "scores")}}
    return out


async def lock_version(db: AsyncSession, *, admin: User, version_id: uuid.UUID, seed: int, ratios: dict[str, float] | None = None) -> TrainingDatasetVersion:
    """Assigns group-safe splits, computes the content hash over the exact members and their label
    snapshot, and makes the version (and its members) immutable."""
    _need_role(admin, "admin")
    ratios = ratios or domain.DEFAULT_RATIOS
    version = await db.scalar(select(TrainingDatasetVersion).where(TrainingDatasetVersion.id == version_id).with_for_update())
    if version is None or version.status != TrainingDatasetVersionStatus.DRAFT:
        raise DomainError("version_not_draft", "only a draft version can be locked")
    members = (await db.scalars(select(TrainingDatasetMember).where(TrainingDatasetMember.version_id == version_id))).all()
    if not members:
        raise DomainError("empty_version", "cannot lock an empty version")
    blockers = await version_blockers(db, version_id)
    if blockers:
        raise DomainError("members_not_eligible", "cannot lock: " + "; ".join(f"{b['sample_id']}={b['reason']}" for b in blockers[:20]))
    splits = domain.assign_splits([(str(m.sample_id), m.source_group) for m in members], ratios=ratios, seed=seed)
    entries = []
    for m in sorted(members, key=lambda x: str(x.sample_id)):
        m.split = splits[str(m.sample_id)]
        sample = await db.get(TrainingSample, m.sample_id)
        entries.append({"sample_id": str(m.sample_id), "source": m.source_type.value, "original_sha256": sample.original_sha256,
                        "split": m.split.value, "labels": await _label_snapshot(db, sample)})
    await db.flush()
    version.seed = seed
    version.split_ratios = ratios
    version.member_count = len(members)
    version.content_sha256 = canonical_sha256({"task": (await db.get(TrainingDataset, version.dataset_id)).task_type.value, "members": entries})
    version.status = TrainingDatasetVersionStatus.LOCKED
    version.locked_by = admin.id
    version.locked_at = datetime.now(UTC)
    await db.flush()
    await db.commit()
    return version


async def version_blockers(db: AsyncSession, version_id: uuid.UUID) -> list[dict]:
    """Members of a version that may no longer be used: withdrawn, audio deleted (retention/erasure), or without an EFFECTIVE consent
    (older/revoked policy version, withdrawn, or staff consent missing). Read-only; locked versions are never modified."""
    rows = (await db.execute(
        select(TrainingSample).join(TrainingDatasetMember, TrainingDatasetMember.sample_id == TrainingSample.id)
        .where(TrainingDatasetMember.version_id == version_id).order_by(TrainingSample.id))).scalars().all()
    out: list[dict] = []
    for sm in rows:
        if sm.status == S.WITHDRAWN:
            reason = "withdrawn"
        elif sm.status == S.AUDIO_DELETED:
            reason = "audio_deleted"
        elif sm.status != S.APPROVED:
            reason = f"not_approved:{sm.status.value}"
        elif sm.source_type == TrainingSourceType.STUDENT and not await effective_consent_granted(db, sm.source_record_id):
            reason = "consent_not_effective"
        elif sm.source_type == TrainingSourceType.STUDENT and not await _ai_training_consent(db, sm.owner_user_id):
            reason = "ai_training_consent_not_effective"       # Round 14: training is a separate purpose from Teacher review
        elif sm.source_type in (TrainingSourceType.STUDENT, TrainingSourceType.TEACHER) and not await _gold_complete(db, sm.id):
            reason = "gold_review_incomplete"
        elif sm.source_type == TrainingSourceType.TEACHER and not await staff_consent_effective(db, sm.owner_user_id):
            reason = "staff_consent_not_effective"
        elif sm.source_type == TrainingSourceType.TEACHER and not await staff_recording_effective(db, sm.owner_user_id, await teacher_capture_time(db, sm.id)):
            reason = "teacher_capture_time_unknown"
        else:
            continue
        out.append({"sample_id": str(sm.id), "reason": reason})
    return out


async def _ai_training_consent(db: AsyncSession, user_id: uuid.UUID | None) -> bool:
    from app.services import consent_service

    return user_id is not None and await consent_service.training_consent_effective(db, user_id)


async def _gold_complete(db: AsyncSession, sample_id: uuid.UUID) -> bool:
    from app.services.training_data import gold_review

    if not await gold_review.ready(db):
        return False
    return bool(await db.scalar(select(func.training_gold_review_complete(sample_id))))


async def versions_needing_replacement(db: AsyncSession) -> list[uuid.UUID]:
    """LOCKED versions that still contain an unusable member and have not yet been replaced. They stay immutable; a new draft must supersede them
    before the next training run (D3)."""
    ids = (await db.scalars(select(TrainingDatasetVersion.id).where(TrainingDatasetVersion.status == TrainingDatasetVersionStatus.LOCKED))).all()
    replaced = set((await db.scalars(select(DatasetVersionReplacement.old_version_id))).all()) if await governance_ready(db) else set()
    return [vid for vid in ids if vid not in replaced and await version_blockers(db, vid)]


async def versions_containing_withdrawn(db: AsyncSession) -> list[uuid.UUID]:
    """Kept for compatibility: now the broader `versions_needing_replacement` (withdrawn, expired, or consent no longer effective)."""
    return await versions_needing_replacement(db)


async def assert_version_trainable(db: AsyncSession, version_id: uuid.UUID) -> None:
    """The check every training-input resolution must call (G3): a version with an unusable member, or one that was replaced, is refused."""
    v = await db.get(TrainingDatasetVersion, version_id)
    if v is None or v.status != TrainingDatasetVersionStatus.LOCKED:
        raise DomainError("version_not_locked", "only a locked dataset version can be used for training")
    if await governance_ready(db) and await db.scalar(select(DatasetVersionReplacement.id).where(DatasetVersionReplacement.old_version_id == version_id)):
        raise DomainError("version_replaced", "this dataset version was replaced; use the replacement")
    blockers = await version_blockers(db, version_id)
    if blockers:
        raise DomainError("version_not_trainable", f"{len(blockers)} member(s) are withdrawn, expired or without an effective consent; replace this version first")


async def create_replacement(db: AsyncSession, *, admin: User, version_id: uuid.UUID) -> dict:
    """D3: leave the locked version untouched and create a NEW draft version of the same dataset containing only the members that are still usable.
    The link old -> new is recorded append-only; the new version must still be locked by an Admin."""
    _need_role(admin, "admin")
    if not await governance_ready(db):
        raise DomainError("schema_not_ready", "the consent-governance migration (q8m3i5k7f9h1) has not been applied to this database")
    old = await db.get(TrainingDatasetVersion, version_id)
    if old is None or old.status != TrainingDatasetVersionStatus.LOCKED:
        raise DomainError("version_not_locked", "only a locked dataset version can be replaced")
    if await db.scalar(select(DatasetVersionReplacement.id).where(DatasetVersionReplacement.old_version_id == version_id)):
        raise DomainError("already_replaced", "this dataset version already has a replacement")
    blockers = await version_blockers(db, version_id)
    if not blockers:
        raise DomainError("nothing_to_replace", "every member of this version is still usable")
    bad = {b["sample_id"] for b in blockers}
    new = await create_version(db, admin=admin, dataset_id=old.dataset_id)
    kept = 0
    for m in (await db.scalars(select(TrainingDatasetMember).where(TrainingDatasetMember.version_id == version_id))).all():
        if str(m.sample_id) in bad:
            continue
        await add_member(db, admin=admin, version_id=new.id, sample_id=m.sample_id)
        kept += 1
    db.add(DatasetVersionReplacement(old_version_id=version_id, new_version_id=new.id, reason="member_unusable", blockers=blockers, created_by=admin.id))
    await db.commit()
    return {"old_version_id": str(version_id), "new_version_id": str(new.id), "kept_members": kept, "removed_members": len(bad), "blockers": blockers}


async def attach_machine_transcript(db, *, sample_id: uuid.UUID, engine: str, transcript: str, words: list | None = None,
                                    engine_version: str = "unknown", created_by: uuid.UUID | None = None):
    """Store an ASR transcript NEXT TO the sample's immutable original and the teacher's corrections --
    never in place of either. One row per (sample, engine, version); append-only. The engine itself is
    run elsewhere (CR-14); this only records its output."""
    from app.models.training_claims import TrainingMachineTranscript

    if not engine.strip() or not transcript.strip():
        raise DomainError("invalid", "engine and transcript are required")
    row = TrainingMachineTranscript(sample_id=sample_id, engine=engine.strip(), engine_version=engine_version.strip() or "unknown",
                                    transcript=transcript, words=words, created_by=created_by)
    db.add(row)
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    return row
