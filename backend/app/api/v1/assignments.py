import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_active_user, require_active_role
from app.db.session import get_db
from app.models.enums import AssignmentType, UserRole
from app.models.user import User
from app.schemas.assignment import (
    AssignmentCreate,
    AssignmentOut,
    GradingResultOut,
    OverrideScoreRequest,
    SubmissionOut,
    SubmitQuizRequest,
    SubmitWritingRequest,
    TeacherSubmissionListItemOut,
)
from app.services import assignment_service

router = APIRouter(tags=["assignments"])


@router.get("/assignments", response_model=list[AssignmentOut])
async def list_assignments(
    lesson_id: uuid.UUID | None = None,
    course_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> list[AssignmentOut]:
    return await assignment_service.list_assignments(
        db, user=current_user, lesson_id=lesson_id, course_id=course_id
    )


@router.post("/assignments", response_model=AssignmentOut)
async def create_assignment(
    payload: AssignmentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> AssignmentOut:
    return await assignment_service.create_assignment(db, user=current_user, payload=payload)


@router.get("/assignments/{assignment_id}", response_model=AssignmentOut)
async def get_assignment(
    assignment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> AssignmentOut:
    return await assignment_service.get_assignment(
        db, assignment_id=assignment_id, user=current_user
    )


@router.post("/assignments/{assignment_id}/submit", response_model=SubmissionOut)
async def submit_assignment(
    assignment_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> SubmissionOut:
    """One URL, three request shapes — matches the frontend's own documented
    contract (assignments.service.ts: "Multipart for audio, JSON for
    text/quiz"). The assignment's type decides how the body is parsed."""
    assignment = await assignment_service.get_assignment_or_404(db, assignment_id)

    if assignment.type == AssignmentType.SPEAKING:
        form = await request.form()
        file = form.get("audio_file")
        if file is None or isinstance(file, str):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Thiếu file âm thanh (audio_file)."
            )
        return await assignment_service.submit_speaking(
            db, user=current_user, assignment_id=assignment_id, file=file
        )

    body = await request.json()
    if assignment.type == AssignmentType.WRITING:
        payload = SubmitWritingRequest.model_validate(body)
        return await assignment_service.submit_writing(
            db, user=current_user, assignment_id=assignment_id, payload=payload
        )

    quiz_payload = SubmitQuizRequest.model_validate(body)
    return await assignment_service.submit_quiz(
        db, user=current_user, assignment_id=assignment_id, payload=quiz_payload
    )


@router.get("/submissions/{submission_id}/result", response_model=SubmissionOut)
async def get_submission_result(
    submission_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> SubmissionOut:
    return await assignment_service.get_submission_result(
        db, submission_id=submission_id, user=current_user
    )


@router.get(
    "/assignments/{assignment_id}/submissions", response_model=list[TeacherSubmissionListItemOut]
)
async def list_assignment_submissions(
    assignment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> list[TeacherSubmissionListItemOut]:
    return await assignment_service.list_submissions_for_assignment(
        db, assignment_id=assignment_id, user=current_user
    )


@router.patch("/submissions/{submission_id}/override", response_model=GradingResultOut)
async def override_submission_score(
    submission_id: uuid.UUID,
    payload: OverrideScoreRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> GradingResultOut:
    return await assignment_service.override_score(
        db, user=current_user, submission_id=submission_id, payload=payload
    )
