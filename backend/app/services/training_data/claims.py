"""Controlled teacher access to consented STUDENT samples (claims) and the access rule for every
training sample. Teachers see anonymised metadata in a queue; only after CLAIMING a sample can its
audio/transcript be opened, and only by the claimant (or an Admin).
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import TrainingSampleStatus, TrainingSourceType
from app.models.training_claims import TrainingClaimEvent, TrainingReviewClaim
from app.models.training_data import TrainingSample, TrainingSampleReview
from app.models.user import User
from app.services.training_data import labeling_consent_service as labeling
from app.services.training_data.domain import DomainError
from app.services.training_data.policy_service import governance_ready
from app.services.training_data.service import effective_consent_granted

MAX_ACTIVE_CLAIMS_PER_TEACHER = 20
CLAIM_TTL = timedelta(hours=48)  # a claim stops granting access after this; abandoned samples return to the queue
_REVIEWABLE = (TrainingSampleStatus.PENDING_TEACHER_REVIEW, TrainingSampleStatus.NEEDS_CORRECTION)


def _live():
    """SQL condition: not released AND not expired. Expiry is evaluated by the database clock."""
    return (TrainingReviewClaim.released_at.is_(None), TrainingReviewClaim.expires_at > func.now())


async def active_claim(db: AsyncSession, sample_id: uuid.UUID) -> TrainingReviewClaim | None:
    """The claim that currently grants access (unreleased and unexpired), if any."""
    return await db.scalar(select(TrainingReviewClaim).where(TrainingReviewClaim.sample_id == sample_id, *_live()))


async def saw_ai_score(db: AsyncSession, teacher_id: uuid.UUID, sample: TrainingSample) -> bool:
    """The Teacher of the Speaking review of this recording has seen its AI score, so cannot give one of the two INDEPENDENT reviews (or adjudicate them). The database refuses it as well."""
    if sample.source_type != TrainingSourceType.STUDENT or not await db.scalar(text("select to_regclass('public.speaking_reviews') is not null")):
        return False
    return bool(await db.scalar(text("select exists (select 1 from speaking_reviews where submission_id = :s and teacher_id = :t)"), {"s": sample.source_record_id, "t": teacher_id}))


async def list_queue(db: AsyncSession, *, teacher: User, limit: int = 20, offset: int = 0) -> list[dict]:
    """Unclaimed, consented student samples awaiting review: METADATA ONLY (no audio, transcript,
    AI result or owner identity)."""
    if teacher.role.value != "teacher":
        raise DomainError("forbidden", "requires role teacher")
    if not await governance_ready(db):
        return []   # no governance schema = no policy = nobody can have consented
    if not await labeling.effective(db, teacher.id):
        return []   # E2E (2026-12-09): no Teacher participation consent = no student recording is shown (not even anonymous metadata)
    claimed = select(TrainingReviewClaim.sample_id).where(*_live())
    rows = (await db.scalars(
        select(TrainingSample).where(
            TrainingSample.source_type == TrainingSourceType.STUDENT,
            TrainingSample.status == TrainingSampleStatus.PENDING_TEACHER_REVIEW,
            TrainingSample.id.not_in(claimed),
            func.training_student_consent_effective(TrainingSample.source_record_id))   # Master 4.2 (G2/G6): only EFFECTIVE consents are listed
        .order_by(TrainingSample.created_at).limit(min(max(limit, 1), 100)).offset(max(offset, 0))
    )).all()
    from app.services.capture import status as capture_status
    from app.services.training_data import gold_review
    from app.services.training_data.queries import student_ref

    out = []
    for s in rows:
        # Round 14 (decision B): a Teacher never sees a sample they already reviewed in this round; a pair waiting for criteria is nobody's work; a disagreement is offered
        # for ADJUDICATION only to Teachers who are not one of the two reviewers
        st = await gold_review.state(db, s)
        mine = any(r.reviewer_user_id == teacher.id for r in st.get("_reviews", []))
        if mine or st["stage"] in ("awaiting_criteria", "complete") or s.owner_user_id == teacher.id or await saw_ai_score(db, teacher.id, s):
            continue
        slot = {"awaiting_first_review": "review_1", "awaiting_second_review": "review_2", "needs_adjudication": "adjudication"}.get(st["stage"], "review")
        cap = await capture_status.for_submission(db, s.source_record_id)
        out.append({"sample_id": s.id, "student_ref": student_ref(s.owner_user_id), "topic": (s.context or {}).get("topic"), "task": s.task_type.value, "language": s.language, "created_at": s.created_at,
                    "capture_status": cap["capture_status"], "speaker_verification": cap["speaker_verification"], "gold_slot": slot})
    return out


async def claim_sample(db: AsyncSession, *, teacher: User, sample_id: uuid.UUID) -> TrainingReviewClaim:
    if teacher.role.value != "teacher":
        raise DomainError("forbidden", "requires role teacher")
    await labeling.require_effective(db, teacher)   # E2E (2026-12-09): declined / withdrawn / never asked = no new work
    sample = await db.scalar(select(TrainingSample).where(TrainingSample.id == sample_id).with_for_update())
    if (sample is None or sample.source_type != TrainingSourceType.STUDENT
            or sample.status != TrainingSampleStatus.PENDING_TEACHER_REVIEW):
        raise DomainError("not_found", "no such sample in the review queue")
    if not await effective_consent_granted(db, sample.source_record_id):
        raise DomainError("not_found", "no such sample in the review queue")  # never reveal consent state
    from app.services.training_data import gold_review

    st = await gold_review.state(db, sample)
    if st["stage"] in ("awaiting_criteria", "complete"):
        raise DomainError("review_complete", "this sample already has its two independent reviews")
    if any(r.reviewer_user_id == teacher.id for r in st.get("_reviews", [])):
        raise DomainError("already_reviewed", "you already reviewed this sample; a different Teacher must do the next step")
    if await saw_ai_score(db, teacher.id, sample):
        raise DomainError("not_independent", "you saw the AI score of this recording in the Speaking review; a different Teacher must review it independently")
    stale = await db.scalar(select(TrainingReviewClaim).where(
        TrainingReviewClaim.sample_id == sample_id, TrainingReviewClaim.released_at.is_(None)).with_for_update())
    if stale is not None:
        if stale.expires_at > datetime.now(UTC):
            raise DomainError("already_claimed", "this sample was already claimed")
        # abandoned: record the expiry (the DB trigger logs it) so the sample can be claimed again
        stale.released_at, stale.release_reason, stale.released_by = datetime.now(UTC), "expired", teacher.id
        await db.flush()
    n = await db.scalar(select(func.count()).select_from(TrainingReviewClaim)
                        .join(TrainingSample, TrainingSample.id == TrainingReviewClaim.sample_id)
                        .where(TrainingReviewClaim.teacher_user_id == teacher.id, *_live(), TrainingSample.status.in_(_REVIEWABLE)))
    if (n or 0) >= MAX_ACTIVE_CLAIMS_PER_TEACHER:
        raise DomainError("claim_limit", f"at most {MAX_ACTIVE_CLAIMS_PER_TEACHER} active claims per teacher")
    now = datetime.now(UTC)
    claim = TrainingReviewClaim(sample_id=sample_id, teacher_user_id=teacher.id, claimed_at=now, expires_at=now + CLAIM_TTL)
    db.add(claim)
    await db.commit()
    return claim


async def release_claim(db: AsyncSession, *, user: User, sample_id: uuid.UUID) -> None:
    claim = await db.scalar(select(TrainingReviewClaim).where(
        TrainingReviewClaim.sample_id == sample_id, TrainingReviewClaim.released_at.is_(None)).with_for_update())
    if claim is None:
        raise DomainError("not_found", "no active claim")
    if user.role.value != "admin" and claim.teacher_user_id != user.id:
        raise DomainError("not_found", "no active claim")  # do not reveal other teachers' claims
    claim.released_at, claim.released_by = datetime.now(UTC), user.id
    claim.release_reason = "admin" if user.role.value == "admin" else "teacher"
    await db.commit()


async def my_claims(db: AsyncSession, *, teacher: User) -> list[dict]:
    rows = (await db.execute(
        select(TrainingReviewClaim, TrainingSample).join(TrainingSample, TrainingSample.id == TrainingReviewClaim.sample_id)
        .where(TrainingReviewClaim.teacher_user_id == teacher.id, *_live())
        .order_by(TrainingReviewClaim.claimed_at))).all()
    return [{"sample_id": s.id, "task": s.task_type.value, "language": s.language, "status": s.status.value,
             "claimed_at": c.claimed_at, "expires_at": c.expires_at} for c, s in rows]


REVIEW_FILTERS = ("in_review", "pending_teacher_review", "pending_admin", "needs_correction", "approved", "rejected", "withdrawn", "audio_deleted")


async def my_reviews(db: AsyncSession, *, teacher: User, status: str | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
    """The teacher's OWN review history (student samples they claimed or reviewed), newest first, with a status filter. Anonymous metadata only: no owner identity, no audio, no transcript.
    `in_review` = a live (unreleased, unexpired) claim of THIS teacher on a still-reviewable sample. There is deliberately no `disputed` value: the database has no such state."""
    if teacher.role.value != "teacher":
        raise DomainError("forbidden", "requires role teacher")
    if status is not None and status not in REVIEW_FILTERS:
        raise DomainError("invalid_filter", f"status must be one of {REVIEW_FILTERS}")
    mine = select(TrainingReviewClaim.sample_id).where(TrainingReviewClaim.teacher_user_id == teacher.id).union(
        select(TrainingSampleReview.sample_id).where(TrainingSampleReview.reviewer_user_id == teacher.id))
    live = {r[0] for r in (await db.execute(select(TrainingReviewClaim.sample_id).where(TrainingReviewClaim.teacher_user_id == teacher.id, *_live()))).all()}
    q = select(TrainingSample).where(TrainingSample.source_type == TrainingSourceType.STUDENT, TrainingSample.id.in_(mine))
    if status and status != "in_review":
        q = q.where(TrainingSample.status == TrainingSampleStatus(status))
    rows = (await db.scalars(q.order_by(TrainingSample.created_at.desc()).limit(min(max(limit, 1), 200)).offset(max(offset, 0)))).all()
    out = [{"sample_id": s.id, "task": s.task_type.value, "language": s.language, "status": s.status.value,
            "in_review": s.id in live and s.status in _REVIEWABLE, "created_at": s.created_at} for s in rows]
    return [r for r in out if r["in_review"]] if status == "in_review" else out


async def can_access_sample(db: AsyncSession, user: User, sample: TrainingSample, *, audio: bool = False) -> bool:
    """The single access rule for a training sample (audio and review), enforced by the backend:
      admin   -> every sample (but never the AUDIO of a withdrawn one);
      teacher -> their OWN teacher-task recordings, and student samples they currently claim;
      student/other -> never.
    A withdrawn sample's audio is unavailable to everybody (consent was taken back)."""
    gone = (TrainingSampleStatus.WITHDRAWN, TrainingSampleStatus.AUDIO_DELETED)
    if audio and sample.status in gone:
        return False
    if audio and sample.source_type == TrainingSourceType.STUDENT and not await effective_consent_granted(db, sample.source_record_id):
        return False   # consent no longer effective (older/revoked policy version): nobody hears the audio
    role = user.role.value
    if role == "admin":
        return True
    if role != "teacher" or sample.status in gone:
        return False
    if sample.source_type == TrainingSourceType.TEACHER:
        return sample.owner_user_id == user.id
    if sample.source_type == TrainingSourceType.STUDENT:
        if not await labeling.effective(db, user.id):
            return False   # E2E (2026-12-09): a Teacher without an effective participation consent opens / hears / edits no student recording
        if sample.status == TrainingSampleStatus.NEEDS_CORRECTION:
            # Round 14: claims are released when a review is submitted, so a sample the Admin sent back is reachable by the Teachers who reviewed it (to reopen it); a new review
            # round then starts and every review needs a fresh claim again
            reviewed = await db.scalar(select(TrainingSampleReview.id).where(TrainingSampleReview.sample_id == sample.id, TrainingSampleReview.reviewer_user_id == user.id).limit(1))
            return reviewed is not None and await effective_consent_granted(db, sample.source_record_id)
        claim = await active_claim(db, sample.id)
        return claim is not None and claim.teacher_user_id == user.id and await effective_consent_granted(db, sample.source_record_id)
    return False


async def admin_claims(db: AsyncSession, *, limit: int = 100) -> list[dict]:
    """Admin view: every unreleased claim (expired ones flagged), newest first."""
    rows = (await db.execute(
        select(TrainingReviewClaim, User.email).outerjoin(User, User.id == TrainingReviewClaim.teacher_user_id)   # e-mail None = archived Teacher
        .where(TrainingReviewClaim.released_at.is_(None))
        .order_by(TrainingReviewClaim.claimed_at.desc()).limit(min(max(limit, 1), 500)))).all()
    now = datetime.now(UTC)
    return [{"sample_id": c.sample_id, "teacher_user_id": c.teacher_user_id, "teacher_email": email,
             "claimed_at": c.claimed_at, "expires_at": c.expires_at, "expired": c.expires_at <= now} for c, email in rows]


async def claim_events(db: AsyncSession, *, sample_id: uuid.UUID) -> list[dict]:
    """Admin view: the append-only claim / release / expiry history of one sample."""
    rows = (await db.scalars(select(TrainingClaimEvent).where(TrainingClaimEvent.sample_id == sample_id)
                             .order_by(TrainingClaimEvent.created_at))).all()
    return [{"event": e.event, "teacher_user_id": e.teacher_user_id, "actor_user_id": e.actor_user_id,
             "reason": e.reason, "at": e.created_at} for e in rows]
