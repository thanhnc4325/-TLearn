from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.support import SupportRequestCreate, SupportRequestOut
from app.services import lesson_service, support_service

router = APIRouter(tags=["support"])


@router.post("/support-requests", response_model=SupportRequestOut)
async def create_support_request(
    payload: SupportRequestCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SupportRequestOut:
    if payload.lesson_id is not None:
        await lesson_service.assert_can_view_lesson_id(
            db, lesson_id=payload.lesson_id, user=current_user
        )
    request = await support_service.create_support_request(db, user=current_user, payload=payload)
    return SupportRequestOut.model_validate(request)
