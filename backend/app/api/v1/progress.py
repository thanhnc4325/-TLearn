from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_active_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.analytics import ProgressOut
from app.services import progress_service

router = APIRouter(tags=["progress"])


@router.get("/progress/me", response_model=list[ProgressOut])
async def my_progress(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> list[ProgressOut]:
    rows = await progress_service.list_my_progress(db, user=current_user)
    return [
        ProgressOut(
            lesson_id=str(r.lesson_id),
            status=r.status.value,
            completed_at=r.completed_at.isoformat() if r.completed_at else None,
        )
        for r in rows
    ]
