import uuid

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_active_user, require_active_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.speaking import (
    PronunciationResultOut,
    SpeakingSubmissionHistoryPageOut,
    SpeakingSubmissionOut,
    SpeakingSubmissionStatusOut,
)
from app.services import speaking_service

router = APIRouter(tags=["speaking"])


@router.post(
    "/speaking/submissions",
    response_model=SpeakingSubmissionStatusOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_speaking_submission(
    topic: str = Form(...),
    lesson_id: uuid.UUID | None = Form(None),
    # Additive, optional — every pre-existing caller that never sends these
    # keeps working unchanged; a submission must not require either to
    # preserve the free-topic flow (LOCAL-SPEAKUP-INTEGRATION Phase F2).
    sentence_id: uuid.UUID | None = Form(None),
    question_id: uuid.UUID | None = Form(None),
    audio_file: UploadFile = File(...),
    # Additive, optional: the ONLY model-related client input. Absent = the unchanged legacy path. Present = flag-gated, validated server-side
    # (unknown/ineligible/disabled options are refused, never ignored or substituted).
    model_option_id: str | None = Form(None, max_length=64),
    db: AsyncSession = Depends(get_db),
    # "Other Student feature" (single-shot pronunciation practice, distinct
    # from the AI Speaking Partner exception) -- gated by account
    # activation, unlike speaking_sessions.py.
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> SpeakingSubmissionStatusOut:
    if model_option_id is not None:
        from app.services.speaking import ai_scoring_service

        await ai_scoring_service.resolve_for_submit(db, current_user, model_option_id)
    return await speaking_service.create_submission(
        db,
        user=current_user,
        topic=topic,
        lesson_id=lesson_id,
        file=audio_file,
        sentence_id=sentence_id,
        question_id=question_id,
        model_option_id=model_option_id,
    )


# Registered BEFORE "/speaking/submissions/{submission_id}" below would not
# matter for FastAPI's routing (it matches "/history" as a literal segment,
# never confusing it with the {submission_id} UUID path param), but kept
# here first for readability — list before detail, matching other routers.
@router.get("/speaking/submissions/history", response_model=SpeakingSubmissionHistoryPageOut)
async def list_speaking_submission_history(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> SpeakingSubmissionHistoryPageOut:
    return await speaking_service.list_submissions_for_user(
        db, user=current_user, page=page, page_size=page_size
    )


@router.get("/speaking/submissions/{submission_id}", response_model=SpeakingSubmissionOut)
async def get_speaking_submission(
    submission_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> SpeakingSubmissionOut:
    return await speaking_service.get_submission(
        db, submission_id=submission_id, user=current_user
    )


# EXPERIMENTAL (LOCAL-PRONUNCIATION-PROTOTYPE) — never 404s for "nothing to
# show yet" (feature disabled, not computed, no reference text); those are
# all `status` values on the 200 response body instead. Still 404/403s for
# a genuinely missing/unauthorized submission, same as the endpoint above.
@router.get(
    "/speaking/submissions/{submission_id}/pronunciation",
    response_model=PronunciationResultOut,
)
async def get_speaking_pronunciation_result(
    submission_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> PronunciationResultOut:
    return await speaking_service.get_pronunciation_result(
        db, submission_id=submission_id, user=current_user
    )
