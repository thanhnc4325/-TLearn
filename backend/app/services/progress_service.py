import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.analytics import Progress
from app.models.course import Enrollment
from app.models.enums import ProgressStatus, UserRole
from app.models.lesson import Lesson
from app.models.user import User


async def touch_in_progress(db: AsyncSession, *, user: User, lesson_id: uuid.UUID) -> None:
    """Marks a lesson in_progress the first time a student opens it.
    No-op for teachers/admins (Progress only tracks student learning)."""
    if user.role != UserRole.STUDENT:
        return

    progress = await db.scalar(
        select(Progress).where(Progress.user_id == user.id, Progress.lesson_id == lesson_id)
    )
    if progress is None:
        db.add(Progress(user_id=user.id, lesson_id=lesson_id, status=ProgressStatus.IN_PROGRESS))
        await db.commit()
    elif progress.status == ProgressStatus.NOT_STARTED:
        progress.status = ProgressStatus.IN_PROGRESS
        await db.commit()


async def mark_completed(db: AsyncSession, *, user: User, lesson_id: uuid.UUID) -> Progress:
    lesson = await db.get(Lesson, lesson_id)
    if lesson is None:
        raise ValueError("Lesson not found")

    progress = await db.scalar(
        select(Progress).where(Progress.user_id == user.id, Progress.lesson_id == lesson_id)
    )
    now = datetime.now(UTC)
    if progress is None:
        progress = Progress(
            user_id=user.id, lesson_id=lesson_id, status=ProgressStatus.COMPLETED, completed_at=now
        )
        db.add(progress)
    else:
        progress.status = ProgressStatus.COMPLETED
        progress.completed_at = now

    # The session is autoflush=False (see db/session.py) -- without this,
    # _refresh_enrollment_progress()'s COUNT query below would not see the
    # Progress row just added/updated above, undercounting
    # completed_lessons_count/progress_percent by exactly the lesson being
    # completed right now (a real bug found via round-8 acceptance testing:
    # the roster/enrollment showed 0% after a student's first-ever lesson
    # completion in a course).
    await db.flush()
    await _refresh_enrollment_progress(db, user=user, course_id=lesson.course_id)
    await db.commit()
    await db.refresh(progress)
    return progress


async def _refresh_enrollment_progress(
    db: AsyncSession, *, user: User, course_id: uuid.UUID
) -> None:
    enrollment = await db.scalar(
        select(Enrollment).where(Enrollment.user_id == user.id, Enrollment.course_id == course_id)
    )
    if enrollment is None:
        return

    total_lessons = await db.scalar(
        select(func.count()).select_from(Lesson).where(Lesson.course_id == course_id)
    )
    lesson_ids_subq = select(Lesson.id).where(Lesson.course_id == course_id)
    completed_count = await db.scalar(
        select(func.count())
        .select_from(Progress)
        .where(
            Progress.user_id == user.id,
            Progress.lesson_id.in_(lesson_ids_subq),
            Progress.status == ProgressStatus.COMPLETED,
        )
    )

    enrollment.completed_lessons_count = completed_count or 0
    enrollment.progress_percent = (
        round(100 * (completed_count or 0) / total_lessons, 2) if total_lessons else 0
    )


async def list_my_progress(db: AsyncSession, *, user: User) -> list[Progress]:
    result = await db.execute(select(Progress).where(Progress.user_id == user.id))
    return list(result.scalars().all())
