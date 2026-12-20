"""Server-timed live capture API (D9 track). Mounted only when CAPTURE_V2_ENABLED is on (default OFF). Student-only. The client never sends a time: it sends numbered binary chunks."""
import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import require_active_role
from app.core.rate_limit import get_redis
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.services.capture import service

router = APIRouter(prefix="/speaking/capture", tags=["speaking-capture"])
Student = Depends(require_active_role(UserRole.STUDENT))


@router.post("/sessions", status_code=201)
async def start(db: AsyncSession = Depends(get_db), user: User = Student) -> dict:
    return await service.start_session(db, user)


@router.get("/sessions/{session_id}")
async def view(session_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Student) -> dict:
    return await service.session_view(db, user, session_id)


@router.put("/sessions/{session_id}/chunks/{seq}")
async def chunk(session_id: uuid.UUID, seq: int, request: Request, db: AsyncSession = Depends(get_db), user: User = Student) -> dict:
    data = await request.body()
    return await service.ingest_chunk(db, user, session_id, seq, data)


class FinishIn(BaseModel):
    topic: str = Field(min_length=1, max_length=255)
    sentence_id: uuid.UUID | None = None
    question_id: uuid.UUID | None = None
    model_option_id: str | None = Field(None, max_length=64)


@router.post("/sessions/{session_id}/finish", status_code=201)
async def finish(session_id: uuid.UUID, body: FinishIn, db: AsyncSession = Depends(get_db), user: User = Student) -> dict:
    if body.model_option_id is not None:        # same server-side validation as POST /speaking/submissions: the client's option id is never trusted
        from app.services.speaking import ai_scoring_service

        await ai_scoring_service.resolve_for_submit(db, user, body.model_option_id)
    return await service.finish(db, user, session_id, get_redis(), topic=body.topic, sentence_id=body.sentence_id, question_id=body.question_id, model_option_id=body.model_option_id)
