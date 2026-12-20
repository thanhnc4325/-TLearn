"""Read models for the training-data HTTP layer (lists, details, statistics). Pure reads; every
function returns plain dicts so the routers stay thin.

Privacy rules applied here (not in the UI):
  - a TEACHER viewing a student sample never receives the student's identity;
  - the AI evaluation of a sample is returned only after the viewer's AI-reveal record exists
    (Admins are not scoring blind and always see it);
  - audio is never returned inline, only through the access-checked audio endpoint.
"""

import hashlib
import uuid

from sqlalchemy import String, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    ExternalImportStatus,
    SpeakingSubmissionStatus,
    UserRole,
    TrainingDatasetVersionStatus,
    TrainingSampleStatus,
    TrainingSourceType,
    TrainingTaskType,
)
from app.models.external_import import ExternalDatasetImport, ExternalDatasetRecord
from app.models.identity import ArchivedIdentity
from app.models.teacher_tasks import TeacherTrainingAssignment, TeacherTrainingRecording, TeacherTrainingTask
from app.models.training_claims import TrainingMachineTranscript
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
from app.models.speaking import SpeakingSubmission
from app.models.user import User
from app.services.speaking.exact_scoring import scoring_version_of
from app.services.training_data.policy_service import governance_ready
from app.services.training_data.service import RECORD_TYPE, effective_consent_granted

MAX_PAGE = 100


def _page(page: int, size: int) -> tuple[int, int]:
    size = min(max(size, 1), MAX_PAGE)
    return size, (max(page, 1) - 1) * size


def student_ref(owner_user_id: uuid.UUID | None) -> str | None:
    """A stable, non-reversible reference for a student (Admin screens): enough to tell two samples of the same student apart, never the account id, e-mail or name."""
    return None if owner_user_id is None else "S-" + hashlib.sha256(f"student-ref:{owner_user_id}".encode()).hexdigest()[:10]


def sample_row(s: TrainingSample, *, admin: bool = False) -> dict:
    out = {"id": str(s.id), "source": s.source_type.value, "task": s.task_type.value, "status": s.status.value,
           "language": s.language, "difficulty": s.difficulty, "created_at": s.created_at,
           "has_transcript": s.original_transcript is not None, "ai_scoring_version": scoring_version_of(s.ai_evaluation) if s.ai_evaluation else None}
    if s.source_type == TrainingSourceType.STUDENT:
        out["student_ref"] = student_ref(s.owner_user_id)   # Admin AND Teacher: an anonymous code only; no account id / e-mail / name for a student's recording
    if admin:
        if s.source_type != TrainingSourceType.STUDENT:
            out["owner_user_id"] = str(s.owner_user_id) if s.owner_user_id else None
            out["source_group"] = s.source_group
    return out


async def overview(db: AsyncSession) -> dict:
    async def count(q):
        return int((await db.scalar(q)) or 0)

    by = {}
    for src, st, n in (await db.execute(select(TrainingSample.source_type, TrainingSample.status, func.count())
                                        .group_by(TrainingSample.source_type, TrainingSample.status))).all():
        by.setdefault(src.value, {})[st.value] = n
    imports = {st.value: n for st, n in (await db.execute(select(ExternalDatasetImport.status, func.count()).group_by(ExternalDatasetImport.status))).all()}
    return {
        "samples_by_source_and_status": by,
        "external_imports_by_status": imports,
        "teacher_tasks_by_status": {st.value: n for st, n in (await db.execute(
            select(TeacherTrainingTask.status, func.count()).group_by(TeacherTrainingTask.status))).all()},
        "datasets": await count(select(func.count()).select_from(TrainingDataset)),
        "locked_versions": await count(select(func.count()).select_from(TrainingDatasetVersion).where(
            TrainingDatasetVersion.status == TrainingDatasetVersionStatus.LOCKED)),
        # G7 (Master 4.2): recordings whose LATEST consent is granted AND effective under the current policy (not a count of historical grant rows)
        "consents_granted_now": (await count(select(func.count()).select_from(
            select(TrainingConsent.source_record_id).distinct().where(func.training_student_consent_effective(TrainingConsent.source_record_id)).subquery()))
            if await governance_ready(db) else 0),
        "exclusions": await count(select(func.count()).select_from(TrainingBenchmarkExclusion)),
        # final-workflow Phase 4: the stage-by-stage counts the Admin needs, straight from the database
        "pipeline": {
            "student_recordings_completed": await count(select(func.count()).select_from(SpeakingSubmission)
                .outerjoin(User, User.id == SpeakingSubmission.user_id).outerjoin(ArchivedIdentity, ArchivedIdentity.principal_id == SpeakingSubmission.user_id)
                .where(func.coalesce(cast(User.role, String), ArchivedIdentity.original_role) == UserRole.STUDENT.value,   # archived students' history still counts
                       SpeakingSubmission.status == SpeakingSubmissionStatus.COMPLETED)),
            "student_samples_awaiting_teacher": by.get("student", {}).get("pending_teacher_review", 0),
            "student_samples_needs_correction": by.get("student", {}).get("needs_correction", 0),
            "student_samples_awaiting_admin": by.get("student", {}).get("pending_admin", 0),
            "student_samples_rejected": by.get("student", {}).get("rejected", 0),
            "student_samples_withdrawn": by.get("student", {}).get("withdrawn", 0),
            "student_samples_approved": by.get("student", {}).get("approved", 0),
            # approved AND the student's consent is effective right now (the minimum for ingestion; D9 / capture time are checked again at ingestion and stay BLOCKED)
            "student_samples_approved_and_consent_effective": (await count(select(func.count()).select_from(TrainingSample).where(
                TrainingSample.source_type == TrainingSourceType.STUDENT, TrainingSample.status == TrainingSampleStatus.APPROVED,
                func.training_student_consent_effective(TrainingSample.source_record_id)))) if await governance_ready(db) else 0,
            "gold_label_proposals": await count(select(func.count()).select_from(TrainingSampleAnnotation).where(
                TrainingSampleAnnotation.kind == "assessment", TrainingSampleAnnotation.payload["gold"].astext == "true")),
        },
    }


async def list_samples(db: AsyncSession, *, source: TrainingSourceType | None = None,
                       status: TrainingSampleStatus | None = None, task: TrainingTaskType | None = None,
                       language: str | None = None, page: int = 1, page_size: int = 20) -> dict:
    size, off = _page(page, page_size)
    q = select(TrainingSample)
    cq = select(func.count()).select_from(TrainingSample)
    for col, val in ((TrainingSample.source_type, source), (TrainingSample.status, status),
                     (TrainingSample.task_type, task), (TrainingSample.language, language)):
        if val is not None:
            q, cq = q.where(col == val), cq.where(col == val)
    rows = (await db.scalars(q.order_by(TrainingSample.created_at.desc(), TrainingSample.id).limit(size).offset(off))).all()
    from app.services.training_data import gold_review

    items = []
    for s in rows:
        item = sample_row(s, admin=True)
        if gold_review.applies(s) and await gold_review.ready(db):
            st = await gold_review.state(db, s)   # so the Admin sees 1/2 reviews before the second Teacher has finished
            item["gold_progress"] = {"stage": st["stage"], "done": st["reviews_done"], "required": st["reviews_required"]}
        items.append(item)
    return {"items": items, "total": int(await db.scalar(cq) or 0),
            "page": max(page, 1), "page_size": size}


async def sample_view(db: AsyncSession, sample: TrainingSample, viewer: User) -> dict:
    """Detail of a sample for a viewer already authorised by `claims.can_access_sample`."""
    admin = viewer.role.value == "admin"
    revealed = admin or bool(await db.scalar(select(TrainingAiReveal.id).where(
        TrainingAiReveal.sample_id == sample.id, TrainingAiReveal.user_id == viewer.id)))
    rq = select(TrainingSampleRevision).where(TrainingSampleRevision.sample_id == sample.id)
    if not admin:
        rq = rq.where(TrainingSampleRevision.author_user_id == viewer.id)  # a teacher sees only their own work
    revs = (await db.scalars(rq.order_by(TrainingSampleRevision.revision_no))).all()
    revisions = []
    for r in revs:
        scores = {d: sc for d, sc in (await db.execute(select(TrainingSampleScore.dimension, TrainingSampleScore.score)
                                                       .where(TrainingSampleScore.revision_id == r.id))).all()}
        revisions.append({"revision_no": r.revision_no, "author": str(r.author_user_id) if admin else "me",
                          "corrected_transcript": r.corrected_transcript, "comment": r.comment,
                          "independent": r.independent, "scores": scores, "created_at": r.created_at})
    aq = select(TrainingSampleAnnotation).where(TrainingSampleAnnotation.sample_id == sample.id)
    if not admin:
        aq = aq.where(TrainingSampleAnnotation.author_user_id == viewer.id)
    annotations = [{"kind": a.kind, "payload": a.payload, "created_at": a.created_at}
                   for a in (await db.scalars(aq.order_by(TrainingSampleAnnotation.created_at))).all()]
    # E2E (2026-12-09): the Admin sees WHO (a staff account: Teacher / Admin, never a student) reviewed and WHEN; a Teacher's view stays without reviewer ids
    reviews = [{"stage": r.stage.value, "decision": r.decision.value, "reason": r.reason, "created_at": r.created_at,
                **({"reviewer_user_id": str(r.reviewer_user_id) if r.reviewer_user_id else None} if admin else {})}
               for r in (await db.scalars(select(TrainingSampleReview).where(TrainingSampleReview.sample_id == sample.id)
                                          .order_by(TrainingSampleReview.created_at))).all()]
    machine = [{"engine": m.engine, "engine_version": m.engine_version, "transcript": m.transcript, "created_at": m.created_at}
               for m in (await db.scalars(select(TrainingMachineTranscript).where(TrainingMachineTranscript.sample_id == sample.id)
                                          .order_by(TrainingMachineTranscript.created_at))).all()]
    out = {**sample_row(sample, admin=admin), "original_transcript": sample.original_transcript,
           "machine_transcripts": machine,
           "context": sample.context, "revisions": revisions, "annotations": annotations, "reviews": reviews,
           "ai_evaluation_locked": not revealed, "ai_evaluation": sample.ai_evaluation if revealed else None,
           "ai_scoring_version": scoring_version_of(sample.ai_evaluation) if sample.ai_evaluation else None,
           "ai_model": (sample.ai_model_snapshot or {}).get("model_ref") if revealed else None,
           "audio_url": f"/{'admin' if admin else 'teacher'}/training-data/samples/{sample.id}/audio"}
    if sample.source_type == TrainingSourceType.STUDENT:
        latest = await db.scalar(select(TrainingConsent).where(
            TrainingConsent.source_record_type == RECORD_TYPE, TrainingConsent.source_record_id == sample.source_record_id)
            .order_by(TrainingConsent.seq.desc()).limit(1))
        out["consent"] = ({"status": latest.status.value, "at": latest.created_at, "policy_version": latest.policy_version}
                          if latest else None)
        from app.services.capture import status as capture_status

        out["capture"] = await capture_status.for_submission(db, sample.source_record_id)   # integrity and speaker identity are reported separately; identity is always unverified
        if admin:
            out.update(await _admin_student_extras(db, sample, latest))
    from app.services.training_data import gold_review

    if gold_review.applies(sample) and await gold_review.ready(db):
        if admin:
            out["gold"] = await gold_review.admin_view(db, sample)
        else:
            st = await gold_review.state(db, sample)
            out["gold"] = gold_review.public_state(st)
            out["gold"]["i_reviewed"] = any(r.reviewer_user_id == viewer.id for r in st["_reviews"])
            if st["stage"] == "needs_adjudication" and not out["gold"]["i_reviewed"]:
                out["gold"]["adjudication"] = await gold_review.adjudicator_view(db, sample)   # the adjudicator sees both labels (anonymised), never the AI result
    return out


async def _admin_student_extras(db: AsyncSession, sample: TrainingSample, latest: TrainingConsent | None) -> dict:
    """What the Admin needs to judge dataset eligibility of a student sample: consent / policy references, adult status, capture-time verification, dataset memberships and the audit trail.
    Nothing that identifies the student."""
    from app.services.training_data import ingestion_service, participation_service, policy_service

    sub = await db.get(SpeakingSubmission, sample.source_record_id)
    pol = await policy_service.get_policy(db, "student", latest.policy_version) if latest is not None else None
    part_row = await participation_service.latest(db, sample.owner_user_id) if sample.owner_user_id else None
    captured_at = await policy_service.student_capture_time(db, sample.source_record_id)
    after = bool(captured_at is not None and pol is not None and pol.approved_at is not None and captured_at >= pol.approved_at)
    members = (await db.scalars(select(TrainingDatasetMember).where(TrainingDatasetMember.sample_id == sample.id))).all()
    return {
        "consent_reference": ({"seq": latest.seq, "status": latest.status.value, "policy_version": latest.policy_version, "policy_sha256": latest.policy_text_sha256,
                               "effective": await effective_consent_granted(db, sample.source_record_id)} if latest else None),
        "participation_reference": ({"seq": part_row.seq, "decision": part_row.status.value, "source": part_row.source, "at": part_row.created_at} if part_row else None),
        "adult_status": await policy_service.adult_status(db, sample.owner_user_id) if sample.owner_user_id else "unknown",
        "capture_verification": {"status": "recorded_after_policy_approval" if after else ("not_verified_untrusted_capture_time" if captured_at is None else "recorded_before_policy_approval"),
                                 "basis": "trusted_capture_time" if captured_at is not None else "none",
                                 "captured_at": captured_at, "server_received_at": sub.submitted_at if sub else None, "policy_approved_at": pol.approved_at if pol else None},
        "dataset_memberships": [{"version_id": str(m.version_id), "split": m.split.value if m.split else None} for m in members],
        "submission_events": await ingestion_service.events_for_sample(db, sample.id),
    }


# ---- external imports ----------------------------------------------------------------------------


def import_row(i: ExternalDatasetImport) -> dict:
    return {"id": str(i.id), "name": i.name, "provider": i.provider, "dataset_version": i.dataset_version,
            "language": i.language, "task": i.intended_task.value, "status": i.status.value,
            "license_name": i.license_name, "usage_rights": i.usage_rights, "legal_basis": i.legal_basis,
            "license_reviewed": i.license_reviewed, "description": i.description, "source_reference": i.source_reference,
            "package_sha256": i.package_sha256, "stats": i.stats, "validation_error": i.validation_error,
            "created_by": str(i.created_by), "created_at": i.created_at,
            "reviewed_by": str(i.reviewed_by) if i.reviewed_by else None, "reviewed_at": i.reviewed_at,
            "review_notes": i.review_notes}


async def list_imports(db: AsyncSession, *, status: ExternalImportStatus | None = None, page: int = 1,
                       page_size: int = 20) -> dict:
    size, off = _page(page, page_size)
    q, cq = select(ExternalDatasetImport), select(func.count()).select_from(ExternalDatasetImport)
    if status is not None:
        q, cq = q.where(ExternalDatasetImport.status == status), cq.where(ExternalDatasetImport.status == status)
    rows = (await db.scalars(q.order_by(ExternalDatasetImport.created_at.desc(), ExternalDatasetImport.id).limit(size).offset(off))).all()
    return {"items": [import_row(r) for r in rows], "total": int(await db.scalar(cq) or 0), "page": max(page, 1), "page_size": size}


async def import_detail(db: AsyncSession, import_id: uuid.UUID) -> dict | None:
    imp = await db.get(ExternalDatasetImport, import_id)
    if imp is None:
        return None
    approved_samples = int(await db.scalar(select(func.count()).select_from(ExternalDatasetRecord).where(
        ExternalDatasetRecord.import_id == import_id, ExternalDatasetRecord.sample_id.is_not(None))) or 0)
    timeline = [{"event": "created", "at": imp.created_at, "by": str(imp.created_by)}]
    if imp.reviewed_at:
        timeline.append({"event": imp.status.value, "at": imp.reviewed_at, "by": str(imp.reviewed_by),
                         "notes": imp.review_notes})
    return {**import_row(imp), "approved_samples": approved_samples, "timeline": timeline}


# ---- teacher tasks -------------------------------------------------------------------------------


def task_row(t: TeacherTrainingTask) -> dict:
    return {"id": str(t.id), "title": t.title, "instructions": t.instructions, "kind": t.task_kind.value,
            "reference_text": t.reference_text, "language": t.language, "difficulty": t.difficulty,
            "training_task": t.training_task_type.value, "evaluation_requirements": t.evaluation_requirements,
            "required_recordings": t.required_recordings, "deadline": t.deadline, "status": t.status.value,
            "created_at": t.created_at, "published_at": t.published_at}


async def list_tasks(db: AsyncSession, *, status=None, page: int = 1, page_size: int = 20) -> dict:
    size, off = _page(page, page_size)
    q, cq = select(TeacherTrainingTask), select(func.count()).select_from(TeacherTrainingTask)
    if status is not None:
        q, cq = q.where(TeacherTrainingTask.status == status), cq.where(TeacherTrainingTask.status == status)
    rows = (await db.scalars(q.order_by(TeacherTrainingTask.created_at.desc(), TeacherTrainingTask.id).limit(size).offset(off))).all()
    return {"items": [task_row(r) for r in rows], "total": int(await db.scalar(cq) or 0), "page": max(page, 1), "page_size": size}


async def my_recordings(db: AsyncSession, *, teacher: User, task_id: uuid.UUID) -> list[dict]:
    rows = (await db.execute(
        select(TeacherTrainingRecording, TrainingSample)
        .join(TeacherTrainingAssignment, TeacherTrainingAssignment.id == TeacherTrainingRecording.assignment_id)
        .join(TrainingSample, TrainingSample.id == TeacherTrainingRecording.sample_id)
        .where(TeacherTrainingAssignment.task_id == task_id, TeacherTrainingAssignment.teacher_user_id == teacher.id)
        .order_by(TeacherTrainingRecording.recording_no))).all()
    return [{"recording_no": r.recording_no, "sample_id": str(s.id), "status": s.status.value,
             "has_transcript": s.original_transcript is not None, "created_at": s.created_at} for r, s in rows]


# ---- approved pool / datasets --------------------------------------------------------------------


async def list_datasets(db: AsyncSession) -> list[dict]:
    out = []
    for d in (await db.scalars(select(TrainingDataset).order_by(TrainingDataset.created_at.desc()))).all():
        versions = (await db.scalars(select(TrainingDatasetVersion).where(TrainingDatasetVersion.dataset_id == d.id)
                                     .order_by(TrainingDatasetVersion.version_no))).all()
        out.append({"id": str(d.id), "name": d.name, "task": d.task_type.value, "description": d.description,
                    "created_at": d.created_at,
                    "versions": [{"id": str(v.id), "version_no": v.version_no, "status": v.status.value,
                                  "member_count": v.member_count, "content_sha256": v.content_sha256,
                                  "locked_at": v.locked_at} for v in versions]})
    return out


async def version_detail(db: AsyncSession, version_id: uuid.UUID, *, page: int = 1, page_size: int = 50) -> dict | None:
    v = await db.get(TrainingDatasetVersion, version_id)
    if v is None:
        return None
    d = await db.get(TrainingDataset, v.dataset_id)
    size, off = _page(page, page_size)
    members = (await db.scalars(select(TrainingDatasetMember).where(TrainingDatasetMember.version_id == version_id)
                                .order_by(TrainingDatasetMember.created_at, TrainingDatasetMember.id).limit(size).offset(off))).all()
    stats = {}
    for src, split, n in (await db.execute(select(TrainingDatasetMember.source_type, TrainingDatasetMember.split, func.count())
                                           .where(TrainingDatasetMember.version_id == version_id)
                                           .group_by(TrainingDatasetMember.source_type, TrainingDatasetMember.split))).all():
        stats.setdefault(src.value, {})[split.value if split else "unassigned"] = n
    total = int(await db.scalar(select(func.count()).select_from(TrainingDatasetMember).where(
        TrainingDatasetMember.version_id == version_id)) or 0)
    withdrawn = int(await db.scalar(select(func.count()).select_from(TrainingDatasetMember).join(
        TrainingSample, TrainingSample.id == TrainingDatasetMember.sample_id).where(
        TrainingDatasetMember.version_id == version_id, TrainingSample.status == TrainingSampleStatus.WITHDRAWN)) or 0)
    return {"id": str(v.id), "dataset": {"id": str(d.id), "name": d.name, "task": d.task_type.value},
            "version_no": v.version_no, "status": v.status.value, "seed": v.seed, "split_ratios": v.split_ratios,
            "member_count": v.member_count, "content_sha256": v.content_sha256, "locked_at": v.locked_at,
            "stats_by_source_and_split": stats, "total_members": total, "members_with_withdrawn_consent": withdrawn,
            "members": [{"sample_id": str(m.sample_id), "source": m.source_type.value,
                         "split": m.split.value if m.split else None,
                         # a student's group id embeds the account id: the Admin screen shows a stable anonymous reference instead
                         "source_group": ("S-" + hashlib.sha256(f"student-group:{m.source_group}".encode()).hexdigest()[:10]) if m.source_type == TrainingSourceType.STUDENT else m.source_group}
                        for m in members],
            "page": max(page, 1), "page_size": size}


async def list_exclusions(db: AsyncSession) -> list[dict]:
    return [{"id": str(e.id), "kind": e.kind, "value": e.value, "reason": e.reason, "created_at": e.created_at}
            for e in (await db.scalars(select(TrainingBenchmarkExclusion).order_by(TrainingBenchmarkExclusion.created_at.desc()))).all()]
