"""Model-selectable AI scoring endpoints (production program, Phases 2-6). EVERY route is flag-gated and answers 404 `feature_disabled` while its flag is off
(see core/ai_scoring_flags.py; all flags default OFF). The client only ever sends an option id; identity, eligibility, quota and authorisation are server-side."""

import uuid

from fastapi import APIRouter, Depends, File, Form, Header, UploadFile, status
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ai_scoring_flags import get_flags
from app.core.deps import get_current_active_user, require_active_role
from app.core.rate_limit import get_ai_quota_usage
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.common import CamelModel
from app.schemas.speaking import SpeakingSubmissionStatusOut
from app.services import speaking_service
from app.services.speaking import ai_scoring_service as ai

router = APIRouter(tags=["speaking-ai"])


class ModelOptionOut(CamelModel):
    option_id: str
    display_name: str
    label: str
    badge: str | None
    selectable: bool
    disabled_reason: str | None = None
    recommended: bool = False


class ModelOptionsOut(CamelModel):
    """Only options the caller may actually choose (ineligible ones are never listed). `recommended_available` tells the UI whether the recommended deployed model can be used right now."""

    options: list[ModelOptionOut]
    recommended_available: bool = False


class EvaluationModelOut(CamelModel):
    """The model that REALLY produced a stored evaluation (read from the persisted run, never inferred from today's serving model)."""

    run_kind: str
    label: str
    model_ref: str | None
    version_label: str | None
    digest_short: str | None
    completed_at: str | None


class RescoreIn(CamelModel):
    model_option_id: str | None = Field(default=None, max_length=64)


class RescoreOut(CamelModel):
    run_id: str
    correlation_id: str
    kind: str
    option_id: str
    version_label: str
    artifact_digest: str
    evaluation: dict
    quota_charged: bool
    latency_ms: int
    authorized_by: str


class ShareIn(CamelModel):
    teacher_id: uuid.UUID
    days: int = Field(default=7, ge=1, le=ai.MAX_SHARE_DAYS)


@router.get("/speaking/ai/models", response_model=ModelOptionsOut)
async def list_models(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)) -> ModelOptionsOut:
    opts = await ai.list_options(db, current_user)
    return ModelOptionsOut(options=[ModelOptionOut(option_id=o.option_id, display_name=o.display_name, label=o.label, badge=o.badge, selectable=o.selectable,
                                                    disabled_reason=o.disabled_reason, recommended=o.recommended) for o in opts],
                           recommended_available=any(o.recommended for o in opts))


@router.get("/speaking/submissions/{submission_id}/evaluation-model", response_model=EvaluationModelOut | None)
async def get_evaluation_model(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_active_user)) -> EvaluationModelOut | None:
    """M-G4: the model, version and digest that actually scored THIS submission (original / teacher self-score). `null` for submissions scored by the legacy path (no persisted run)."""
    data = await ai.get_evaluation_model(db, current_user, submission_id)
    return EvaluationModelOut(**data) if data else None


@router.post("/teacher/speaking/self-submissions", response_model=SpeakingSubmissionStatusOut, status_code=status.HTTP_201_CREATED)
async def create_teacher_self_submission(
    topic: str = Form(..., max_length=500),
    model_option_id: str | None = Form(None, max_length=64),
    audio_file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER)),
) -> SpeakingSubmissionStatusOut:
    """Teacher scores their OWN audio. Never creates a course/grade/progress record; shares the teacher's single 50/day counter with re-scoring."""
    ai._require(get_flags().can_teacher_self_score)
    await ai.resolve_for_submit(db, current_user, model_option_id)          # early rejection, before the audio is stored
    used, limit = await get_ai_quota_usage(str(current_user.id))
    if used >= limit:
        raise ai._http(status.HTTP_429_TOO_MANY_REQUESTS, "quota_exhausted", f"Bạn đã đạt giới hạn {limit} lượt chấm AI hôm nay.")
    return await speaking_service.create_submission(db, user=current_user, topic=topic, lesson_id=None, file=audio_file, model_option_id=model_option_id, run_kind="teacher_self")


@router.post("/teacher/speaking/submissions/{submission_id}/rescores", response_model=RescoreOut, status_code=status.HTTP_201_CREATED)
async def rescore_submission(
    submission_id: uuid.UUID,
    body: RescoreIn,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> RescoreOut:
    out = await ai.rescore_submission(db, actor=current_user, submission_id=submission_id, option_id=body.model_option_id, idempotency_key=idempotency_key)
    return RescoreOut(run_id=out.run_id, correlation_id=out.correlation_id, kind=out.kind, option_id=out.option_id, version_label=out.version_label,
                      artifact_digest=out.artifact_digest, evaluation=out.evaluation, quota_charged=out.quota_charged, latency_ms=out.latency_ms, authorized_by=out.authorized_by)


@router.get("/teacher/speaking/submissions/{submission_id}/rescores")
async def list_rescores(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN))) -> list[dict]:
    return await ai.list_rescores(db, actor=current_user, submission_id=submission_id)


@router.get("/speaking/submissions/{submission_id}/teacher-rescores")
async def my_teacher_rescores(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(require_active_role(UserRole.STUDENT))) -> list[dict]:
    """O-12: the student's own submission only; results of teacher-initiated re-scores, clearly separate from the original evaluation."""
    return await ai.list_rescores_for_student(db, student=current_user, submission_id=submission_id)


@router.get("/teacher/speaking/shared-with-me")
async def shared_with_me(db: AsyncSession = Depends(get_db), current_user: User = Depends(require_active_role(UserRole.TEACHER))) -> list[dict]:
    return await ai.list_shared_with_teacher(db, teacher=current_user)


@router.get("/speaking/share-teachers")
async def share_teachers(db: AsyncSession = Depends(get_db), current_user: User = Depends(require_active_role(UserRole.STUDENT))) -> list[dict]:
    return await ai.list_share_teachers(db, student=current_user)


@router.get("/speaking/shares")
async def my_shares(db: AsyncSession = Depends(get_db), current_user: User = Depends(require_active_role(UserRole.STUDENT))) -> list[dict]:
    return await ai.list_my_shares(db, student=current_user)


@router.post("/speaking/submissions/{submission_id}/shares", status_code=status.HTTP_201_CREATED)
async def share_submission(submission_id: uuid.UUID, body: ShareIn, db: AsyncSession = Depends(get_db),
                           current_user: User = Depends(require_active_role(UserRole.STUDENT))) -> dict:
    return await ai.create_share(db, student=current_user, submission_id=submission_id, teacher_id=body.teacher_id, days=body.days)


@router.delete("/speaking/shares/{share_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_share(share_id: uuid.UUID, db: AsyncSession = Depends(get_db), current_user: User = Depends(require_active_role(UserRole.STUDENT))) -> None:
    await ai.revoke_share(db, student=current_user, share_id=share_id)
