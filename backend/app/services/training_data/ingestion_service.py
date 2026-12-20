"""Dataset ingestion of an Admin-APPROVED student sample (final integration round).

Admin approval only makes a sample ELIGIBLE. Ingestion is a separate, explicit Admin action that RE-VERIFIES everything at that moment (consent can have changed since the approval) and records an
append-only event either way. Any failing check -> nothing is ingested. The checks are also enforced by the dataset-member database trigger; here they are listed so the Admin sees exactly why.

  1 source_is_student        Teacher recordings never enter a Student dataset (and teacher recording collection stays OFF)
  2 sample_approved          status `approved` (a rejected / withdrawn / audio-deleted sample is never ingested)
  3 teacher_review_complete  a teacher `submitted` review row exists, written by a teacher
  4 admin_approval_valid     an Admin `approved` review row exists, written by an account whose role is admin, with a reason
  5 consent_effective        the recording's latest consent is `granted`, under the CURRENTLY approved policy version + exact hash (not withdrawn / revoked / superseded)
  6 participation_effective  the student's way in is still valid: EITHER the standing participation is effective (granted, current policy, latest attestation `adult`) OR the recording entered through the
                             student's EXPLICIT per-recording consent (audit event `student_submitted` by the owner) and the standing participation was not withdrawn. Check 5 still requires the
                             per-recording consent itself to be effective under the current policy, and withdrawing the standing participation withdraws every per-recording consent (participation_service)
  7 student_adult            the latest adult attestation is `adult`
  8 recorded_after_policy    the recording was made after the approval time of the policy it was consented under (D9, student reference = server submission time)
  9 retention_valid          younger than 24 months and the audio still exists
 10 no_duplicate             not already a member of this version
 11 version_open             the dataset version is a DRAFT (a locked version is never edited) and its task matches the sample's
 12 not_excluded             not on the benchmark-exclusion list
 13 two_teacher_gold_review  Round 14 (decision B): two independent Teacher reviews in agreement under APPROVED criteria, or an adjudication by a third Teacher, in the current review round
 14 ai_training_consent      Round 14 (decisions A/C): the student's separate AI-training consent is effective (Teacher-Review consent alone never authorises training)
 15 teacher_labeling_consent E2E (2026-12-09): every Teacher review was submitted while that Teacher's participation consent (labelling programme) was effective
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    TrainingDatasetVersionStatus,
    TrainingReviewDecision,
    TrainingReviewStage,
    TrainingSampleStatus,
    TrainingSourceType,
)
from app.models.speaking import SpeakingSubmission
from app.models.training_data import (
    TrainingConsent,
    TrainingDataset,
    TrainingDatasetMember,
    TrainingDatasetVersion,
    TrainingSample,
    TrainingSampleReview,
)
from app.models.training_governance import SubmissionEvent
from app.models.user import User
from app.services.training_data import participation_service as part
from app.services.training_data import policy_service as policies
from app.services.training_data import service as svc
from app.services.training_data.audio_store import UPLOADS_PREFIX
from app.services.training_data.domain import DomainError
from app.services.training_data.retention_service import RETENTION_MONTHS, months_before

S = TrainingSampleStatus


def _chk(cid: str, ok: bool, detail: str = "") -> dict:
    return {"id": cid, "ok": bool(ok), "detail": detail}


async def evaluate(db: AsyncSession, *, sample_id: uuid.UUID, version_id: uuid.UUID | None) -> dict:
    sample = await db.get(TrainingSample, sample_id)
    if sample is None:
        raise DomainError("not_found", "sample not found")
    checks: list[dict] = [_chk("source_is_student", sample.source_type == TrainingSourceType.STUDENT, sample.source_type.value)]
    checks.append(_chk("sample_approved", sample.status == S.APPROVED, sample.status.value))
    reviews = (await db.scalars(select(TrainingSampleReview).where(TrainingSampleReview.sample_id == sample.id).order_by(TrainingSampleReview.created_at))).all()
    teacher_ok = False
    for r in reviews:
        if r.stage == TrainingReviewStage.TEACHER and r.decision == TrainingReviewDecision.SUBMITTED:
            u = await db.get(User, r.reviewer_user_id)
            teacher_ok = teacher_ok or (u is not None and u.role.value == "teacher")
    checks.append(_chk("teacher_review_complete", teacher_ok))
    admin_ok = False
    for r in reviews:
        if r.stage == TrainingReviewStage.ADMIN and r.decision == TrainingReviewDecision.APPROVED:
            u = await db.get(User, r.reviewer_user_id)
            admin_ok = admin_ok or (u is not None and u.role.value == "admin" and bool((r.reason or "").strip()))
    checks.append(_chk("admin_approval_valid", admin_ok, "an Admin approval with a reason is required"))
    from app.services.training_data import gold_review

    gold_ok = await gold_review.ready(db) and bool(await db.scalar(select(func.training_gold_review_complete(sample.id))))
    checks.append(_chk("two_teacher_gold_review", gold_ok, "two independent Teacher reviews in agreement (approved criteria) or an adjudication"))

    if sample.source_type == TrainingSourceType.STUDENT:
        rid = sample.source_record_id
        checks.append(_chk("consent_effective", await svc.effective_consent_granted(db, rid)))
        owner_id = sample.owner_user_id
        standing = owner_id is not None and await part.effective(db, owner_id)
        explicit = False
        if owner_id is not None and not standing:
            standing_row = await part.latest(db, owner_id)
            explicit_event = await db.scalar(select(func.count()).select_from(SubmissionEvent).where(
                SubmissionEvent.sample_id == sample.id, SubmissionEvent.event_type == "student_submitted", SubmissionEvent.actor_kind == "student", SubmissionEvent.actor_user_id == owner_id))
            explicit = bool(explicit_event) and not (standing_row is not None and standing_row.status.value == "withdrawn")
        checks.append(_chk("participation_effective", standing or explicit, "standing participation" if standing else ("explicit per-recording consent" if explicit else "neither standing participation nor an explicit per-recording consent")))
        checks.append(_chk("student_adult", owner_id is not None and await policies.adult_status(db, owner_id) == "adult"))
        from app.services import consent_service

        checks.append(_chk("ai_training_consent", owner_id is not None and await consent_service.training_consent_effective(db, owner_id),
                           "the student's separate AI-training consent (Teacher-Review consent does not authorise training)"))
        from app.services.training_data import labeling_consent_service as labeling

        checks.append(_chk("teacher_labeling_consent", *(await labeling.reviews_made_with_consent(db, sample.id))))
        sub = await db.get(SpeakingSubmission, rid)
        latest = await db.scalar(select(TrainingConsent).where(TrainingConsent.source_record_type == svc.RECORD_TYPE, TrainingConsent.source_record_id == rid)
                                 .order_by(TrainingConsent.seq.desc()).limit(1))
        after, why = False, "no trusted capture timestamp exists for this recording (the server submission time is not accepted)"
        captured_at = await policies.student_capture_time(db, rid) if sub is not None else None
        if captured_at is not None and latest is not None:
            pol = await policies.get_policy(db, "student", latest.policy_version)
            after = pol is not None and pol.approved_at is not None and captured_at >= pol.approved_at
            why = "trusted capture time" if after else "captured before the policy approval"
        checks.append(_chk("recorded_after_policy", after, why))
        young = sub is not None and sub.submitted_at >= months_before(datetime.now(UTC), RETENTION_MONTHS)
        has_audio = sample.audio_ref.startswith(UPLOADS_PREFIX) and sample.status != S.AUDIO_DELETED
        checks.append(_chk("retention_valid", young and has_audio))
    else:
        for cid in ("consent_effective", "participation_effective", "student_adult", "ai_training_consent", "teacher_labeling_consent", "recorded_after_policy", "retention_valid"):
            checks.append(_chk(cid, False, "not a student sample"))

    version = await db.get(TrainingDatasetVersion, version_id) if version_id is not None else None
    if version is not None:
        dataset = await db.get(TrainingDataset, version.dataset_id)
        dup = await db.scalar(select(func.count()).select_from(TrainingDatasetMember).where(TrainingDatasetMember.version_id == version.id, TrainingDatasetMember.sample_id == sample.id))
        checks.append(_chk("no_duplicate", not dup))
        checks.append(_chk("version_open", version.status == TrainingDatasetVersionStatus.DRAFT and dataset is not None and dataset.task_type == sample.task_type,
                           f"{version.status.value}; task {'match' if dataset is not None and dataset.task_type == sample.task_type else 'mismatch'}"))
        checks.append(_chk("not_excluded", await svc._exclusion_reason(db, sample) is None))
    else:
        for cid in ("no_duplicate", "version_open", "not_excluded"):
            checks.append(_chk(cid, version_id is None and cid == "no_duplicate", "no dataset version selected"))
    failed = [c["id"] for c in checks if not c["ok"]]
    return {"sample_id": str(sample.id), "version_id": str(version_id) if version_id else None, "eligible": not failed, "failed": failed, "checks": checks}


async def ingest(db: AsyncSession, *, admin: User, sample_id: uuid.UUID, version_id: uuid.UUID) -> dict:
    if admin.role.value != "admin":
        raise DomainError("admin_required", "requires role admin")
    # serialise concurrent ingestions of the SAME sample: the second request waits for the first one's commit, then sees the member and is refused (and audited) instead of hitting a unique violation
    await db.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"ingest:{sample_id}"})
    res = await evaluate(db, sample_id=sample_id, version_id=version_id)
    sample = await db.get(TrainingSample, sample_id)
    base = {"version_id": str(version_id), "failed": res["failed"]}
    if not res["eligible"]:
        db.add(SubmissionEvent(event_type="ingestion_refused", source_record_id=sample.source_record_id if sample else None, sample_id=sample_id, actor_user_id=admin.id, actor_kind="admin", detail=base))
        await db.commit()
        raise DomainError("ingestion_refused", "not ingested: " + ", ".join(res["failed"]))
    latest = await db.scalar(select(TrainingConsent).where(TrainingConsent.source_record_type == svc.RECORD_TYPE, TrainingConsent.source_record_id == sample.source_record_id)
                             .order_by(TrainingConsent.seq.desc()).limit(1))
    member = await svc.add_member(db, admin=admin, version_id=version_id, sample_id=sample_id, commit=False)   # re-validates (service + database trigger)
    db.add(SubmissionEvent(event_type="dataset_ingested", source_record_id=sample.source_record_id, sample_id=sample_id, actor_user_id=admin.id, actor_kind="admin",
                           detail={"version_id": str(version_id), "member_id": str(member.id), "policy_version": latest.policy_version if latest else None,
                                   "policy_sha256": latest.policy_text_sha256 if latest else None, "consent_seq": latest.seq if latest else None}))
    await db.commit()               # the member and its audit event become visible together (or not at all)
    return {"ingested": True, "sample_id": str(sample_id), "version_id": str(version_id), "member_id": str(member.id), "checks": res["checks"]}


async def events_for_sample(db: AsyncSession, sample_id: uuid.UUID) -> list[dict]:
    rows = (await db.scalars(select(SubmissionEvent).where(SubmissionEvent.sample_id == sample_id).order_by(SubmissionEvent.id))).all()
    owner = await db.scalar(select(TrainingSample.owner_user_id).where(TrainingSample.id == sample_id))
    # a student's account id never reaches an Admin screen (actor_kind `student` -> no id); staff ids are shown
    return [{"event": e.event_type, "actor_kind": e.actor_kind, "actor_user_id": str(e.actor_user_id) if (e.actor_user_id and e.actor_kind != "student" and e.actor_user_id != owner) else None,
             "detail": e.detail, "at": e.created_at} for e in rows]
