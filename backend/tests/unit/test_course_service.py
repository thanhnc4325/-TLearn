"""Unit tests for course_service — AsyncSession is mocked, no real DB."""

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.models.course import Course, Enrollment
from app.models.enums import CourseLevel, UserRole
from app.models.user import User
from app.schemas.course import CourseCreate, CourseUpdate
from app.services import course_service


def _make_user(**overrides) -> User:
    defaults = dict(
        id=uuid.uuid4(),
        email="t@example.com",
        hashed_password="x",
        full_name="Teacher",
        role=UserRole.TEACHER,
    )
    defaults.update(overrides)
    return User(**defaults)


def _make_course(*, teacher: User, **overrides) -> Course:
    defaults = dict(
        id=uuid.uuid4(),
        title="Business English",
        description="desc",
        level=CourseLevel.INTERMEDIATE,
        teacher_id=teacher.id,
        thumbnail_url=None,
        duration_hours=4.0,
        rating=0.0,
        created_at=datetime.now(UTC),
    )
    defaults.update(overrides)
    course = Course(**defaults)
    course.teacher = teacher
    return course


def _mock_db(
    *,
    get_result=None,
    scalar_result=None,
    execute_scalars: list | None = None,
    execute_rows: list | None = None,
) -> MagicMock:
    db = MagicMock()
    db.get = AsyncMock(return_value=get_result)
    db.scalar = AsyncMock(return_value=scalar_result)
    db.add = MagicMock()
    db.commit = AsyncMock()

    async def _refresh(obj) -> None:
        # Simulates what a real flush/commit would populate: SQLAlchemy's
        # column-level Python defaults (id, created_at, rating=0, ...) are
        # only applied on flush, not on plain __init__ — since commit/flush
        # are mocked no-ops here, fill them in ourselves.
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        if getattr(obj, "created_at", None) is None:
            obj.created_at = datetime.now(UTC)
        if isinstance(obj, Course) and obj.rating is None:
            obj.rating = 0.0

    db.refresh = AsyncMock(side_effect=_refresh)

    execute_result = MagicMock()
    execute_result.scalars.return_value.all.return_value = execute_scalars or []
    execute_result.all.return_value = execute_rows or []
    db.execute = AsyncMock(return_value=execute_result)
    return db


# --- list_courses ----------------------------------------------------------------------


async def test_list_courses_returns_mapped_courses() -> None:
    teacher = _make_user()
    course = _make_course(teacher=teacher)
    db = _mock_db(scalar_result=1, execute_scalars=[course])

    result = await course_service.list_courses(db)

    assert len(result) == 1
    assert result[0].id == course.id
    assert result[0].teacher_name == teacher.full_name


# --- get_course / get_course_out ------------------------------------------------------


async def test_get_course_returns_existing_course() -> None:
    teacher = _make_user()
    course = _make_course(teacher=teacher)
    db = _mock_db(get_result=course)

    result = await course_service.get_course(db, course.id)

    assert result is course


async def test_get_course_raises_404_when_missing() -> None:
    db = _mock_db(get_result=None)

    with pytest.raises(HTTPException) as exc_info:
        await course_service.get_course(db, uuid.uuid4())

    assert exc_info.value.status_code == 404


async def test_get_course_out_includes_computed_counts() -> None:
    teacher = _make_user()
    course = _make_course(teacher=teacher)
    db = _mock_db(get_result=course, scalar_result=3)

    result = await course_service.get_course_out(db, course.id)

    assert result.teacher_name == teacher.full_name
    assert result.total_lessons == 3
    assert result.enrolled_students_count == 3
    assert result.thumbnail == course.thumbnail_url


async def test_course_of_an_archived_teacher_shows_the_archive_label_instead_of_crashing() -> None:
    """Identity separation (i7f2d4e6a8b0): the teacher's login row is gone (relationship None); the course and its content stay."""
    from app.models.identity import ArchivedIdentity

    teacher = _make_user()
    course = _make_course(teacher=teacher)
    course.teacher = None
    archived = ArchivedIdentity(principal_id=course.teacher_id, original_role="teacher", display_label="Tài khoản đã lưu trữ · Giảng viên · 12345678",
                                archived_at=datetime.now(UTC), archived_via="operator", operation_id=uuid.uuid4())
    db = _mock_db(scalar_result=2)
    db.get = AsyncMock(side_effect=[course, archived])

    result = await course_service.get_course_out(db, course.id)

    assert result.teacher_name == "Tài khoản đã lưu trữ · Giảng viên · 12345678" and result.teacher_id == course.teacher_id


# --- create_course ---------------------------------------------------------------------


async def test_create_course_persists_and_returns_out_schema() -> None:
    teacher = _make_user()
    db = _mock_db(scalar_result=0)
    payload = CourseCreate(
        title="New Course", description="d", level=CourseLevel.BEGINNER, durationHours=2
    )

    result = await course_service.create_course(db, teacher=teacher, payload=payload)

    db.add.assert_called_once()
    db.commit.assert_awaited_once()
    assert result.title == "New Course"
    assert result.teacher_id == teacher.id
    assert result.teacher_name == teacher.full_name


# --- update_course: ownership -----------------------------------------------------------


async def test_update_course_allows_owning_teacher() -> None:
    teacher = _make_user()
    course = _make_course(teacher=teacher)
    db = _mock_db(get_result=course, scalar_result=0)

    result = await course_service.update_course(
        db, course_id=course.id, user=teacher, payload=CourseUpdate(title="Renamed")
    )

    assert result.title == "Renamed"
    assert course.title == "Renamed"


async def test_update_course_rejects_non_owning_teacher() -> None:
    owner = _make_user()
    other_teacher = _make_user(id=uuid.uuid4(), email="other@example.com")
    course = _make_course(teacher=owner)
    db = _mock_db(get_result=course)

    with pytest.raises(HTTPException) as exc_info:
        await course_service.update_course(
            db, course_id=course.id, user=other_teacher, payload=CourseUpdate(title="Hijack")
        )

    assert exc_info.value.status_code == 403


async def test_update_course_allows_admin_regardless_of_ownership() -> None:
    owner = _make_user()
    admin = _make_user(id=uuid.uuid4(), email="admin@example.com", role=UserRole.ADMIN)
    course = _make_course(teacher=owner)
    db = _mock_db(get_result=course, scalar_result=0)

    result = await course_service.update_course(
        db, course_id=course.id, user=admin, payload=CourseUpdate(title="Admin edit")
    )

    assert result.title == "Admin edit"


async def test_update_course_maps_thumbnail_field_to_thumbnail_url() -> None:
    teacher = _make_user()
    course = _make_course(teacher=teacher)
    db = _mock_db(get_result=course, scalar_result=0)

    await course_service.update_course(
        db,
        course_id=course.id,
        user=teacher,
        payload=CourseUpdate(thumbnail="https://example.com/x.png"),
    )

    assert course.thumbnail_url == "https://example.com/x.png"


# --- enroll_student ----------------------------------------------------------------------


async def test_enroll_student_creates_enrollment() -> None:
    student = _make_user(role=UserRole.STUDENT)
    teacher = _make_user()
    course = _make_course(teacher=teacher)
    # get_course succeeds, scalar_result=None means no existing enrollment
    db = _mock_db(get_result=course, scalar_result=None)

    result = await course_service.enroll_student(db, student=student, course_id=course.id)

    assert result.user_id == student.id
    assert result.course_id == course.id
    db.add.assert_called_once()


async def test_enroll_student_rejects_duplicate_enrollment() -> None:
    student = _make_user(role=UserRole.STUDENT)
    teacher = _make_user()
    course = _make_course(teacher=teacher)
    existing_enrollment = Enrollment(
        id=uuid.uuid4(),
        user_id=student.id,
        course_id=course.id,
        enrolled_at=datetime.now(UTC),
        progress_percent=0,
        completed_lessons_count=0,
    )
    db = _mock_db(get_result=course, scalar_result=existing_enrollment)

    with pytest.raises(HTTPException) as exc_info:
        await course_service.enroll_student(db, student=student, course_id=course.id)

    assert exc_info.value.status_code == 409


async def test_enroll_student_raises_404_for_missing_course() -> None:
    student = _make_user(role=UserRole.STUDENT)
    db = _mock_db(get_result=None)

    with pytest.raises(HTTPException) as exc_info:
        await course_service.enroll_student(db, student=student, course_id=uuid.uuid4())

    assert exc_info.value.status_code == 404


# --- list_student_enrollments --------------------------------------------------------------


async def test_list_student_enrollments_maps_rows() -> None:
    student = _make_user(role=UserRole.STUDENT)
    enrollment = Enrollment(
        id=uuid.uuid4(),
        user_id=student.id,
        course_id=uuid.uuid4(),
        enrolled_at=datetime.now(UTC),
        progress_percent=50,
        completed_lessons_count=2,
    )
    db = _mock_db(execute_scalars=[enrollment])

    result = await course_service.list_student_enrollments(db, student=student)

    assert len(result) == 1
    assert result[0].progress_percent == 50


# --- list_course_roster --------------------------------------------------------------------


async def test_list_course_roster_returns_students_for_owning_teacher() -> None:
    teacher = _make_user()
    course = _make_course(teacher=teacher)
    student = _make_user(role=UserRole.STUDENT, full_name="Student One", email="s1@example.com")
    enrollment = Enrollment(
        id=uuid.uuid4(),
        user_id=student.id,
        course_id=course.id,
        enrolled_at=datetime.now(UTC),
        progress_percent=40,
        completed_lessons_count=2,
    )
    db = _mock_db(get_result=course, execute_rows=[(enrollment, student, None)])

    result = await course_service.list_course_roster(db, course_id=course.id, user=teacher)

    assert len(result) == 1
    assert result[0].full_name == "Student One"
    assert result[0].progress_percent == 40


async def test_list_course_roster_keeps_an_archived_student_with_the_archive_label() -> None:
    """Identity separation (i7f2d4e6a8b0): no login row any more, the enrollment is still listed (label, no e-mail)."""
    from app.models.identity import ArchivedIdentity

    teacher = _make_user()
    course = _make_course(teacher=teacher)
    pid = uuid.uuid4()
    enrollment = Enrollment(id=uuid.uuid4(), user_id=pid, course_id=course.id, enrolled_at=datetime.now(UTC), progress_percent=10, completed_lessons_count=1)
    archived = ArchivedIdentity(principal_id=pid, original_role="student", display_label="Tài khoản đã lưu trữ · Học viên · 0f0f0f0f",
                                archived_at=datetime.now(UTC), archived_via="operator", operation_id=uuid.uuid4())
    db = _mock_db(get_result=course, execute_rows=[(enrollment, None, archived)])

    result = await course_service.list_course_roster(db, course_id=course.id, user=teacher)

    assert [(r.user_id, r.full_name, r.email) for r in result] == [(pid, "Tài khoản đã lưu trữ · Học viên · 0f0f0f0f", None)]


async def test_list_course_roster_rejects_non_owning_teacher() -> None:
    owner = _make_user()
    other_teacher = _make_user(id=uuid.uuid4(), email="other@example.com")
    course = _make_course(teacher=owner)
    db = _mock_db(get_result=course)

    with pytest.raises(HTTPException) as exc_info:
        await course_service.list_course_roster(db, course_id=course.id, user=other_teacher)

    assert exc_info.value.status_code == 403


async def test_list_course_roster_allows_admin() -> None:
    owner = _make_user()
    admin = _make_user(id=uuid.uuid4(), email="admin@example.com", role=UserRole.ADMIN)
    course = _make_course(teacher=owner)
    db = _mock_db(get_result=course, execute_rows=[])

    result = await course_service.list_course_roster(db, course_id=course.id, user=admin)

    assert result == []
