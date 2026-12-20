"""Unit tests for progress_service — AsyncSession is mocked, no real DB."""

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.analytics import Progress
from app.models.course import Enrollment
from app.models.enums import ProgressStatus, UserRole
from app.models.lesson import Lesson
from app.models.user import User
from app.services import progress_service


def _make_user(role: UserRole = UserRole.STUDENT) -> User:
    return User(
        id=uuid.uuid4(), email="s@example.com", hashed_password="x", full_name="Student", role=role
    )


def _mock_db(*, scalar_results: list | None = None, get_result=None) -> MagicMock:
    db = MagicMock()
    db.scalar = AsyncMock(side_effect=scalar_results if scalar_results is not None else [None])
    db.get = AsyncMock(return_value=get_result)
    db.add = MagicMock()
    db.flush = AsyncMock()
    db.commit = AsyncMock()

    async def _refresh(obj) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()

    db.refresh = AsyncMock(side_effect=_refresh)

    execute_result = MagicMock()
    execute_result.scalars.return_value.all.return_value = []
    db.execute = AsyncMock(return_value=execute_result)
    return db


# --- touch_in_progress ---------------------------------------------------------------


async def test_touch_in_progress_creates_row_when_none_exists() -> None:
    user = _make_user()
    db = _mock_db(scalar_results=[None])

    await progress_service.touch_in_progress(db, user=user, lesson_id=uuid.uuid4())

    db.add.assert_called_once()
    added = db.add.call_args.args[0]
    assert isinstance(added, Progress)
    assert added.status == ProgressStatus.IN_PROGRESS
    db.commit.assert_awaited_once()


async def test_touch_in_progress_upgrades_not_started_to_in_progress() -> None:
    user = _make_user()
    existing = Progress(
        id=uuid.uuid4(), user_id=user.id, lesson_id=uuid.uuid4(), status=ProgressStatus.NOT_STARTED
    )
    db = _mock_db(scalar_results=[existing])

    await progress_service.touch_in_progress(db, user=user, lesson_id=existing.lesson_id)

    assert existing.status == ProgressStatus.IN_PROGRESS
    db.commit.assert_awaited_once()


async def test_touch_in_progress_does_not_downgrade_completed() -> None:
    user = _make_user()
    existing = Progress(
        id=uuid.uuid4(), user_id=user.id, lesson_id=uuid.uuid4(), status=ProgressStatus.COMPLETED
    )
    db = _mock_db(scalar_results=[existing])

    await progress_service.touch_in_progress(db, user=user, lesson_id=existing.lesson_id)

    assert existing.status == ProgressStatus.COMPLETED
    db.commit.assert_not_awaited()


async def test_touch_in_progress_is_noop_for_teacher() -> None:
    teacher = _make_user(role=UserRole.TEACHER)
    db = _mock_db()

    await progress_service.touch_in_progress(db, user=teacher, lesson_id=uuid.uuid4())

    db.scalar.assert_not_awaited()
    db.add.assert_not_called()


# --- mark_completed --------------------------------------------------------------------


async def test_mark_completed_raises_value_error_for_missing_lesson() -> None:
    db = _mock_db(get_result=None)

    with pytest.raises(ValueError, match="Lesson not found"):
        await progress_service.mark_completed(db, user=_make_user(), lesson_id=uuid.uuid4())


async def test_mark_completed_creates_new_progress_row() -> None:
    course_id = uuid.uuid4()
    lesson = Lesson(id=uuid.uuid4(), course_id=course_id, title="L1", order_index=0)
    user = _make_user()
    # scalar() is called for: existing Progress lookup, then inside
    # _refresh_enrollment_progress for Enrollment lookup.
    db = _mock_db(get_result=lesson, scalar_results=[None, None])

    progress = await progress_service.mark_completed(db, user=user, lesson_id=lesson.id)

    assert progress.status == ProgressStatus.COMPLETED
    assert progress.completed_at is not None
    db.add.assert_called_once()
    db.commit.assert_awaited_once()


async def test_mark_completed_updates_existing_progress_and_enrollment_percent() -> None:
    course_id = uuid.uuid4()
    lesson = Lesson(id=uuid.uuid4(), course_id=course_id, title="L1", order_index=0)
    user = _make_user()
    existing_progress = Progress(
        id=uuid.uuid4(), user_id=user.id, lesson_id=lesson.id, status=ProgressStatus.IN_PROGRESS
    )
    enrollment = Enrollment(
        id=uuid.uuid4(),
        user_id=user.id,
        course_id=course_id,
        enrolled_at=datetime.now(UTC),
        progress_percent=0,
        completed_lessons_count=0,
    )
    # scalar() call order inside mark_completed -> _refresh_enrollment_progress:
    # 1) existing Progress, 2) Enrollment, 3) total_lessons count, 4) completed_count
    db = _mock_db(get_result=lesson, scalar_results=[existing_progress, enrollment, 4, 2])

    progress = await progress_service.mark_completed(db, user=user, lesson_id=lesson.id)

    assert progress is existing_progress
    assert progress.status == ProgressStatus.COMPLETED
    assert enrollment.completed_lessons_count == 2
    assert enrollment.progress_percent == 50.0


async def test_mark_completed_flushes_before_refreshing_enrollment_progress() -> None:
    """Round-8 acceptance-testing regression: the session is autoflush=False
    (db/session.py), so the newly-added Progress row must be flushed before
    _refresh_enrollment_progress()'s COUNT query runs, or it undercounts by
    exactly the lesson being completed right now (a real bug found live: a
    student's first-ever lesson completion in a course left the
    enrollment/roster showing 0% instead of reflecting that completion)."""
    course_id = uuid.uuid4()
    lesson = Lesson(id=uuid.uuid4(), course_id=course_id, title="L1", order_index=0)
    user = _make_user()
    enrollment = Enrollment(
        id=uuid.uuid4(),
        user_id=user.id,
        course_id=course_id,
        enrolled_at=datetime.now(UTC),
        progress_percent=0,
        completed_lessons_count=0,
    )
    # scalar() call order: 1) existing Progress (None -> new row), 2) Enrollment,
    # 3) total_lessons, 4) completed_count. completed_count=1 here is only
    # correct if the new Progress row was flushed first.
    db = _mock_db(get_result=lesson, scalar_results=[None, enrollment, 1, 1])
    call_order: list[str] = []
    db.flush.side_effect = lambda: call_order.append("flush")
    original_scalar = db.scalar

    async def _tracking_scalar(*args, **kwargs):
        call_order.append("scalar")
        return await original_scalar(*args, **kwargs)

    db.scalar = _tracking_scalar

    await progress_service.mark_completed(db, user=user, lesson_id=lesson.id)

    db.flush.assert_awaited_once()
    assert enrollment.completed_lessons_count == 1
    assert enrollment.progress_percent == 100.0
    # flush must happen after the Progress lookup/add but before the
    # Enrollment/count scalar queries inside _refresh_enrollment_progress.
    assert call_order.index("flush") == 1
    assert call_order[1:] == ["flush", "scalar", "scalar", "scalar"]


async def test_mark_completed_skips_enrollment_update_when_not_enrolled() -> None:
    lesson = Lesson(id=uuid.uuid4(), course_id=uuid.uuid4(), title="L1", order_index=0)
    user = _make_user()
    db = _mock_db(get_result=lesson, scalar_results=[None, None])  # no progress, no enrollment

    progress = await progress_service.mark_completed(db, user=user, lesson_id=lesson.id)

    assert progress.status == ProgressStatus.COMPLETED  # still marks progress even if not enrolled


# --- list_my_progress --------------------------------------------------------------------


async def test_list_my_progress_returns_rows_for_user() -> None:
    user = _make_user()
    db = _mock_db()
    db.execute.return_value.scalars.return_value.all.return_value = [
        Progress(
            id=uuid.uuid4(),
            user_id=user.id,
            lesson_id=uuid.uuid4(),
            status=ProgressStatus.IN_PROGRESS,
        )
    ]

    result = await progress_service.list_my_progress(db, user=user)

    assert len(result) == 1
