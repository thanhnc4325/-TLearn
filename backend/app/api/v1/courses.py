import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_active_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.course import CourseCreate, CourseOut, CourseUpdate, EnrollmentOut, RosterStudentOut
from app.services import course_service

router = APIRouter(tags=["courses"])


@router.get("/courses", response_model=list[CourseOut])
async def list_courses(db: AsyncSession = Depends(get_db)) -> list[CourseOut]:
    return await course_service.list_courses(db)


@router.get("/enrollments/me", response_model=list[EnrollmentOut])
async def my_enrollments(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> list[EnrollmentOut]:
    return await course_service.list_student_enrollments(db, student=current_user)


@router.get("/courses/{course_id}", response_model=CourseOut)
async def get_course(course_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> CourseOut:
    return await course_service.get_course_out(db, course_id)


@router.post("/courses", response_model=CourseOut)
async def create_course(
    payload: CourseCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> CourseOut:
    return await course_service.create_course(db, teacher=current_user, payload=payload)


@router.patch("/courses/{course_id}", response_model=CourseOut)
async def update_course(
    course_id: uuid.UUID,
    payload: CourseUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> CourseOut:
    return await course_service.update_course(
        db, course_id=course_id, user=current_user, payload=payload
    )


@router.get("/courses/{course_id}/students", response_model=list[RosterStudentOut])
async def get_course_roster(
    course_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> list[RosterStudentOut]:
    return await course_service.list_course_roster(db, course_id=course_id, user=current_user)


@router.post("/courses/{course_id}/enroll", response_model=EnrollmentOut)
async def enroll_course(
    course_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> EnrollmentOut:
    return await course_service.enroll_student(db, student=current_user, course_id=course_id)
