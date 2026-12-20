"""Unit tests for assignment_service — AsyncSession is mocked (no real DB),
Gemini writing grading is mocked via grade_writing patch (no real Gemini
call). Speaking submissions are asserted to never produce a fake result."""

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException, UploadFile, status

from tests.unit.audio_fixtures import valid_audio
from starlette.datastructures import Headers

from app.models.assignment import Assignment, GradingResult, Submission
from app.models.course import Course, Enrollment
from app.models.enums import AssignmentType, CourseLevel, SubmissionStatus, UserRole
from app.models.lesson import Lesson
from app.models.user import User
from app.schemas.assignment import AssignmentCreate, OverrideScoreRequest, SubmitQuizRequest
from app.services import assignment_service
from app.services.ai.grading_service import WritingGrade


def _make_user(role: UserRole, **overrides) -> User:
    defaults = dict(
        id=uuid.uuid4(), email="u@example.com", hashed_password="x", full_name="U", role=role
    )
    defaults.update(overrides)
    return User(**defaults)


def _make_course(*, teacher_id: uuid.UUID, **overrides) -> Course:
    defaults = dict(
        id=uuid.uuid4(),
        title="C",
        description="",
        level=CourseLevel.BEGINNER,
        teacher_id=teacher_id,
    )
    defaults.update(overrides)
    return Course(**defaults)


def _make_lesson(*, course_id: uuid.UUID, **overrides) -> Lesson:
    defaults = dict(
        id=uuid.uuid4(),
        course_id=course_id,
        title="L1",
        order_index=0,
        description="",
        duration_minutes=0,
    )
    defaults.update(overrides)
    return Lesson(**defaults)


def _make_assignment(*, lesson_id: uuid.UUID, **overrides) -> Assignment:
    defaults = dict(
        id=uuid.uuid4(),
        lesson_id=lesson_id,
        type=AssignmentType.QUIZ,
        title="Quiz 1",
        instructions="",
        max_score=100.0,
    )
    defaults.update(overrides)
    return Assignment(**defaults)


QUIZ_QUESTIONS = [
    {
        "id": "q1",
        "question": "What is a blocker?",
        "options": [{"id": "a", "text": "Halts progress"}, {"id": "b", "text": "Minor issue"}],
        "explanation": "A blocker completely halts progress.",
        "correctOptionId": "a",
    },
    {
        "id": "q2",
        "question": "What is an impediment?",
        "options": [{"id": "a", "text": "Halts progress"}, {"id": "b", "text": "Slows velocity"}],
        "explanation": "An impediment slows velocity without stopping work.",
        "correctOptionId": "b",
    },
]


def _mock_db(
    *,
    get_by_model: dict[str, object] | None = None,
    scalar_results: list | None = None,
    execute_results: list[list] | None = None,
) -> MagicMock:
    db = MagicMock()
    get_map = get_by_model or {}
    added_objects: list = []

    async def _get(model, _id, **_kwargs):
        return get_map.get(model.__name__)

    def _add(obj):
        added_objects.append(obj)

    def _backfill() -> None:
        for obj in added_objects:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    async def _flush() -> None:
        _backfill()

    async def _commit() -> None:
        _backfill()

    async def _refresh(obj) -> None:
        _backfill()

    db.get = AsyncMock(side_effect=_get)
    db.scalar = AsyncMock(side_effect=scalar_results if scalar_results is not None else [None])
    db.add = MagicMock(side_effect=_add)
    db.flush = AsyncMock(side_effect=_flush)
    db.commit = AsyncMock(side_effect=_commit)
    db.refresh = AsyncMock(side_effect=_refresh)

    exec_results = list(execute_results or [])

    async def _execute(_stmt):
        result = MagicMock()
        rows = exec_results.pop(0) if exec_results else []
        result.scalars.return_value.all.return_value = rows
        # Also support a plain `.all()` (no `.scalars()`) for queries that
        # select raw columns/tuples alongside an ORM entity (e.g.
        # `select(Submission, User.full_name, User.email)`), which
        # `.scalars()` would be wrong for.
        result.all.return_value = rows
        return result

    db.execute = AsyncMock(side_effect=_execute)
    return db


def _enrollment(*, user_id: uuid.UUID, course_id: uuid.UUID) -> Enrollment:
    return Enrollment(
        id=uuid.uuid4(),
        user_id=user_id,
        course_id=course_id,
        enrolled_at=datetime.now(UTC),
        progress_percent=0,
        completed_lessons_count=0,
    )


def _fake_upload_file(
    *, filename: str, content: bytes, content_type: str = "audio/webm"
) -> UploadFile:
    from io import BytesIO

    return UploadFile(
        file=BytesIO(content), filename=filename, headers=Headers({"content-type": content_type})
    )


# --- get_assignment / list_assignments: visibility + answer-key stripping -------------


async def test_get_assignment_strips_answer_key_for_student() -> None:
    teacher = _make_user(UserRole.TEACHER)
    student = _make_user(UserRole.STUDENT, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, quiz_questions=QUIZ_QUESTIONS)
    enrollment = _enrollment(user_id=student.id, course_id=course.id)
    db = _mock_db(
        get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course},
        scalar_results=[enrollment],
    )

    result = await assignment_service.get_assignment(db, assignment_id=assignment.id, user=student)

    assert result.quiz_questions is not None
    for q in result.quiz_questions:
        assert q.correct_option_id == ""
        assert q.explanation == ""
        assert all(o.is_correct is None for o in q.options)


async def test_get_assignment_keeps_answer_key_for_teacher() -> None:
    teacher = _make_user(UserRole.TEACHER)
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, quiz_questions=QUIZ_QUESTIONS)
    db = _mock_db(get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course})

    result = await assignment_service.get_assignment(db, assignment_id=assignment.id, user=teacher)

    assert result.quiz_questions[0].correct_option_id == "a"


async def test_get_assignment_rejects_unenrolled_student() -> None:
    teacher = _make_user(UserRole.TEACHER)
    student = _make_user(UserRole.STUDENT, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id)
    db = _mock_db(
        get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course},
        scalar_results=[None],  # not enrolled
    )

    with pytest.raises(HTTPException) as exc_info:
        await assignment_service.get_assignment(db, assignment_id=assignment.id, user=student)

    assert exc_info.value.status_code == 403


async def test_get_assignment_raises_404_when_missing() -> None:
    db = _mock_db()

    with pytest.raises(HTTPException) as exc_info:
        await assignment_service.get_assignment(
            db, assignment_id=uuid.uuid4(), user=_make_user(UserRole.TEACHER)
        )

    assert exc_info.value.status_code == 404


async def test_list_assignments_filters_by_lesson_id() -> None:
    teacher = _make_user(UserRole.TEACHER)
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id)
    db = _mock_db(
        get_by_model={"Lesson": lesson, "Course": course}, execute_results=[[assignment]]
    )

    result = await assignment_service.list_assignments(
        db, user=teacher, lesson_id=lesson.id, course_id=None
    )

    assert len(result) == 1
    assert result[0].id == assignment.id


# --- create_assignment: ownership ------------------------------------------------------


async def test_create_assignment_allows_owning_teacher() -> None:
    teacher = _make_user(UserRole.TEACHER)
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    db = _mock_db(get_by_model={"Lesson": lesson, "Course": course})

    result = await assignment_service.create_assignment(
        db,
        user=teacher,
        payload=AssignmentCreate(lessonId=lesson.id, type=AssignmentType.WRITING, title="Essay"),
    )

    assert result.title == "Essay"
    db.add.assert_called_once()


async def test_create_assignment_rejects_non_owning_teacher() -> None:
    owner = _make_user(UserRole.TEACHER)
    other = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=owner.id)
    lesson = _make_lesson(course_id=course.id)
    db = _mock_db(get_by_model={"Lesson": lesson, "Course": course})

    with pytest.raises(HTTPException) as exc_info:
        await assignment_service.create_assignment(
            db,
            user=other,
            payload=AssignmentCreate(lessonId=lesson.id, type=AssignmentType.WRITING, title="X"),
        )

    assert exc_info.value.status_code == 403


# --- submit_quiz: pure rule-based scoring -----------------------------------------------


async def test_submit_quiz_scores_correctly() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(
        lesson_id=lesson.id,
        type=AssignmentType.QUIZ,
        quiz_questions=QUIZ_QUESTIONS,
        max_score=100.0,
    )
    db = _mock_db(
        get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course},
        scalar_results=[_enrollment(user_id=student.id, course_id=course.id)],
    )

    result = await assignment_service.submit_quiz(
        db,
        user=student,
        assignment_id=assignment.id,
        payload=SubmitQuizRequest(answers={"q1": "a", "q2": "a"}),  # q1 correct, q2 wrong
    )

    assert result.status == SubmissionStatus.GRADED
    assert result.result is not None
    assert result.result.overall_score == 50.0  # 1 of 2 correct, 100/2 each


async def test_submit_quiz_rejects_wrong_assignment_type() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.WRITING)
    db = _mock_db(get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course})

    with pytest.raises(HTTPException) as exc_info:
        await assignment_service.submit_quiz(
            db, user=student, assignment_id=assignment.id, payload=SubmitQuizRequest(answers={})
        )

    assert exc_info.value.status_code == 400


# --- submit_writing: Gemini-graded, mocked ----------------------------------------------


async def test_submit_writing_persists_gemini_grade() -> None:
    from app.schemas.assignment import SubmitWritingRequest

    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.WRITING, max_score=100.0)
    db = _mock_db(
        get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course},
        scalar_results=[_enrollment(user_id=student.id, course_id=course.id)],
    )

    fake_grade = WritingGrade(
        overall_score=88,
        summary_feedback="Tốt lắm!",
        rubric_breakdown=[],
        error_annotations=[],
        strengths=["Ngữ pháp chuẩn"],
        areas_for_improvement=[],
    )

    with patch(
        "app.services.ai.grading_service.grade_writing", AsyncMock(return_value=fake_grade)
    ):
        result = await assignment_service.submit_writing(
            db,
            user=student,
            assignment_id=assignment.id,
            payload=SubmitWritingRequest(contentText="My essay text."),
        )

    assert result.status == SubmissionStatus.GRADED
    assert result.result.overall_score == 88
    assert result.result.strengths == ["Ngữ pháp chuẩn"]


# --- LOCAL-AI-05A: submit_writing now routes grading through Ollama --------------------


async def test_submit_writing_passes_ollama_chat_provider_to_grade_writing() -> None:
    from app.schemas.assignment import SubmitWritingRequest

    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.WRITING, max_score=100.0)
    db = _mock_db(
        get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course},
        scalar_results=[_enrollment(user_id=student.id, course_id=course.id)],
    )
    fake_grade = WritingGrade(
        overall_score=70, summary_feedback="ok", rubric_breakdown=[],
        error_annotations=[], strengths=[], areas_for_improvement=[],
    )
    sentinel_provider = object()
    grade_writing_mock = AsyncMock(return_value=fake_grade)

    with (
        patch("app.services.ai.grading_service.grade_writing", grade_writing_mock),
        patch(
            "app.services.ai.ollama_chat_provider.get_ollama_chat_provider",
            return_value=sentinel_provider,
        ),
    ):
        await assignment_service.submit_writing(
            db,
            user=student,
            assignment_id=assignment.id,
            payload=SubmitWritingRequest(contentText="My essay text."),
        )

    _, kwargs = grade_writing_mock.call_args
    assert kwargs["chat_provider"] is sentinel_provider


async def test_submit_writing_maps_ollama_overload_to_honest_503() -> None:
    """AI_PROVIDER_DEPENDENCY_AUDIT.md §12: before this, an OllamaChatError
    (overload/unavailable) fell through uncaught to a generic 500 — now
    mapped to the same honest, structured 503 AI Tutor's chat route already
    gives, without touching grading logic itself."""
    from app.schemas.assignment import SubmitWritingRequest
    from app.services.ai.ollama_chat_provider import OllamaChatError

    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.WRITING, max_score=100.0)
    db = _mock_db(
        get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course},
        scalar_results=[_enrollment(user_id=student.id, course_id=course.id)],
    )
    grade_writing_mock = AsyncMock(
        side_effect=OllamaChatError(
            "ollama_chat[qwen3:8b]: timed out after 20.0s waiting for a free slot "
            "(5 max concurrent already in use)."
        )
    )

    with (
        patch("app.services.ai.grading_service.grade_writing", grade_writing_mock),
        patch("app.services.ai.ollama_chat_provider.get_ollama_chat_provider", return_value=object()),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await assignment_service.submit_writing(
                db,
                user=student,
                assignment_id=assignment.id,
                payload=SubmitWritingRequest(contentText="My essay text."),
            )

    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert "quá tải" in exc_info.value.detail or "không khả dụng" in exc_info.value.detail


# --- submit_speaking: validation + PENDING, never a fake result -------------------------


async def test_submit_speaking_rejects_unsupported_extension() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.SPEAKING)
    db = _mock_db(
        get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course},
        scalar_results=[_enrollment(user_id=student.id, course_id=course.id)],
    )
    file = _fake_upload_file(filename="recording.mp3", content=b"data")

    with pytest.raises(HTTPException) as exc_info:
        await assignment_service.submit_speaking(
            db, user=student, assignment_id=assignment.id, file=file
        )

    assert exc_info.value.status_code == 415


async def test_submit_speaking_rejects_empty_file() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.SPEAKING)
    db = _mock_db(
        get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course},
        scalar_results=[_enrollment(user_id=student.id, course_id=course.id)],
    )
    file = _fake_upload_file(filename="recording.webm", content=b"")

    with pytest.raises(HTTPException) as exc_info:
        await assignment_service.submit_speaking(
            db, user=student, assignment_id=assignment.id, file=file
        )

    assert exc_info.value.status_code == 422


async def test_submit_speaking_stores_pending_submission_with_no_fake_result() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.SPEAKING)
    db = _mock_db(
        get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course},
        scalar_results=[_enrollment(user_id=student.id, course_id=course.id)],
    )
    file = _fake_upload_file(filename="recording.webm", content=valid_audio("webm"))

    with patch(
        "app.services.storage_service.storage_service.save_bytes", return_value="path/x.webm"
    ):
        result = await assignment_service.submit_speaking(
            db, user=student, assignment_id=assignment.id, file=file
        )

    assert result.status == SubmissionStatus.PENDING
    assert result.result is None  # no fake grading result is ever created


async def test_submit_speaking_rejects_wrong_assignment_type() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.QUIZ)
    db = _mock_db(get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course})
    file = _fake_upload_file(filename="recording.webm", content=b"data")

    with pytest.raises(HTTPException) as exc_info:
        await assignment_service.submit_speaking(
            db, user=student, assignment_id=assignment.id, file=file
        )

    assert exc_info.value.status_code == 400


# --- get_submission_result: ownership ----------------------------------------------------


def _make_submission(*, user_id: uuid.UUID, assignment_id: uuid.UUID, **overrides) -> Submission:
    defaults = dict(
        id=uuid.uuid4(),
        assignment_id=assignment_id,
        user_id=user_id,
        type=AssignmentType.WRITING,
        submitted_at=datetime.now(UTC),
        status=SubmissionStatus.GRADED,
    )
    defaults.update(overrides)
    submission = Submission(**defaults)
    submission.result = None
    return submission


async def test_get_submission_result_allows_owning_student() -> None:
    student = _make_user(UserRole.STUDENT)
    assignment = _make_assignment(lesson_id=uuid.uuid4())
    submission = _make_submission(user_id=student.id, assignment_id=assignment.id)
    db = _mock_db(get_by_model={"Submission": submission})

    result = await assignment_service.get_submission_result(
        db, submission_id=submission.id, user=student
    )

    assert result.id == submission.id


async def test_get_submission_result_rejects_other_student() -> None:
    owner = _make_user(UserRole.STUDENT)
    other = _make_user(UserRole.STUDENT, id=uuid.uuid4())
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id)
    submission = _make_submission(user_id=owner.id, assignment_id=assignment.id)
    db = _mock_db(
        get_by_model={
            "Submission": submission,
            "Assignment": assignment,
            "Lesson": lesson,
            "Course": course,
        }
    )

    with pytest.raises(HTTPException) as exc_info:
        await assignment_service.get_submission_result(db, submission_id=submission.id, user=other)

    assert exc_info.value.status_code == 403


async def test_get_submission_result_allows_owning_teacher() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id)
    submission = _make_submission(user_id=student.id, assignment_id=assignment.id)
    db = _mock_db(
        get_by_model={
            "Submission": submission,
            "Assignment": assignment,
            "Lesson": lesson,
            "Course": course,
        }
    )

    result = await assignment_service.get_submission_result(
        db, submission_id=submission.id, user=teacher
    )

    assert result.id == submission.id


# --- list_submissions_for_assignment: teacher-only, course-scoped -----------------------


async def test_list_submissions_for_assignment_allows_owning_teacher() -> None:
    teacher = _make_user(UserRole.TEACHER)
    student = _make_user(UserRole.STUDENT, id=uuid.uuid4(), full_name="Nguyen Van A", email="a@example.com")
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.WRITING)
    submission = _make_submission(user_id=student.id, assignment_id=assignment.id)
    submission.result = GradingResult(
        id=uuid.uuid4(), submission_id=submission.id, overall_score=85, max_score=100,
        summary_feedback="ok", graded_at=datetime.now(UTC),
    )
    db = _mock_db(
        get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course},
        execute_results=[[(submission, student.full_name, student.email)]],
    )

    result = await assignment_service.list_submissions_for_assignment(
        db, assignment_id=assignment.id, user=teacher
    )

    assert len(result) == 1
    assert result[0].student_name == "Nguyen Van A"
    assert result[0].student_email == "a@example.com"
    assert result[0].overall_score == 85


async def test_list_submissions_for_assignment_rejects_non_owning_teacher() -> None:
    owner = _make_user(UserRole.TEACHER)
    other = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=owner.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.WRITING)
    db = _mock_db(get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course})

    with pytest.raises(HTTPException) as exc_info:
        await assignment_service.list_submissions_for_assignment(
            db, assignment_id=assignment.id, user=other
        )

    assert exc_info.value.status_code == 403


async def test_list_submissions_for_assignment_handles_ungraded_submission() -> None:
    teacher = _make_user(UserRole.TEACHER)
    student = _make_user(UserRole.STUDENT, id=uuid.uuid4(), full_name="B", email="b@example.com")
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.WRITING)
    submission = _make_submission(
        user_id=student.id, assignment_id=assignment.id, status=SubmissionStatus.PENDING
    )
    db = _mock_db(
        get_by_model={"Assignment": assignment, "Lesson": lesson, "Course": course},
        execute_results=[[(submission, student.full_name, student.email)]],
    )

    result = await assignment_service.list_submissions_for_assignment(
        db, assignment_id=assignment.id, user=teacher
    )

    assert result[0].overall_score is None
    assert result[0].teacher_override_score is None


# --- override_score: teacher-only, requires an existing result --------------------------


async def test_override_score_updates_existing_result() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.WRITING)
    submission = _make_submission(user_id=student.id, assignment_id=assignment.id)
    submission.result = GradingResult(
        id=uuid.uuid4(),
        submission_id=submission.id,
        overall_score=70,
        max_score=100,
        summary_feedback="ok",
        graded_at=datetime.now(UTC),
    )
    db = _mock_db(
        get_by_model={
            "Submission": submission,
            "Assignment": assignment,
            "Lesson": lesson,
            "Course": course,
        }
    )

    result = await assignment_service.override_score(
        db,
        user=teacher,
        submission_id=submission.id,
        payload=OverrideScoreRequest(teacherOverrideScore=95, teacherComment="Great improvement"),
    )

    assert result.teacher_override_score == 95
    assert result.teacher_comment == "Great improvement"


async def test_override_score_rejects_when_no_result_yet() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id, type=AssignmentType.SPEAKING)
    submission = _make_submission(
        user_id=student.id, assignment_id=assignment.id, status=SubmissionStatus.PENDING
    )
    db = _mock_db(
        get_by_model={
            "Submission": submission,
            "Assignment": assignment,
            "Lesson": lesson,
            "Course": course,
        }
    )

    with pytest.raises(HTTPException) as exc_info:
        await assignment_service.override_score(
            db,
            user=teacher,
            submission_id=submission.id,
            payload=OverrideScoreRequest(teacherOverrideScore=80),
        )

    assert exc_info.value.status_code == 400


async def test_override_score_rejects_non_owning_teacher() -> None:
    student = _make_user(UserRole.STUDENT)
    owner = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    other = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=owner.id)
    lesson = _make_lesson(course_id=course.id)
    assignment = _make_assignment(lesson_id=lesson.id)
    submission = _make_submission(user_id=student.id, assignment_id=assignment.id)
    db = _mock_db(
        get_by_model={
            "Submission": submission,
            "Assignment": assignment,
            "Lesson": lesson,
            "Course": course,
        }
    )

    with pytest.raises(HTTPException) as exc_info:
        await assignment_service.override_score(
            db,
            user=other,
            submission_id=submission.id,
            payload=OverrideScoreRequest(teacherOverrideScore=80),
        )

    assert exc_info.value.status_code == 403
