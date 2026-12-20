import uuid
from datetime import datetime

from pydantic import Field

from app.models.enums import SupportRequestStatus
from app.schemas.common import CamelModel


class SupportRequestCreate(CamelModel):
    lesson_id: uuid.UUID | None = None
    slide_page_id: uuid.UUID | None = None
    message: str = Field(min_length=1, max_length=2000)


class SupportRequestOut(CamelModel):
    id: uuid.UUID
    lesson_id: uuid.UUID | None = None
    slide_page_id: uuid.UUID | None = None
    message: str
    status: SupportRequestStatus
    created_at: datetime
