"""Read-only endpoints for the Speaking Practice content catalog (SpeakUp
import). Deliberately a separate router/file from speaking.py (which owns
submission create/read) — keeps the submission flow's file small and this
catalog's listing/pagination concerns isolated, per the project's existing
one-router-per-concern convention (courses.py vs lessons.py vs chat.py).

Any authenticated user may browse this content (students need it to pick a
topic to practice; teachers/admins may want to preview it) — unlike
Speaking submission itself, which is STUDENT-only. No ownership/enrollment
check applies here since this catalog isn't scoped to any course/teacher.
"""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.speaking_content import (
    SpeakingCategoryOut,
    SpeakingQuestionPageOut,
    SpeakingReferenceSentencePageOut,
    SpeakingTopicDetailOut,
    SpeakingTopicSummaryOut,
    SpeakingVocabularyPageOut,
)
from app.services import speaking_content_service

router = APIRouter(tags=["speaking-content"])


@router.get("/speaking/categories", response_model=list[SpeakingCategoryOut])
async def list_speaking_categories(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> list[SpeakingCategoryOut]:
    return await speaking_content_service.list_categories(db)


@router.get(
    "/speaking/categories/{category_id}/topics", response_model=list[SpeakingTopicSummaryOut]
)
async def list_speaking_topics(
    category_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> list[SpeakingTopicSummaryOut]:
    return await speaking_content_service.list_topics_by_category(db, category_id=category_id)


@router.get("/speaking/topics/{topic_id}", response_model=SpeakingTopicDetailOut)
async def get_speaking_topic(
    topic_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> SpeakingTopicDetailOut:
    return await speaking_content_service.get_topic_detail(db, topic_id=topic_id)


@router.get("/speaking/topics/{topic_id}/vocabulary", response_model=SpeakingVocabularyPageOut)
async def list_speaking_vocabulary(
    topic_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    cefr_level: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> SpeakingVocabularyPageOut:
    return await speaking_content_service.list_vocabulary(
        db, topic_id=topic_id, page=page, page_size=page_size, cefr_level=cefr_level
    )


@router.get(
    "/speaking/topics/{topic_id}/sentences", response_model=SpeakingReferenceSentencePageOut
)
async def list_speaking_sentences(
    topic_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    cefr_level: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> SpeakingReferenceSentencePageOut:
    return await speaking_content_service.list_sentences(
        db, topic_id=topic_id, page=page, page_size=page_size, cefr_level=cefr_level
    )


@router.get("/speaking/topics/{topic_id}/questions", response_model=SpeakingQuestionPageOut)
async def list_speaking_questions(
    topic_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    cefr_level: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> SpeakingQuestionPageOut:
    return await speaking_content_service.list_questions(
        db, topic_id=topic_id, page=page, page_size=page_size, cefr_level=cefr_level
    )
