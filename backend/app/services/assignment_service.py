"""Assignment/Submission business logic — quiz grading is pure rule-based
(no AI, per Requirements §5.6); writing grading delegates to
services/ai/grading_service.py (Gemini); speaking submissions are stored
as PENDING with no result — Step 3 (Vosk + Gemini evaluation) closes that
loop by enqueuing a background job from here (see submit_speaking)."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.datastructures import UploadFile

from app.core.config import get_settings
from app.models.assignment import Assignment, GradingResult, Submission
from app.models.course import Course, Enrollment
from app.models.enums import AssignmentType, SubmissionStatus, UserRole
from app.models.identity import ARCHIVED_LABEL_FALLBACK, ArchivedIdentity
from app.models.lesson import Lesson
from app.models.user import User
from app.schemas.assignment import (
    AssignmentCreate,
    AssignmentOut,
    GradingResultOut,
    OverrideScoreRequest,
    QuizOptionOut,
    QuizQuestionOut,
    RubricItemOut,
    SubmissionOut,
    SubmitQuizRequest,
    SubmitWritingRequest,
    TeacherSubmissionListItemOut,
)
from app.services.speaking import audio_validation
from app.services.storage_service import storage_service

settings = get_settings()

_AUDIO_EXTENSION_ALLOWLIST = {"webm", "wav", "ogg"}


# --- permissions --------------------------------------------------------------------


async def _get_course_for_lesson(db: AsyncSession, lesson_id: uuid.UUID) -> tuple[Lesson, Course]:
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy bài học.")
    course = await db.get(Course, lesson.course_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học."
        )
    return lesson, course


def _assert_can_manage_course(course: Course, user: User) -> None:
    if user.role != UserRole.ADMIN and course.teacher_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Bạn không có quyền quản lý khóa học này."
        )


async def _assert_can_view_course(db: AsyncSession, *, course: Course, user: User) -> None:
    if user.role in (UserRole.TEACHER, UserRole.ADMIN):
        return
    enrolled = await db.scalar(
        select(Enrollment).where(Enrollment.user_id == user.id, Enrollment.course_id == course.id)
    )
    if enrolled is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn cần đăng ký khóa học này trước khi xem bài tập.",
        )


def _strip_answer_key_for_student(assignment: Assignment, out: AssignmentOut) -> None:
    """Quiz options otherwise carry `isCorrect`/`correctOptionId`/`explanation`
    (needed for teachers building the answer key and for the post-grading
    result view) — a student fetching the assignment to *take* the quiz must
    never receive the answer key over the wire."""
    if assignment.type != AssignmentType.QUIZ or out.quiz_questions is None:
        return
    out.quiz_questions = [
        QuizQuestionOut(
            id=q.id,
            question=q.question,
            options=[QuizOptionOut(id=o.id, text=o.text, is_correct=None) for o in q.options],
            explanation="",
            correct_option_id="",
        )
        for q in out.quiz_questions
    ]


def _to_assignment_out(assignment: Assignment, *, course_id: uuid.UUID) -> AssignmentOut:
    quiz_questions = None
    if assignment.quiz_questions is not None:
        quiz_questions = [QuizQuestionOut(**q) for q in assignment.quiz_questions]
    return AssignmentOut(
        id=assignment.id,
        lesson_id=assignment.lesson_id,
        course_id=course_id,
        type=assignment.type,
        title=assignment.title,
        instructions=assignment.instructions,
        max_score=assignment.max_score,
        word_count_min=assignment.word_count_min,
        time_limit_minutes=assignment.time_limit_minutes,
        quiz_questions=quiz_questions,
        due_notice=assignment.due_notice,
    )


async def get_assignment_or_404(db: AsyncSession, assignment_id: uuid.UUID) -> Assignment:
    assignment = await db.get(Assignment, assignment_id)
    if assignment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy bài tập.")
    return assignment


async def list_assignments(
    db: AsyncSession, *, user: User, lesson_id: uuid.UUID | None, course_id: uuid.UUID | None
) -> list[AssignmentOut]:
    stmt = select(Assignment)
    if lesson_id is not None:
        stmt = stmt.where(Assignment.lesson_id == lesson_id)
    elif course_id is not None:
        lesson_ids = select(Lesson.id).where(Lesson.course_id == course_id)
        stmt = stmt.where(Assignment.lesson_id.in_(lesson_ids))

    result = await db.execute(stmt)
    assignments = result.scalars().all()

    out: list[AssignmentOut] = []
    for assignment in assignments:
        _, course = await _get_course_for_lesson(db, assignment.lesson_id)
        try:
            await _assert_can_view_course(db, course=course, user=user)
        except HTTPException:
            continue  # skip assignments the caller isn't allowed to see, don't fail the whole list
        item = _to_assignment_out(assignment, course_id=course.id)
        if user.role == UserRole.STUDENT:
            _strip_answer_key_for_student(assignment, item)
        out.append(item)
    return out


async def get_assignment(
    db: AsyncSession, *, assignment_id: uuid.UUID, user: User
) -> AssignmentOut:
    assignment = await get_assignment_or_404(db, assignment_id)
    _, course = await _get_course_for_lesson(db, assignment.lesson_id)
    await _assert_can_view_course(db, course=course, user=user)

    out = _to_assignment_out(assignment, course_id=course.id)
    if user.role == UserRole.STUDENT:
        _strip_answer_key_for_student(assignment, out)
    return out


async def create_assignment(
    db: AsyncSession, *, user: User, payload: AssignmentCreate
) -> AssignmentOut:
    _, course = await _get_course_for_lesson(db, payload.lesson_id)
    _assert_can_manage_course(course, user)

    quiz_questions = None
    if payload.quiz_questions is not None:
        quiz_questions = [q.model_dump(mode="json", by_alias=True) for q in payload.quiz_questions]

    assignment = Assignment(
        lesson_id=payload.lesson_id,
        type=payload.type,
        title=payload.title,
        instructions=payload.instructions,
        max_score=payload.max_score,
        word_count_min=payload.word_count_min,
        time_limit_minutes=payload.time_limit_minutes,
        quiz_questions=quiz_questions,
        due_notice=payload.due_notice,
    )
    db.add(assignment)
    await db.commit()
    await db.refresh(assignment)
    return _to_assignment_out(assignment, course_id=course.id)


# --- submissions: shared helpers ------------------------------------------------------


def _to_grading_result_out(result: GradingResult) -> GradingResultOut:
    return GradingResultOut(
        id=result.id,
        submission_id=result.submission_id,
        assignment_id=result.submission.assignment_id,
        overall_score=result.overall_score,
        max_score=result.max_score,
        summary_feedback=result.summary_feedback,
        rubric_breakdown=result.rubric_breakdown or [],
        error_annotations=result.error_annotations or [],
        strengths=result.strengths or [],
        areas_for_improvement=result.areas_for_improvement or [],
        teacher_override_score=result.teacher_override_score,
        teacher_comment=result.teacher_comment,
        graded_at=result.graded_at,
    )


def _to_submission_out(submission: Submission) -> SubmissionOut:
    return SubmissionOut(
        id=submission.id,
        assignment_id=submission.assignment_id,
        user_id=submission.user_id,
        type=submission.type,
        content_text=submission.content_text,
        audio_blob_url=submission.audio_file_path,
        quiz_answers=submission.quiz_answers,
        submitted_at=submission.submitted_at,
        status=submission.status,
        result=_to_grading_result_out(submission.result) if submission.result else None,
    )


async def _assert_can_view_submission(
    db: AsyncSession, *, submission: Submission, user: User
) -> None:
    if submission.user_id == user.id:
        return
    assignment = await get_assignment_or_404(db, submission.assignment_id)
    _, course = await _get_course_for_lesson(db, assignment.lesson_id)
    _assert_can_manage_course(course, user)  # raises 403 if not owning teacher/admin


async def get_submission_or_404(db: AsyncSession, submission_id: uuid.UUID) -> Submission:
    # `.result` (Submission -> GradingResult) is read synchronously by
    # _to_submission_out()/_to_grading_result_out() and by override_score()
    # below -- without eager loading it here, accessing it on a freshly
    # fetched Submission raises sqlalchemy.exc.MissingGreenlet under the
    # async driver (a real bug this guards against, found via a real
    # GET /submissions/{id}/result call once a graded submission existed).
    submission = await db.get(
        Submission, submission_id, options=[selectinload(Submission.result)]
    )
    if submission is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy bài nộp.")
    return submission


async def get_submission_result(
    db: AsyncSession, *, submission_id: uuid.UUID, user: User
) -> SubmissionOut:
    submission = await get_submission_or_404(db, submission_id)
    await _assert_can_view_submission(db, submission=submission, user=user)
    return _to_submission_out(submission)


async def list_submissions_for_assignment(
    db: AsyncSession, *, assignment_id: uuid.UUID, user: User
) -> list[TeacherSubmissionListItemOut]:
    """Teacher/Admin-only — "who has submitted, what did they score" for one
    assignment, scoped to a course the caller actually manages (same
    ownership check as every other Teacher-management action)."""
    assignment = await get_assignment_or_404(db, assignment_id)
    _, course = await _get_course_for_lesson(db, assignment.lesson_id)
    _assert_can_manage_course(course, user)

    # Joined directly against User (no ORM relationship exists from
    # Submission -> User, by design -- not adding one just for this one
    # list view) rather than a second round-trip per submission.
    result = await db.execute(
        select(Submission, func.coalesce(User.full_name, ArchivedIdentity.display_label, ARCHIVED_LABEL_FALLBACK), User.email)
        .outerjoin(User, User.id == Submission.user_id)
        .outerjoin(ArchivedIdentity, ArchivedIdentity.principal_id == Submission.user_id)   # archived students' submissions stay listed
        .where(Submission.assignment_id == assignment_id)
        .options(selectinload(Submission.result))
        .order_by(Submission.submitted_at.desc())
    )
    rows = result.all()

    return [
        TeacherSubmissionListItemOut(
            id=s.id,
            user_id=s.user_id,
            student_name=full_name,
            student_email=email,
            type=s.type,
            status=s.status,
            submitted_at=s.submitted_at,
            overall_score=s.result.overall_score if s.result else None,
            max_score=s.result.max_score if s.result else None,
            teacher_override_score=s.result.teacher_override_score if s.result else None,
        )
        for s, full_name, email in rows
    ]


# --- quiz: pure rule-based, no AI ------------------------------------------------------


@dataclass
class _QuizGrade:
    overall_score: float
    summary_feedback: str
    rubric_breakdown: list[RubricItemOut]


def _grade_quiz(assignment: Assignment, answers: dict[str, str]) -> _QuizGrade:
    questions = assignment.quiz_questions or []
    per_question_score = assignment.max_score / len(questions) if questions else 0.0

    correct_count = 0
    rubric: list[RubricItemOut] = []
    for q in questions:
        is_correct = answers.get(q["id"]) == q["correctOptionId"]
        correct_count += int(is_correct)
        rubric.append(
            RubricItemOut(
                category=q["question"][:80],
                score=per_question_score if is_correct else 0,
                max_score=per_question_score,
                feedback=q["explanation"],
            )
        )

    return _QuizGrade(
        overall_score=round(per_question_score * correct_count, 2),
        summary_feedback=f"Bạn trả lời đúng {correct_count}/{len(questions)} câu hỏi.",
        rubric_breakdown=rubric,
    )


async def submit_quiz(
    db: AsyncSession, *, user: User, assignment_id: uuid.UUID, payload: SubmitQuizRequest
) -> SubmissionOut:
    assignment = await get_assignment_or_404(db, assignment_id)
    if assignment.type != AssignmentType.QUIZ:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Bài tập này không phải trắc nghiệm."
        )
    _, course = await _get_course_for_lesson(db, assignment.lesson_id)
    await _assert_can_view_course(db, course=course, user=user)

    graded = _grade_quiz(assignment, payload.answers)
    now = datetime.now(UTC)

    submission = Submission(
        assignment_id=assignment_id,
        user_id=user.id,
        type=AssignmentType.QUIZ,
        quiz_answers=payload.answers,
        submitted_at=now,
        status=SubmissionStatus.GRADED,
    )
    db.add(submission)
    await db.flush()

    result = GradingResult(
        submission_id=submission.id,
        overall_score=graded.overall_score,
        max_score=assignment.max_score,
        summary_feedback=graded.summary_feedback,
        rubric_breakdown=[
            r.model_dump(mode="json", by_alias=True) for r in graded.rubric_breakdown
        ],
        error_annotations=[],
        strengths=[],
        areas_for_improvement=[],
        graded_at=now,
    )
    db.add(result)
    await db.commit()
    await db.refresh(submission)
    submission.result = result
    return _to_submission_out(submission)


# --- writing: Gemini-graded (services/ai/grading_service.py) --------------------------


async def submit_writing(
    db: AsyncSession, *, user: User, assignment_id: uuid.UUID, payload: SubmitWritingRequest
) -> SubmissionOut:
    # Local imports: avoid a module-level dependency from this plain
    # business-logic service onto the AI package for the (common)
    # quiz/speaking submission paths that never need it.
    from app.services.ai.grading_service import grade_writing
    from app.services.ai.ollama_chat_provider import OllamaChatError, get_ollama_chat_provider

    assignment = await get_assignment_or_404(db, assignment_id)
    if assignment.type != AssignmentType.WRITING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Bài tập này không phải bài viết."
        )
    _, course = await _get_course_for_lesson(db, assignment.lesson_id)
    await _assert_can_view_course(db, course=course, user=user)

    # LOCAL-AI-05A: Writing grading routed to the local Ollama chat provider
    # here, at this single call site — Speaking evaluation and AI Tutor's
    # chat generation each resolve their own provider independently and are
    # untouched by this change.
    #
    # Concurrency-limiter overload mapping (AI_PROVIDER_DEPENDENCY_AUDIT.md
    # §12): before this, ANY OllamaChatError here (overload, timeout,
    # connection failure) fell through uncaught to the generic unhandled-
    # exception handler -- a 500 with the same generic "Đã có lỗi xảy ra ở
    # máy chủ." text as any unrelated bug, giving the frontend no honest
    # "server is busy, try again" signal (unlike chat.py's AI Tutor route,
    # which already mapped OllamaChatError to a clear 503). This brings
    # Writing's overload/unavailable behavior in line with AI Tutor's,
    # without touching grading logic itself.
    try:
        graded = await grade_writing(
            assignment=assignment,
            content_text=payload.content_text,
            user_id=str(user.id),
            chat_provider=get_ollama_chat_provider(),
        )
    except OllamaChatError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Hệ thống chấm điểm AI đang tạm thời không khả dụng hoặc đang quá tải, "
            "vui lòng thử lại sau.",
        ) from exc
    now = datetime.now(UTC)

    submission = Submission(
        assignment_id=assignment_id,
        user_id=user.id,
        type=AssignmentType.WRITING,
        content_text=payload.content_text,
        submitted_at=now,
        status=SubmissionStatus.GRADED,
    )
    db.add(submission)
    await db.flush()

    result = GradingResult(
        submission_id=submission.id,
        overall_score=graded.overall_score,
        max_score=assignment.max_score,
        summary_feedback=graded.summary_feedback,
        rubric_breakdown=[r.model_dump(mode="json") for r in graded.rubric_breakdown],
        error_annotations=[a.model_dump(mode="json") for a in graded.error_annotations],
        strengths=graded.strengths,
        areas_for_improvement=graded.areas_for_improvement,
        graded_at=now,
    )
    db.add(result)
    await db.commit()
    await db.refresh(submission)
    submission.result = result
    return _to_submission_out(submission)


# --- speaking: stored PENDING — Step 3 closes the loop ---------------------------------


async def submit_speaking(
    db: AsyncSession, *, user: User, assignment_id: uuid.UUID, file: UploadFile
) -> SubmissionOut:
    assignment = await get_assignment_or_404(db, assignment_id)
    if assignment.type != AssignmentType.SPEAKING:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Bài tập này không phải bài nói."
        )
    _, course = await _get_course_for_lesson(db, assignment.lesson_id)
    await _assert_can_view_course(db, course=course, user=user)

    extension = (file.filename or "").rsplit(".", 1)[-1].lower() if file.filename else ""
    data = await file.read()
    await audio_validation.validate_audio_upload(
        data, extension=extension, content_type=file.content_type, max_bytes=settings.max_upload_size_mb * 1024 * 1024
    )

    now = datetime.now(UTC)
    submission = Submission(
        assignment_id=assignment_id,
        user_id=user.id,
        type=AssignmentType.SPEAKING,
        submitted_at=now,
        status=SubmissionStatus.PENDING,
    )
    db.add(submission)
    await db.flush()

    relative_path = storage_service.save_bytes(
        f"speaking/{user.id}/{submission.id}", f"original.{extension}", data
    )
    submission.audio_file_path = relative_path
    await db.commit()
    await db.refresh(submission)

    # --- Step 3 integration point -----------------------------------------------------
    # Once services/speaking/{audio_processing,vosk_transcription_service,
    # speaking_evaluation_service}.py exist, enqueue the transcription+evaluation
    # job here, e.g.:
    #   pool = await get_arq_pool()
    #   await pool.enqueue_job("evaluate_speaking_submission_task", str(submission.id))
    # and this submission's status will move PENDING -> GRADED once that worker
    # task persists a GradingResult, same lifecycle as quiz/writing above. No
    # fake/placeholder grading result is created here — status stays PENDING
    # until Step 3's real pipeline runs.

    return _to_submission_out(submission)


# --- teacher override ------------------------------------------------------------------


async def override_score(
    db: AsyncSession, *, user: User, submission_id: uuid.UUID, payload: OverrideScoreRequest
) -> GradingResultOut:
    submission = await get_submission_or_404(db, submission_id)
    assignment = await get_assignment_or_404(db, submission.assignment_id)
    _, course = await _get_course_for_lesson(db, assignment.lesson_id)
    _assert_can_manage_course(course, user)

    if submission.result is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Bài nộp chưa có kết quả chấm điểm để ghi đè.",
        )

    submission.result.teacher_override_score = payload.teacher_override_score
    submission.result.teacher_comment = payload.teacher_comment
    await db.commit()
    await db.refresh(submission.result)
    return _to_grading_result_out(submission.result)
