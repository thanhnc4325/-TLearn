import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.analytics import Progress
from app.models.course import Course, Enrollment
from app.models.enums import (
    FeedbackRating,
    ProgressStatus,
    SlideDeckStatus,
    UserRole,
)
from app.models.lesson import (
    Lesson,
    LessonSection,
    SlideDeck,
    SlidePage,
    SlidePageFeedback,
    StudentNote,
    TeacherNote,
)
from app.models.user import User
from app.schemas.lesson import (
    LessonCreate,
    LessonOut,
    LessonSectionOut,
    LessonSummaryOut,
    LessonUpdate,
    SlidePageOut,
    StudentNoteOut,
    StudentNoteUpsert,
    TeacherNoteOut,
    TeacherNoteUpsert,
)
from app.services.progress_service import touch_in_progress


async def _resolve_status(db: AsyncSession, *, user: User, lesson_id: uuid.UUID) -> ProgressStatus:
    progress = await db.scalar(
        select(Progress).where(Progress.user_id == user.id, Progress.lesson_id == lesson_id)
    )
    return progress.status if progress else ProgressStatus.NOT_STARTED


async def _active_slide_deck(db: AsyncSession, lesson_id: uuid.UUID) -> SlideDeck | None:
    return await db.scalar(
        select(SlideDeck)
        .where(SlideDeck.lesson_id == lesson_id, SlideDeck.status == SlideDeckStatus.READY)
        .options(selectinload(SlideDeck.pages))
        .order_by(SlideDeck.created_at.desc())
        .limit(1)
    )


def _assert_can_manage_course(course: Course, user: User) -> None:
    if user.role != UserRole.ADMIN and course.teacher_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Bạn không có quyền quản lý khóa học này."
        )


async def assert_can_view_lesson(db: AsyncSession, *, course: Course, user: User) -> None:
    if user.role in (UserRole.TEACHER, UserRole.ADMIN):
        return
    enrolled = await db.scalar(
        select(Enrollment).where(Enrollment.user_id == user.id, Enrollment.course_id == course.id)
    )
    if enrolled is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn cần đăng ký khóa học này trước khi xem bài học.",
        )


async def assert_can_view_lesson_id(db: AsyncSession, *, lesson_id: uuid.UUID, user: User) -> None:
    """404 if the lesson/course is missing, 403 if the user may not view it."""
    lesson = await get_lesson_or_404(db, lesson_id)
    course = await db.get(Course, lesson.course_id)
    if course is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học.")
    await assert_can_view_lesson(db, course=course, user=user)


async def get_lesson_or_404(db: AsyncSession, lesson_id: uuid.UUID) -> Lesson:
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy bài học.")
    return lesson


async def list_lessons(
    db: AsyncSession, *, course_id: uuid.UUID, user: User
) -> list[LessonSummaryOut]:
    course = await db.get(Course, course_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học."
        )
    await assert_can_view_lesson(db, course=course, user=user)

    result = await db.execute(
        select(Lesson).where(Lesson.course_id == course_id).order_by(Lesson.order_index)
    )
    lessons = result.scalars().all()

    summaries = []
    for lesson in lessons:
        deck = await _active_slide_deck(db, lesson.id)
        summaries.append(
            LessonSummaryOut(
                id=lesson.id,
                course_id=lesson.course_id,
                title=lesson.title,
                order_index=lesson.order_index,
                description=lesson.description,
                duration_minutes=lesson.duration_minutes,
                total_slides=len(deck.pages) if deck else 0,
                status=await _resolve_status(db, user=user, lesson_id=lesson.id),
            )
        )
    return summaries


async def create_lesson(
    db: AsyncSession, *, course_id: uuid.UUID, user: User, payload: LessonCreate
) -> LessonSummaryOut:
    course = await db.get(Course, course_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học."
        )
    _assert_can_manage_course(course, user)

    lesson = Lesson(
        course_id=course_id,
        title=payload.title,
        description=payload.description,
        duration_minutes=payload.duration_minutes,
        order_index=payload.order_index,
    )
    db.add(lesson)
    await db.commit()
    await db.refresh(lesson)

    return LessonSummaryOut(
        id=lesson.id,
        course_id=lesson.course_id,
        title=lesson.title,
        order_index=lesson.order_index,
        description=lesson.description,
        duration_minutes=lesson.duration_minutes,
        total_slides=0,
        status=ProgressStatus.NOT_STARTED,
    )


async def update_lesson(
    db: AsyncSession, *, lesson_id: uuid.UUID, user: User, payload: LessonUpdate
) -> LessonSummaryOut:
    lesson = await get_lesson_or_404(db, lesson_id)
    course = await db.get(Course, lesson.course_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học."
        )
    _assert_can_manage_course(course, user)

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(lesson, field, value)

    await db.commit()
    await db.refresh(lesson)

    deck = await _active_slide_deck(db, lesson.id)
    return LessonSummaryOut(
        id=lesson.id,
        course_id=lesson.course_id,
        title=lesson.title,
        order_index=lesson.order_index,
        description=lesson.description,
        duration_minutes=lesson.duration_minutes,
        total_slides=len(deck.pages) if deck else 0,
        status=await _resolve_status(db, user=user, lesson_id=lesson.id),
    )


def _slide_page_out(page: SlidePage) -> SlidePageOut:
    return SlidePageOut(
        id=page.id,
        slide_deck_id=page.slide_deck_id,
        page_number=page.page_number,
        title=page.title,
        extracted_text=page.extracted_text,
        image_placeholder=page.image_path,
        bullet_points=page.bullet_points,
        key_vocabulary=page.key_vocabulary,
        dialogue_example=page.dialogue_example,
        grammar_focus=page.grammar_focus,
    )


async def get_lesson_detail(db: AsyncSession, *, lesson_id: uuid.UUID, user: User) -> LessonOut:
    lesson = await get_lesson_or_404(db, lesson_id)
    course = await db.get(Course, lesson.course_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học."
        )
    await assert_can_view_lesson(db, course=course, user=user)
    await touch_in_progress(db, user=user, lesson_id=lesson_id)

    sections_result = await db.execute(
        select(LessonSection)
        .where(LessonSection.lesson_id == lesson_id)
        .order_by(LessonSection.order_index)
    )
    sections = sections_result.scalars().all()

    deck = await _active_slide_deck(db, lesson_id)
    pages = sorted(deck.pages, key=lambda p: p.page_number) if deck else []

    teacher_notes: dict[int, TeacherNoteOut] = {}
    if pages:
        notes_result = await db.execute(
            select(TeacherNote).where(TeacherNote.slide_page_id.in_([p.id for p in pages]))
        )
        page_by_id = {p.id: p for p in pages}
        for note in notes_result.scalars().all():
            page = page_by_id[note.slide_page_id]
            teacher_notes[page.page_number] = TeacherNoteOut(
                id=note.id,
                slide_page_id=note.slide_page_id,
                page_number=page.page_number,
                content=note.content,
                updated_at=note.updated_at,
            )

    # Private per-student notes — only ever this requesting user's own notes,
    # and only for STUDENT (Teacher/Admin have no personal notes on a lesson
    # they manage/view, per Requirements.md §5.7 "Học viên tự ghi chú riêng").
    student_notes: dict[int, StudentNoteOut] = {}
    if pages and user.role == UserRole.STUDENT:
        own_notes_result = await db.execute(
            select(StudentNote).where(
                StudentNote.user_id == user.id,
                StudentNote.slide_page_id.in_([p.id for p in pages]),
            )
        )
        page_by_id = {p.id: p for p in pages}
        for note in own_notes_result.scalars().all():
            page = page_by_id[note.slide_page_id]
            student_notes[page.page_number] = StudentNoteOut(
                id=note.id,
                slide_page_id=note.slide_page_id,
                page_number=page.page_number,
                content=note.content,
                updated_at=note.updated_at,
            )

    return LessonOut(
        id=lesson.id,
        course_id=lesson.course_id,
        title=lesson.title,
        order_index=lesson.order_index,
        description=lesson.description,
        duration_minutes=lesson.duration_minutes,
        total_slides=len(pages),
        status=await _resolve_status(db, user=user, lesson_id=lesson_id),
        sections=[
            LessonSectionOut(
                id=s.id, title=s.title, start_page=s.start_page, end_page=s.end_page
            )
            for s in sections
        ],
        slides=[_slide_page_out(p) for p in pages],
        teacher_notes=teacher_notes,
        student_notes=student_notes,
    )


async def set_slide_feedback(
    db: AsyncSession, *, lesson_id: uuid.UUID, user: User, page_number: int, feedback: str
) -> None:
    deck = await _active_slide_deck(db, lesson_id)
    if deck is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Bài học chưa có slide.")
    page = next((p for p in deck.pages if p.page_number == page_number), None)
    if page is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy trang slide."
        )

    row = await db.scalar(
        select(SlidePageFeedback).where(
            SlidePageFeedback.user_id == user.id, SlidePageFeedback.slide_page_id == page.id
        )
    )
    if row is None:
        row = SlidePageFeedback(user_id=user.id, slide_page_id=page.id)
        db.add(row)

    if feedback == "report":
        row.reported = True
    elif feedback in (FeedbackRating.LIKE.value, FeedbackRating.DISLIKE.value):
        new_rating = FeedbackRating(feedback)
        row.rating = None if row.rating == new_rating else new_rating
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="feedback không hợp lệ."
        )

    await db.commit()


async def _get_slide_page_or_404(db: AsyncSession, *, lesson_id: uuid.UUID, page_number: int) -> SlidePage:
    deck = await _active_slide_deck(db, lesson_id)
    if deck is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Bài học chưa có slide.")
    page = next((p for p in deck.pages if p.page_number == page_number), None)
    if page is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy trang slide."
        )
    return page


async def upsert_teacher_note(
    db: AsyncSession,
    *,
    lesson_id: uuid.UUID,
    page_number: int,
    user: User,
    payload: TeacherNoteUpsert,
) -> TeacherNoteOut:
    lesson = await get_lesson_or_404(db, lesson_id)
    course = await db.get(Course, lesson.course_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học."
        )
    _assert_can_manage_course(course, user)

    page = await _get_slide_page_or_404(db, lesson_id=lesson_id, page_number=page_number)

    note = await db.scalar(select(TeacherNote).where(TeacherNote.slide_page_id == page.id))
    if note is None:
        note = TeacherNote(slide_page_id=page.id, content=payload.content)
        db.add(note)
    else:
        note.content = payload.content

    await db.commit()
    await db.refresh(note)
    return TeacherNoteOut(
        id=note.id,
        slide_page_id=note.slide_page_id,
        page_number=page_number,
        content=note.content,
        updated_at=note.updated_at,
    )


async def upsert_student_note(
    db: AsyncSession,
    *,
    lesson_id: uuid.UUID,
    page_number: int,
    user: User,
    payload: StudentNoteUpsert,
) -> StudentNoteOut:
    lesson = await get_lesson_or_404(db, lesson_id)
    course = await db.get(Course, lesson.course_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học."
        )
    # Personal notes are a Student-only feature (Requirements.md §5.7) — a
    # Teacher/Admin viewing a lesson has no notion of "their own" note here.
    if user.role != UserRole.STUDENT:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Chỉ học viên mới có thể ghi chú cá nhân.",
        )
    await assert_can_view_lesson(db, course=course, user=user)

    page = await _get_slide_page_or_404(db, lesson_id=lesson_id, page_number=page_number)

    note = await db.scalar(
        select(StudentNote).where(
            StudentNote.user_id == user.id, StudentNote.slide_page_id == page.id
        )
    )
    if note is None:
        note = StudentNote(user_id=user.id, slide_page_id=page.id, content=payload.content)
        db.add(note)
    else:
        note.content = payload.content

    await db.commit()
    await db.refresh(note)
    return StudentNoteOut(
        id=note.id,
        slide_page_id=note.slide_page_id,
        page_number=page_number,
        content=note.content,
        updated_at=note.updated_at,
    )
