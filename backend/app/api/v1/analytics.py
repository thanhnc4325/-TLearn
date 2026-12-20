import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_active_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.analytics import CourseAnalyticsOut, StudentAnalyticsOut
from app.services import analytics_service

router = APIRouter(tags=["analytics"])


@router.get("/analytics/me", response_model=StudentAnalyticsOut)
async def get_my_analytics(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> StudentAnalyticsOut:
    return await analytics_service.get_student_analytics(db, user=current_user)


@router.get("/analytics/courses/{course_id}", response_model=CourseAnalyticsOut)
async def get_course_analytics(
    course_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> CourseAnalyticsOut:
    return await analytics_service.get_course_analytics(db, course_id=course_id, user=current_user)


@router.get("/analytics/courses/{course_id}/ai-questions")
async def get_course_ai_questions(
    course_id: uuid.UUID,
    only_flagged: bool = False,
    limit: int = 50,
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> dict:
    """Round 16: questions students asked the AI tutor in this course (no student identity) and their feedback on the answers."""
    return await analytics_service.get_course_ai_questions(
        db, course_id=course_id, user=current_user, only_flagged=only_flagged, limit=limit, offset=offset
    )
