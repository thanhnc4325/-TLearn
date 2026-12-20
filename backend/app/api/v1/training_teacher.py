"""Training-data Teacher API (FEATURE-FLAGGED, default OFF -- see router.py).

A teacher can only reach (1) tasks ASSIGNED to them, (2) their OWN recordings, and (3) student samples
they have CLAIMED from the metadata-only queue. Every other id answers 404 (existence is not revealed).
Blind scoring is enforced here: the AI result of a sample is withheld until the teacher's independent
scores are recorded and they explicitly reveal it.
"""

import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.training_http import audio_response, call
from app.core.config import get_settings
from app.core.deps import require_active_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.training_data import TrainingAiReveal, TrainingSample
from app.models.user import User
from app.schemas.training_data import AdjudicationRequest, AnnotationRequest, ConsentRequest, LabelingConsentRequest, RejectRequest, RevisionRequest
from app.services.training_data import claims, queries
from app.services.training_data import labeling_consent_service as labeling
from app.services.training_data import service as svc
from app.services.training_data import staff_consent_service as staff
from app.services.training_data import teacher_queue
from app.services.training_data import teacher_task_service as tts
from app.services.training_data.audio_store import CHUNK, resolve_audio_path, training_root
from app.services.training_data.domain import DomainError

router = APIRouter(prefix="/teacher/training-data", tags=["training-data-teacher"])


def _teacher():  # noqa: ANN202
    return Depends(require_active_role(UserRole.TEACHER))


def _404(what: str = "mục") -> HTTPException:
    return HTTPException(status_code=404, detail=f"Không tìm thấy {what}.")


async def _authorised_sample(db: AsyncSession, teacher: User, sample_id: uuid.UUID, *, audio: bool = False) -> TrainingSample:
    s = await db.get(TrainingSample, sample_id)
    if s is None or not await claims.can_access_sample(db, teacher, s, audio=audio):
        raise _404("mẫu")
    return s


# ---- Staff consent (Master 4.2, D10): the teacher's own consent for task recordings, separate from any student consent -------


@router.get("/staff-consent")
async def staff_consent_status(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, staff.status(db, user=teacher))


@router.get("/staff-consent/history")
async def staff_consent_history(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, staff.history(db, user=teacher))


@router.put("/staff-consent")
async def staff_consent_grant(payload: ConsentRequest, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, staff.grant(db, user=teacher, acknowledged=payload.acknowledged, policy_version=payload.policy_version, policy_sha256=payload.policy_sha256))


@router.post("/staff-consent/decline")
async def staff_consent_decline(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, staff.decline(db, user=teacher))


@router.delete("/staff-consent")
async def staff_consent_withdraw(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, staff.withdraw(db, user=teacher))


# ---- Teacher participation consent for the AI data-labelling programme (E2E 2026-12-09) ------------------------------------
# Asked once on the "Dữ liệu huấn luyện" page; stored in `user_consents` (type teacher_labeling) + an audit event. Without it the student queue is empty and
# every student sample is refused (see claims.py). It never replaces a student consent. Separate from the staff consent above (own task recordings).


@router.get("/labeling-consent")
async def labeling_consent_status(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, labeling.status(db, user=teacher))


@router.get("/labeling-consent/history")
async def labeling_consent_history(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, labeling.history(db, user=teacher))


@router.put("/labeling-consent")
async def labeling_consent_grant(payload: LabelingConsentRequest, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, labeling.grant(db, user=teacher, acknowledged=payload.acknowledged, version=payload.version, sha256=payload.sha256))


@router.post("/labeling-consent/decline")
async def labeling_consent_decline(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, labeling.decline(db, user=teacher))


@router.delete("/labeling-consent")
async def labeling_consent_withdraw(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, labeling.withdraw(db, user=teacher))


# ---- Teacher Training Data: assigned tasks and recordings -------------------------------------------


@router.get("/tasks")
async def my_tasks(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    rows = await call(db, tts.list_tasks_for_teacher(db, teacher=teacher))
    return [{**r, "task_id": str(r["task_id"])} for r in rows]


@router.get("/tasks/{task_id}")
async def my_task(task_id: uuid.UUID, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    t = await call(db, tts.get_task_for_teacher(db, teacher=teacher, task_id=task_id))
    out = queries.task_row(t)
    out["recordings"] = await queries.my_recordings(db, teacher=teacher, task_id=task_id)
    return out


@router.post("/tasks/{task_id}/recordings", status_code=status.HTTP_201_CREATED)
async def submit_recording(task_id: uuid.UUID, audio: UploadFile = File(...), teacher: User = _teacher(),
                           db: AsyncSession = Depends(get_db)) -> dict:
    max_bytes = get_settings().max_audio_upload_size_mb * 1024 * 1024
    data = await audio.read(max_bytes + 1)  # never read more than the limit + 1 byte into memory
    rec = await call(db, tts.submit_recording_upload(db, teacher=teacher, task_id=task_id, filename=audio.filename or "",
                                                     data=data, max_bytes=max_bytes, storage_root=training_root()))
    return {"recording_no": rec.recording_no, "sample_id": str(rec.sample_id), "status": "pending_teacher_review"}


# ---- Student Training Data: metadata-only queue + claims ----------------------------------------------


@router.get("/queue-overview")
async def queue_overview(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    """Consent & labeling workflow (2026-12-14): participation status + section counts + WHY the queue is empty (stable code). Read-only."""
    return await call(db, teacher_queue.overview(db, teacher=teacher))


@router.get("/student-queue")
async def student_queue(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                        teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    rows = await call(db, claims.list_queue(db, teacher=teacher, limit=limit, offset=offset))
    return [{**r, "sample_id": str(r["sample_id"])} for r in rows]


@router.post("/student-queue/{sample_id}/claim", status_code=status.HTTP_201_CREATED)
async def claim(sample_id: uuid.UUID, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    c = await call(db, claims.claim_sample(db, teacher=teacher, sample_id=sample_id))
    return {"sample_id": str(c.sample_id), "claimed_at": c.claimed_at}


@router.get("/my-reviews")
async def my_reviews(status_filter: str | None = Query(None, alias="status"), limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                     teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    rows = await call(db, claims.my_reviews(db, teacher=teacher, status=status_filter, limit=limit, offset=offset))
    return [{**r, "sample_id": str(r["sample_id"])} for r in rows]


@router.get("/claims")
async def my_claims(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    rows = await claims.my_claims(db, teacher=teacher)
    return [{**r, "sample_id": str(r["sample_id"])} for r in rows]


@router.post("/samples/{sample_id}/release")
async def release(sample_id: uuid.UUID, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    await call(db, claims.release_claim(db, user=teacher, sample_id=sample_id))
    return {"ok": True}


# ---- Review (both sources share these rules) ------------------------------------------------------------


@router.get("/samples/{sample_id}")
async def get_sample(sample_id: uuid.UUID, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    s = await _authorised_sample(db, teacher, sample_id)
    return await queries.sample_view(db, s, teacher)


@router.get("/samples/{sample_id}/audio")
async def sample_audio(sample_id: uuid.UUID, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)):  # noqa: ANN201
    s = await _authorised_sample(db, teacher, sample_id, audio=True)
    try:
        return audio_response(resolve_audio_path(s.audio_ref))
    except DomainError as exc:
        raise _404("âm thanh") from exc


@router.post("/samples/{sample_id}/revisions", status_code=status.HTTP_201_CREATED)
async def add_revision(sample_id: uuid.UUID, payload: RevisionRequest, teacher: User = _teacher(),
                       db: AsyncSession = Depends(get_db)) -> dict:
    s = await _authorised_sample(db, teacher, sample_id)
    if payload.independent:
        revealed = await db.scalar(select(TrainingAiReveal.id).where(
            TrainingAiReveal.sample_id == s.id, TrainingAiReveal.user_id == teacher.id))
        if revealed is not None:
            raise HTTPException(status_code=409, detail="Không thể ghi điểm độc lập sau khi đã xem kết quả AI.")
    rev = await call(db, svc.save_revision(db, sample_id=sample_id, author=teacher,
                                           corrected_transcript=payload.corrected_transcript, scores=payload.scores,
                                           comment=payload.comment, independent=payload.independent))
    return {"revision_no": rev.revision_no, "independent": rev.independent}


@router.post("/samples/{sample_id}/annotations", status_code=status.HTTP_201_CREATED)
async def add_annotation(sample_id: uuid.UUID, payload: AnnotationRequest, teacher: User = _teacher(),
                         db: AsyncSession = Depends(get_db)) -> dict:
    await _authorised_sample(db, teacher, sample_id)
    a = await call(db, svc.add_annotation(db, sample_id=sample_id, author=teacher, kind=payload.kind, payload=payload.payload))
    return {"id": str(a.id), "kind": a.kind}


@router.post("/samples/{sample_id}/reveal-ai")
async def reveal_ai(sample_id: uuid.UUID, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    """Shows the AI result -- only after this teacher recorded complete independent scores."""
    await _authorised_sample(db, teacher, sample_id)
    ai = await call(db, svc.reveal_ai_result(db, sample_id=sample_id, user=teacher))
    return {"ai_evaluation": ai}


@router.post("/samples/{sample_id}/resume")
async def resume_review(sample_id: uuid.UUID, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    """Reopen a sample the Admin sent back for corrections."""
    await _authorised_sample(db, teacher, sample_id)
    s = await call(db, svc.teacher_resume(db, sample_id=sample_id, teacher=teacher))
    return {"id": str(s.id), "status": s.status.value}


@router.post("/samples/{sample_id}/reject")
async def reject_sample(sample_id: uuid.UUID, payload: RejectRequest, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    """The claiming teacher declines an unsuitable recording (reason required). It never becomes an approved sample; the Admin can still see the rejection and the reason."""
    await _authorised_sample(db, teacher, sample_id)
    s = await call(db, svc.teacher_reject(db, sample_id=sample_id, teacher=teacher, reason=payload.reason))
    return {"id": str(s.id), "status": s.status.value}


@router.post("/samples/{sample_id}/submit")
async def submit_to_admin(sample_id: uuid.UUID, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    await _authorised_sample(db, teacher, sample_id)
    s = await call(db, svc.teacher_submit(db, sample_id=sample_id, teacher=teacher))
    from app.services.training_data import gold_review

    return {"id": str(s.id), "status": s.status.value, "gold": gold_review.public_state(await gold_review.state(db, s))}


@router.post("/samples/{sample_id}/adjudication")
async def adjudicate(sample_id: uuid.UUID, payload: AdjudicationRequest, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    """Round 14 (decision B): a THIRD Teacher (not one of the two reviewers, not the owner) resolves a disagreement with final scores and a rationale. The sample then goes to the Admin."""
    from app.services.training_data import gold_review

    await _authorised_sample(db, teacher, sample_id)
    s = await call(db, gold_review.adjudicate(db, sample_id=sample_id, teacher=teacher, final_scores=payload.scores,
                                              final_transcript=payload.corrected_transcript, rationale=payload.rationale))
    return {"id": str(s.id), "status": s.status.value}


_ = CHUNK  # re-exported helper constant kept for symmetry with the admin router
