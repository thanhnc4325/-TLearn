import uuid
from datetime import datetime

from app.models.enums import CourseLevel
from app.schemas.common import CamelModel


class CourseOut(CamelModel):
    id: uuid.UUID
    title: str
    description: str
    level: CourseLevel
    teacher_id: uuid.UUID
    teacher_name: str
    thumbnail: str | None = None
    total_lessons: int
    duration_hours: float
    enrolled_students_count: int
    rating: float
    created_at: datetime


class CourseCreate(CamelModel):
    title: str
    description: str = ""
    level: CourseLevel
    thumbnail: str | None = None
    duration_hours: float = 0


class CourseUpdate(CamelModel):
    title: str | None = None
    description: str | None = None
    level: CourseLevel | None = None
    thumbnail: str | None = None
    duration_hours: float | None = None


class EnrollmentOut(CamelModel):
    id: uuid.UUID
    user_id: uuid.UUID
    course_id: uuid.UUID
    enrolled_at: datetime
    progress_percent: float
    completed_lessons_count: int
    last_accessed_lesson_id: uuid.UUID | None = None


class RosterStudentOut(CamelModel):
    user_id: uuid.UUID
    full_name: str
    email: str | None = None   # None: the student's login identity was archived (history kept, e-mail sealed)
    enrolled_at: datetime
    progress_percent: float
    completed_lessons_count: int
