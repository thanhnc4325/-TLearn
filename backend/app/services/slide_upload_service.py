import uuid

from fastapi import HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.course import Course
from app.models.enums import SlideDeckStatus, SlideFileType, UserRole
from app.models.lesson import Lesson, SlideDeck
from app.models.user import User
from app.services.storage_service import storage_service
from app.workers.pool import get_arq_pool

settings = get_settings()

_EXTENSION_TO_TYPE = {
    "pdf": SlideFileType.PDF,
    "pptx": SlideFileType.PPTX,
    "md": SlideFileType.MD,
}


def _assert_can_manage_lesson(course: Course, user: User) -> None:
    if user.role != UserRole.ADMIN and course.teacher_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Bạn không có quyền quản lý bài học này."
        )


async def upload_slide_deck(
    db: AsyncSession, *, lesson_id: uuid.UUID, user: User, file: UploadFile
) -> SlideDeck:
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy bài học.")
    course = await db.get(Course, lesson.course_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học."
        )
    _assert_can_manage_lesson(course, user)

    extension = (file.filename or "").rsplit(".", 1)[-1].lower() if file.filename else ""
    file_type = _EXTENSION_TO_TYPE.get(extension)
    if file_type is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chỉ hỗ trợ file PDF, PPTX hoặc Markdown (.md).",
        )

    data = await file.read()
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    if len(data) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File vượt quá giới hạn {settings.max_upload_size_mb}MB.",
        )

    deck = SlideDeck(
        lesson_id=lesson_id,
        original_file_path="",
        file_type=file_type,
        status=SlideDeckStatus.PROCESSING,
    )
    db.add(deck)
    await db.flush()

    relative_path = storage_service.save_bytes(
        f"{lesson_id}/{deck.id}", f"original.{extension}", data
    )
    deck.original_file_path = relative_path
    await db.commit()
    await db.refresh(deck)

    pool = await get_arq_pool()
    await pool.enqueue_job("process_slide_deck_task", str(deck.id))

    return deck


async def get_latest_deck_status(db: AsyncSession, *, lesson_id: uuid.UUID) -> SlideDeck | None:
    return await db.scalar(
        select(SlideDeck)
        .where(SlideDeck.lesson_id == lesson_id)
        .order_by(SlideDeck.created_at.desc())
        .limit(1)
    )
