from sqlalchemy.ext.asyncio import AsyncSession

from app.models.support import SupportRequest
from app.models.user import User
from app.schemas.support import SupportRequestCreate


async def create_support_request(
    db: AsyncSession, *, user: User, payload: SupportRequestCreate
) -> SupportRequest:
    request = SupportRequest(
        user_id=user.id,
        lesson_id=payload.lesson_id,
        slide_page_id=payload.slide_page_id,
        message=payload.message,
    )
    db.add(request)
    await db.commit()
    await db.refresh(request)
    return request
