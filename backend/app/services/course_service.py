import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.course import Course, Enrollment
from app.models.identity import ArchivedIdentity
from app.models.enums import UserRole
from app.models.lesson import Lesson
from app.models.user import User
from app.schemas.course import CourseCreate, CourseOut, CourseUpdate, EnrollmentOut, RosterStudentOut
from app.services.identity_display import label_or_fallback, principal_name


async def _to_course_out(db: AsyncSession, course: Course) -> CourseOut:
    total_lessons = await db.scalar(
        select(func.count()).select_from(Lesson).where(Lesson.course_id == course.id)
    )
    enrolled_count = await db.scalar(
        select(func.count()).select_from(Enrollment).where(Enrollment.course_id == course.id)
    )
    return CourseOut(
        id=course.id,
        title=course.title,
        description=course.description,
        level=course.level,
        teacher_id=course.teacher_id,
        teacher_name=await principal_name(db, course.teacher_id, course.teacher),
        thumbnail=course.thumbnail_url,
        total_lessons=total_lessons or 0,
        duration_hours=course.duration_hours,
        enrolled_students_count=enrolled_count or 0,
        rating=course.rating,
        created_at=course.created_at,
    )


async def list_courses(db: AsyncSession) -> list[CourseOut]:
    result = await db.execute(select(Course).order_by(Course.created_at.desc()))
    courses = result.scalars().all()
    return [await _to_course_out(db, c) for c in courses]


async def get_course(db: AsyncSession, course_id: uuid.UUID) -> Course:
    course = await db.get(Course, course_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học."
        )
    return course


async def get_course_out(db: AsyncSession, course_id: uuid.UUID) -> CourseOut:
    return await _to_course_out(db, await get_course(db, course_id))


async def create_course(db: AsyncSession, *, teacher: User, payload: CourseCreate) -> CourseOut:
    course = Course(
        title=payload.title,
        description=payload.description,
        level=payload.level,
        teacher_id=teacher.id,
        thumbnail_url=payload.thumbnail,
        duration_hours=payload.duration_hours,
    )
    db.add(course)
    await db.commit()
    await db.refresh(course)
    course.teacher = teacher
    return await _to_course_out(db, course)


def _assert_course_owner(course: Course, user: User) -> None:
    if user.role != UserRole.ADMIN and course.teacher_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Bạn không sở hữu khóa học này."
        )


async def update_course(
    db: AsyncSession, *, course_id: uuid.UUID, user: User, payload: CourseUpdate
) -> CourseOut:
    course = await get_course(db, course_id)
    _assert_course_owner(course, user)

    for field, value in payload.model_dump(exclude_unset=True).items():
        if field == "thumbnail":
            course.thumbnail_url = value
        else:
            setattr(course, field, value)

    await db.commit()
    await db.refresh(course)
    return await _to_course_out(db, course)


async def enroll_student(db: AsyncSession, *, student: User, course_id: uuid.UUID) -> EnrollmentOut:
    await get_course(db, course_id)  # 404 if missing

    existing = await db.scalar(
        select(Enrollment).where(
            Enrollment.user_id == student.id, Enrollment.course_id == course_id
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Bạn đã đăng ký khóa học này rồi."
        )

    enrollment = Enrollment(
        user_id=student.id,
        course_id=course_id,
        enrolled_at=datetime.now(UTC),
        progress_percent=0,
        completed_lessons_count=0,
    )
    db.add(enrollment)
    await db.commit()
    await db.refresh(enrollment)
    return EnrollmentOut.model_validate(enrollment)


async def list_student_enrollments(db: AsyncSession, *, student: User) -> list[EnrollmentOut]:
    result = await db.execute(select(Enrollment).where(Enrollment.user_id == student.id))
    return [EnrollmentOut.model_validate(e) for e in result.scalars().all()]


async def list_course_roster(
    db: AsyncSession, *, course_id: uuid.UUID, user: User
) -> list[RosterStudentOut]:
    course = await get_course(db, course_id)
    _assert_course_owner(course, user)

    result = await db.execute(
        select(Enrollment, User, ArchivedIdentity)
        .outerjoin(User, Enrollment.user_id == User.id)
        .outerjoin(ArchivedIdentity, Enrollment.user_id == ArchivedIdentity.principal_id)   # archived students stay on the roster (label only)
        .where(Enrollment.course_id == course_id)
        .order_by(Enrollment.enrolled_at.desc())
    )
    return [
        RosterStudentOut(
            userId=enrollment.user_id,
            fullName=student.full_name if student is not None else label_or_fallback(archived),
            email=student.email if student is not None else None,
            enrolledAt=enrollment.enrolled_at,
            progressPercent=enrollment.progress_percent,
            completedLessonsCount=enrollment.completed_lessons_count,
        )
        for enrollment, student, archived in result.all()
    ]
