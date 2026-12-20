"""Consent & labeling workflow (2026-12-14): the Teacher's queue page in one READ-ONLY answer: participation status, the three sections
("Bản ghi tôi đang nhận", "Hàng đợi chờ review", "Lịch sử review của tôi") as counts, and WHY the queue is empty when it is.

It changes no rule: what a Teacher may see and claim is still decided by `claims.list_queue` / `claims.claim_sample` (Teacher participation + the
Student's effective per-recording consent + the two-independent-reviews rule). There is no automatic assignment: a Teacher claims a recording.

empty_reason (None when something can be claimed):
  SCHEMA_NOT_READY          the database has no labelling migration
  NOT_PARTICIPATING         the Teacher has not joined (NOT_DECIDED), declined or withdrew: nothing is shown, not even counts
  RECONSENT_REQUIRED        joined under an older programme text: must confirm the current text first
  NO_PENDING_SAMPLES        no Student recording is waiting for review at all
  ALL_PENDING_CLAIMED       recordings are waiting, but each one is currently claimed by another Teacher
  NOTHING_ASSIGNABLE_TO_YOU recordings are waiting, but you already reviewed them / they are yours / they wait for the Admin's gold criteria
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import TrainingSampleStatus, TrainingSourceType
from app.models.training_claims import TrainingReviewClaim
from app.models.training_data import TrainingSample
from app.models.user import User
from app.services.training_data import claims
from app.services.training_data import consent_states as cst
from app.services.training_data.consent_overview import teacher_state
from app.services.training_data.domain import DomainError


async def overview(db: AsyncSession, *, teacher: User) -> dict:
    if teacher.role.value != "teacher":
        raise DomainError("forbidden", "requires role teacher")
    p = await teacher_state(db, teacher.id)
    out = {"participation": p, "my_active_claims": 0, "available_to_claim": 0, "my_reviews": 0, "empty_reason": None, "auto_assignment": False}
    if not p["ready"]:
        out["empty_reason"] = "SCHEMA_NOT_READY"
        return out
    if not p["effective"]:
        out["empty_reason"] = "RECONSENT_REQUIRED" if p["state"] == cst.RECONSENT_REQUIRED else "NOT_PARTICIPATING"
        return out
    out["my_active_claims"] = len(await claims.my_claims(db, teacher=teacher))
    out["my_reviews"] = len(await claims.my_reviews(db, teacher=teacher, limit=200))
    out["available_to_claim"] = len(await claims.list_queue(db, teacher=teacher, limit=100))
    if out["available_to_claim"] == 0:
        pending = select(TrainingSample.id).where(
            TrainingSample.source_type == TrainingSourceType.STUDENT, TrainingSample.status == TrainingSampleStatus.PENDING_TEACHER_REVIEW,
            func.training_student_consent_effective(TrainingSample.source_record_id))
        n_pending = int(await db.scalar(select(func.count()).select_from(pending.subquery())) or 0)
        n_claimed = int(await db.scalar(select(func.count(func.distinct(TrainingReviewClaim.sample_id))).where(
            TrainingReviewClaim.sample_id.in_(pending), TrainingReviewClaim.teacher_user_id != teacher.id, *claims._live())) or 0)   # noqa: SLF001
        if n_pending == 0:
            out["empty_reason"] = "NO_PENDING_SAMPLES"
        elif n_claimed >= n_pending:
            out["empty_reason"] = "ALL_PENDING_CLAIMED"
        else:
            out["empty_reason"] = "NOTHING_ASSIGNABLE_TO_YOU"
    return out
