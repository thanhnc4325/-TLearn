"""Unit tests for lesson_service — AsyncSession is mocked, no real DB."""

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.models.course import Course, Enrollment
from app.models.enums import CourseLevel, ProgressStatus, SlideDeckStatus, SlideFileType, UserRole
from app.models.lesson import Lesson, LessonSection, SlideDeck, SlidePage, StudentNote, TeacherNote
from app.models.user import User
from app.schemas.lesson import LessonCreate, LessonUpdate, StudentNoteUpsert, TeacherNoteUpsert
from app.services import lesson_service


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


def _mock_db(
    *,
    get_by_model: dict[str, object] | None = None,
    scalar_results: list | None = None,
    execute_results: list[list] | None = None,
) -> MagicMock:
    db = MagicMock()
    get_map = get_by_model or {}

    async def _get(model, _id):
        return get_map.get(model.__name__)

    db.get = AsyncMock(side_effect=_get)
    db.scalar = AsyncMock(side_effect=scalar_results if scalar_results is not None else [None])
    db.add = MagicMock()
    db.commit = AsyncMock()

    async def _refresh(obj) -> None:
        # Mirrors what a real flush/commit would populate via
        # TimestampMixin's server_default=func.now() -- mocked db.commit()
        # never actually runs that, so a freshly-`db.add()`ed row here would
        # otherwise have `updated_at=None`, failing the Out schema's
        # validation the same way a real new row never would.
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        if hasattr(obj, "updated_at") and obj.updated_at is None:
            obj.updated_at = datetime.now(UTC)
        if hasattr(obj, "created_at") and obj.created_at is None:
            obj.created_at = datetime.now(UTC)

    db.refresh = AsyncMock(side_effect=_refresh)

    exec_results = list(execute_results or [])

    async def _execute(_stmt):
        result = MagicMock()
        rows = exec_results.pop(0) if exec_results else []
        result.scalars.return_value.all.return_value = rows
        return result

    db.execute = AsyncMock(side_effect=_execute)
    return db


# --- get_lesson_or_404 ------------------------------------------------------------------


async def test_get_lesson_or_404_returns_lesson() -> None:
    lesson = _make_lesson(course_id=uuid.uuid4())
    db = _mock_db(get_by_model={"Lesson": lesson})

    assert await lesson_service.get_lesson_or_404(db, lesson.id) is lesson


async def test_get_lesson_or_404_raises_when_missing() -> None:
    db = _mock_db()

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.get_lesson_or_404(db, uuid.uuid4())

    assert exc_info.value.status_code == 404


# --- create_lesson: ownership -------------------------------------------------------------


async def test_create_lesson_allows_owning_teacher() -> None:
    teacher = _make_user(UserRole.TEACHER)
    course = _make_course(teacher_id=teacher.id)
    db = _mock_db(get_by_model={"Course": course})

    result = await lesson_service.create_lesson(
        db, course_id=course.id, user=teacher, payload=LessonCreate(title="New Lesson")
    )

    assert result.title == "New Lesson"
    assert result.status == ProgressStatus.NOT_STARTED
    db.add.assert_called_once()


async def test_create_lesson_rejects_non_owning_teacher() -> None:
    owner = _make_user(UserRole.TEACHER)
    other = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=owner.id)
    db = _mock_db(get_by_model={"Course": course})

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.create_lesson(
            db, course_id=course.id, user=other, payload=LessonCreate(title="X")
        )

    assert exc_info.value.status_code == 403


async def test_create_lesson_raises_404_for_missing_course() -> None:
    teacher = _make_user(UserRole.TEACHER)
    db = _mock_db()

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.create_lesson(
            db, course_id=uuid.uuid4(), user=teacher, payload=LessonCreate(title="X")
        )

    assert exc_info.value.status_code == 404


# --- update_lesson: ownership + the course-missing guard added in Step 0 -----------------


async def test_update_lesson_allows_admin() -> None:
    teacher = _make_user(UserRole.TEACHER)
    admin = _make_user(UserRole.ADMIN, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    db = _mock_db(
        get_by_model={"Lesson": lesson, "Course": course},
        scalar_results=[None, None],  # _active_slide_deck, _resolve_status
    )

    result = await lesson_service.update_lesson(
        db, lesson_id=lesson.id, user=admin, payload=LessonUpdate(title="Renamed")
    )

    assert result.title == "Renamed"


async def test_update_lesson_rejects_non_owning_teacher() -> None:
    owner = _make_user(UserRole.TEACHER)
    other = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=owner.id)
    lesson = _make_lesson(course_id=course.id)
    db = _mock_db(get_by_model={"Lesson": lesson, "Course": course})

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.update_lesson(
            db, lesson_id=lesson.id, user=other, payload=LessonUpdate(title="Hijack")
        )

    assert exc_info.value.status_code == 403


async def test_update_lesson_raises_404_when_course_missing() -> None:
    """Defensive guard added in Step 0 (satisfies mypy's Optional narrowing,
    also a real safety net) — course FK is CASCADE so this shouldn't happen
    in practice, but the guard must behave correctly if it ever does."""
    teacher = _make_user(UserRole.TEACHER)
    lesson = _make_lesson(course_id=uuid.uuid4())
    db = _mock_db(get_by_model={"Lesson": lesson})  # Course intentionally absent

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.update_lesson(
            db, lesson_id=lesson.id, user=teacher, payload=LessonUpdate(title="X")
        )

    assert exc_info.value.status_code == 404


# --- list_lessons: enrollment gating -----------------------------------------------------


async def test_list_lessons_rejects_unenrolled_student() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    db = _mock_db(get_by_model={"Course": course}, scalar_results=[None])  # not enrolled

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.list_lessons(db, course_id=course.id, user=student)

    assert exc_info.value.status_code == 403


async def test_list_lessons_allows_enrolled_student() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    enrollment = Enrollment(
        id=uuid.uuid4(),
        user_id=student.id,
        course_id=course.id,
        enrolled_at=datetime.now(UTC),
        progress_percent=0,
        completed_lessons_count=0,
    )
    db = _mock_db(
        get_by_model={"Course": course},
        scalar_results=[enrollment, None, None],  # enrollment check, deck lookup, status lookup
        execute_results=[[lesson]],
    )

    result = await lesson_service.list_lessons(db, course_id=course.id, user=student)

    assert len(result) == 1
    assert result[0].status == ProgressStatus.NOT_STARTED


async def test_list_lessons_allows_teacher_without_enrollment_check() -> None:
    teacher = _make_user(UserRole.TEACHER)
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    db = _mock_db(
        get_by_model={"Course": course},
        scalar_results=[None, None],  # deck lookup, status lookup (no enrollment check for teacher)
        execute_results=[[lesson]],
    )

    result = await lesson_service.list_lessons(db, course_id=course.id, user=teacher)

    assert len(result) == 1


# --- get_lesson_detail: full assembly (as teacher, to isolate from enrollment/progress) --


async def test_get_lesson_detail_assembles_sections_slides_and_teacher_notes() -> None:
    teacher = _make_user(UserRole.TEACHER)
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    section = LessonSection(
        id=uuid.uuid4(), lesson_id=lesson.id, title="Intro", start_page=1, end_page=2
    )
    deck = SlideDeck(
        id=uuid.uuid4(),
        lesson_id=lesson.id,
        original_file_path="x.pdf",
        file_type=SlideFileType.PDF,
        status=SlideDeckStatus.READY,
    )
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=deck.id, page_number=1, title="Page 1", extracted_text=""
    )
    deck.pages = [page]
    note = TeacherNote(
        id=uuid.uuid4(),
        slide_page_id=page.id,
        content="Chú ý ngữ pháp",
        updated_at=datetime.now(UTC),
    )

    db = _mock_db(
        get_by_model={"Lesson": lesson, "Course": course},
        scalar_results=[deck, None],  # _active_slide_deck, _resolve_status (teacher -> NOT_STARTED)
        execute_results=[[section], [note]],  # sections query, teacher-notes query
    )

    result = await lesson_service.get_lesson_detail(db, lesson_id=lesson.id, user=teacher)

    assert result.total_slides == 1
    assert len(result.sections) == 1 and result.sections[0].title == "Intro"
    assert len(result.slides) == 1 and result.slides[0].title == "Page 1"
    assert 1 in result.teacher_notes
    assert result.teacher_notes[1].content == "Chú ý ngữ pháp"
    # touch_in_progress is a no-op for teachers -> no extra db.scalar/commit consumed
    db.commit.assert_not_awaited()


async def test_get_lesson_detail_handles_no_slide_deck_yet() -> None:
    teacher = _make_user(UserRole.TEACHER)
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    db = _mock_db(
        get_by_model={"Lesson": lesson, "Course": course},
        scalar_results=[None, None],
        execute_results=[[]],  # sections query only; no notes query since pages is empty
    )

    result = await lesson_service.get_lesson_detail(db, lesson_id=lesson.id, user=teacher)

    assert result.total_slides == 0
    assert result.slides == []
    assert result.teacher_notes == {}


# --- set_slide_feedback -------------------------------------------------------------------


def _deck_with_page(page_number: int = 1) -> SlideDeck:
    deck = SlideDeck(
        id=uuid.uuid4(),
        lesson_id=uuid.uuid4(),
        original_file_path="x.pdf",
        file_type=SlideFileType.PDF,
        status=SlideDeckStatus.READY,
    )
    deck.pages = [
        SlidePage(id=uuid.uuid4(), slide_deck_id=deck.id, page_number=page_number, title="P")
    ]
    return deck


async def test_set_slide_feedback_raises_404_when_no_deck() -> None:
    student = _make_user(UserRole.STUDENT)
    db = _mock_db(scalar_results=[None])

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.set_slide_feedback(
            db, lesson_id=uuid.uuid4(), user=student, page_number=1, feedback="like"
        )

    assert exc_info.value.status_code == 404


async def test_set_slide_feedback_raises_404_when_page_not_found() -> None:
    student = _make_user(UserRole.STUDENT)
    deck = _deck_with_page(page_number=1)
    db = _mock_db(scalar_results=[deck])

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.set_slide_feedback(
            db, lesson_id=uuid.uuid4(), user=student, page_number=99, feedback="like"
        )

    assert exc_info.value.status_code == 404


async def test_set_slide_feedback_sets_like_rating() -> None:
    student = _make_user(UserRole.STUDENT)
    deck = _deck_with_page()
    db = _mock_db(scalar_results=[deck, None])  # deck lookup, existing feedback row lookup

    await lesson_service.set_slide_feedback(
        db, lesson_id=uuid.uuid4(), user=student, page_number=1, feedback="like"
    )

    db.add.assert_called_once()
    created = db.add.call_args.args[0]
    assert created.rating.value == "like"
    db.commit.assert_awaited_once()


async def test_set_slide_feedback_toggles_same_rating_off() -> None:
    from app.models.enums import FeedbackRating
    from app.models.lesson import SlidePageFeedback

    student = _make_user(UserRole.STUDENT)
    deck = _deck_with_page()
    existing = SlidePageFeedback(
        id=uuid.uuid4(),
        user_id=student.id,
        slide_page_id=deck.pages[0].id,
        rating=FeedbackRating.LIKE,
    )
    db = _mock_db(scalar_results=[deck, existing])

    await lesson_service.set_slide_feedback(
        db, lesson_id=uuid.uuid4(), user=student, page_number=1, feedback="like"
    )

    assert existing.rating is None


async def test_set_slide_feedback_sets_reported_flag() -> None:
    student = _make_user(UserRole.STUDENT)
    deck = _deck_with_page()
    db = _mock_db(scalar_results=[deck, None])

    await lesson_service.set_slide_feedback(
        db, lesson_id=uuid.uuid4(), user=student, page_number=1, feedback="report"
    )

    created = db.add.call_args.args[0]
    assert created.reported is True


async def test_set_slide_feedback_rejects_invalid_value() -> None:
    student = _make_user(UserRole.STUDENT)
    deck = _deck_with_page()
    db = _mock_db(scalar_results=[deck, None])

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.set_slide_feedback(
            db, lesson_id=uuid.uuid4(), user=student, page_number=1, feedback="banana"
        )

    assert exc_info.value.status_code == 400


# --- get_lesson_detail: student_notes only populated for STUDENT, never leaked to Teacher ---


async def test_get_lesson_detail_populates_student_notes_for_student() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    deck = SlideDeck(
        id=uuid.uuid4(), lesson_id=lesson.id, original_file_path="x.pdf",
        file_type=SlideFileType.PDF, status=SlideDeckStatus.READY,
    )
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=deck.id, page_number=1, title="Page 1", extracted_text=""
    )
    deck.pages = [page]
    own_note = StudentNote(
        id=uuid.uuid4(), user_id=student.id, slide_page_id=page.id,
        content="Nhớ ôn thì hiện tại hoàn thành", updated_at=datetime.now(UTC),
    )
    enrollment = Enrollment(
        id=uuid.uuid4(), user_id=student.id, course_id=course.id,
        enrolled_at=datetime.now(UTC), progress_percent=0, completed_lessons_count=0,
    )

    db = _mock_db(
        get_by_model={"Lesson": lesson, "Course": course},
        # assert_can_view_lesson (enrollment), touch_in_progress's own lookups,
        # _active_slide_deck, _resolve_status
        scalar_results=[enrollment, None, deck, None],
        execute_results=[[], [], [own_note]],  # sections, teacher_notes, student_notes
    )

    result = await lesson_service.get_lesson_detail(db, lesson_id=lesson.id, user=student)

    assert 1 in result.student_notes
    assert result.student_notes[1].content == "Nhớ ôn thì hiện tại hoàn thành"


async def test_get_lesson_detail_never_populates_student_notes_for_teacher() -> None:
    teacher = _make_user(UserRole.TEACHER)
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    deck = SlideDeck(
        id=uuid.uuid4(), lesson_id=lesson.id, original_file_path="x.pdf",
        file_type=SlideFileType.PDF, status=SlideDeckStatus.READY,
    )
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=deck.id, page_number=1, title="Page 1", extracted_text=""
    )
    deck.pages = [page]
    db = _mock_db(
        get_by_model={"Lesson": lesson, "Course": course},
        scalar_results=[deck, None],
        execute_results=[[], []],  # sections, teacher_notes -- NO student_notes query for Teacher
    )

    result = await lesson_service.get_lesson_detail(db, lesson_id=lesson.id, user=teacher)

    assert result.student_notes == {}


# --- upsert_teacher_note -----------------------------------------------------------------


async def test_upsert_teacher_note_allows_owning_teacher_and_creates_row() -> None:
    teacher = _make_user(UserRole.TEACHER)
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    deck = _deck_with_page(page_number=1)
    db = _mock_db(
        get_by_model={"Lesson": lesson, "Course": course},
        scalar_results=[deck, None],  # _active_slide_deck, existing-note lookup
    )

    result = await lesson_service.upsert_teacher_note(
        db, lesson_id=lesson.id, page_number=1, user=teacher,
        payload=TeacherNoteUpsert(content="Chú ý thì tương lai"),
    )

    assert result.content == "Chú ý thì tương lai"
    assert result.page_number == 1
    db.add.assert_called_once()
    db.commit.assert_awaited_once()


async def test_upsert_teacher_note_updates_existing_row_without_adding_new() -> None:
    teacher = _make_user(UserRole.TEACHER)
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    deck = _deck_with_page(page_number=1)
    existing = TeacherNote(
        id=uuid.uuid4(), slide_page_id=deck.pages[0].id, content="Cũ",
        updated_at=datetime.now(UTC),
    )
    db = _mock_db(
        get_by_model={"Lesson": lesson, "Course": course},
        scalar_results=[deck, existing],
    )

    result = await lesson_service.upsert_teacher_note(
        db, lesson_id=lesson.id, page_number=1, user=teacher,
        payload=TeacherNoteUpsert(content="Mới"),
    )

    assert result.content == "Mới"
    assert existing.content == "Mới"
    db.add.assert_not_called()


async def test_upsert_teacher_note_rejects_non_owning_teacher() -> None:
    owner = _make_user(UserRole.TEACHER)
    other = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=owner.id)
    lesson = _make_lesson(course_id=course.id)
    db = _mock_db(get_by_model={"Lesson": lesson, "Course": course})

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.upsert_teacher_note(
            db, lesson_id=lesson.id, page_number=1, user=other,
            payload=TeacherNoteUpsert(content="Hijack"),
        )

    assert exc_info.value.status_code == 403


async def test_upsert_teacher_note_rejects_student() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    db = _mock_db(get_by_model={"Lesson": lesson, "Course": course})

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.upsert_teacher_note(
            db, lesson_id=lesson.id, page_number=1, user=student,
            payload=TeacherNoteUpsert(content="Not allowed"),
        )

    assert exc_info.value.status_code == 403


# --- upsert_student_note -----------------------------------------------------------------


async def test_upsert_student_note_allows_enrolled_student_and_creates_row() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    deck = _deck_with_page(page_number=1)
    enrollment = Enrollment(
        id=uuid.uuid4(), user_id=student.id, course_id=course.id,
        enrolled_at=datetime.now(UTC), progress_percent=0, completed_lessons_count=0,
    )
    db = _mock_db(
        get_by_model={"Lesson": lesson, "Course": course},
        scalar_results=[enrollment, deck, None],  # enrollment check, deck, existing-note lookup
    )

    result = await lesson_service.upsert_student_note(
        db, lesson_id=lesson.id, page_number=1, user=student,
        payload=StudentNoteUpsert(content="Từ mới: blocker"),
    )

    assert result.content == "Từ mới: blocker"
    created = db.add.call_args.args[0]
    assert created.user_id == student.id
    db.commit.assert_awaited_once()


async def test_upsert_student_note_rejects_unenrolled_student() -> None:
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    db = _mock_db(
        get_by_model={"Lesson": lesson, "Course": course},
        scalar_results=[None],  # not enrolled
    )

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.upsert_student_note(
            db, lesson_id=lesson.id, page_number=1, user=student,
            payload=StudentNoteUpsert(content="X"),
        )

    assert exc_info.value.status_code == 403


async def test_upsert_student_note_rejects_teacher() -> None:
    teacher = _make_user(UserRole.TEACHER)
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    db = _mock_db(get_by_model={"Lesson": lesson, "Course": course})

    with pytest.raises(HTTPException) as exc_info:
        await lesson_service.upsert_student_note(
            db, lesson_id=lesson.id, page_number=1, user=teacher,
            payload=StudentNoteUpsert(content="Not a student"),
        )

    assert exc_info.value.status_code == 403


async def test_upsert_student_note_never_touches_another_students_note() -> None:
    """The existing-note lookup is scoped to (user_id, slide_page_id) --
    verified here by inspecting the compiled query includes the caller's
    own user_id, not just the page."""
    student = _make_user(UserRole.STUDENT)
    teacher = _make_user(UserRole.TEACHER, id=uuid.uuid4())
    course = _make_course(teacher_id=teacher.id)
    lesson = _make_lesson(course_id=course.id)
    deck = _deck_with_page(page_number=1)
    enrollment = Enrollment(
        id=uuid.uuid4(), user_id=student.id, course_id=course.id,
        enrolled_at=datetime.now(UTC), progress_percent=0, completed_lessons_count=0,
    )

    captured_statements = []

    db = _mock_db(
        get_by_model={"Lesson": lesson, "Course": course},
        scalar_results=[enrollment, deck, None],
    )
    original_scalar = db.scalar

    async def _capturing_scalar(stmt):
        captured_statements.append(stmt)
        return await original_scalar(stmt)

    db.scalar = AsyncMock(side_effect=_capturing_scalar)

    await lesson_service.upsert_student_note(
        db, lesson_id=lesson.id, page_number=1, user=student,
        payload=StudentNoteUpsert(content="Mine"),
    )

    note_lookup_stmt = captured_statements[-1]
    compiled = str(note_lookup_stmt.compile(compile_kwargs={"literal_binds": True}))
    assert str(student.id).replace("-", "") in compiled.replace("-", "")
