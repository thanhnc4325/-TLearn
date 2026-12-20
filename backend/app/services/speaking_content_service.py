"""Read-only query layer for the Speaking Practice content catalog
(categories/topics/vocabulary/sentences/questions imported from the
SpeakUp CSV export — see speaking_content_import_service.py). Never
writes; all mutation happens only in the importer."""

import uuid

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.speaking_content import (
    SpeakingCategory,
    SpeakingQuestion,
    SpeakingReferenceSentence,
    SpeakingTopic,
    SpeakingVocabularyItem,
)
from app.schemas.speaking_content import (
    PageInfoOut,
    SpeakingCategoryOut,
    SpeakingQuestionOut,
    SpeakingQuestionPageOut,
    SpeakingReferenceSentenceOut,
    SpeakingReferenceSentencePageOut,
    SpeakingTopicDetailOut,
    SpeakingTopicSummaryOut,
    SpeakingVocabularyItemOut,
    SpeakingVocabularyPageOut,
)

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def _clamp_page_size(page_size: int) -> int:
    return max(1, min(page_size, MAX_PAGE_SIZE))


async def list_categories(db: AsyncSession) -> list[SpeakingCategoryOut]:
    count_subq = (
        select(
            SpeakingTopic.category_id.label("category_id"),
            func.count(SpeakingTopic.id).label("topic_count"),
        )
        .group_by(SpeakingTopic.category_id)
        .subquery()
    )
    result = await db.execute(
        select(SpeakingCategory, func.coalesce(count_subq.c.topic_count, 0))
        .outerjoin(count_subq, count_subq.c.category_id == SpeakingCategory.id)
        .order_by(SpeakingCategory.order_index)
    )
    return [
        SpeakingCategoryOut(
            id=category.id,
            code=category.code,
            name=category.name,
            description=category.description,
            topic_count=topic_count,
        )
        for category, topic_count in result.all()
    ]


async def _get_category_or_404(db: AsyncSession, category_id: uuid.UUID) -> SpeakingCategory:
    category = await db.get(SpeakingCategory, category_id)
    if category is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy danh mục luyện nói."
        )
    return category


async def _content_counts_by_topic(
    db: AsyncSession, topic_ids: list[uuid.UUID]
) -> tuple[dict[uuid.UUID, int], dict[uuid.UUID, int], dict[uuid.UUID, int]]:
    if not topic_ids:
        return {}, {}, {}
    vocab_rows = (
        await db.execute(
            select(SpeakingVocabularyItem.topic_id, func.count(SpeakingVocabularyItem.id))
            .where(SpeakingVocabularyItem.topic_id.in_(topic_ids))
            .group_by(SpeakingVocabularyItem.topic_id)
        )
    ).all()
    sentence_rows = (
        await db.execute(
            select(SpeakingReferenceSentence.topic_id, func.count(SpeakingReferenceSentence.id))
            .where(SpeakingReferenceSentence.topic_id.in_(topic_ids))
            .group_by(SpeakingReferenceSentence.topic_id)
        )
    ).all()
    question_rows = (
        await db.execute(
            select(SpeakingQuestion.topic_id, func.count(SpeakingQuestion.id))
            .where(SpeakingQuestion.topic_id.in_(topic_ids))
            .group_by(SpeakingQuestion.topic_id)
        )
    ).all()
    return dict(vocab_rows), dict(sentence_rows), dict(question_rows)


async def list_topics_by_category(
    db: AsyncSession, *, category_id: uuid.UUID
) -> list[SpeakingTopicSummaryOut]:
    await _get_category_or_404(db, category_id)
    topics = (
        (
            await db.execute(
                select(SpeakingTopic)
                .where(SpeakingTopic.category_id == category_id)
                .order_by(SpeakingTopic.order_index)
            )
        )
        .scalars()
        .all()
    )
    vocab_counts, sentence_counts, question_counts = await _content_counts_by_topic(
        db, [t.id for t in topics]
    )
    return [
        SpeakingTopicSummaryOut(
            id=t.id,
            category_id=t.category_id,
            external_code=t.external_code,
            title=t.title,
            vocabulary_count=vocab_counts.get(t.id, 0),
            sentence_count=sentence_counts.get(t.id, 0),
            question_count=question_counts.get(t.id, 0),
        )
        for t in topics
    ]


async def _get_topic_or_404(db: AsyncSession, topic_id: uuid.UUID) -> SpeakingTopic:
    topic = await db.get(SpeakingTopic, topic_id)
    if topic is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy chủ đề luyện nói."
        )
    return topic


async def get_topic_detail(db: AsyncSession, *, topic_id: uuid.UUID) -> SpeakingTopicDetailOut:
    topic = await _get_topic_or_404(db, topic_id)
    category = await db.get(SpeakingCategory, topic.category_id)
    vocab_counts, sentence_counts, question_counts = await _content_counts_by_topic(
        db, [topic.id]
    )
    return SpeakingTopicDetailOut(
        id=topic.id,
        category_id=topic.category_id,
        category_code=category.code if category else "",
        external_code=topic.external_code,
        title=topic.title,
        vocabulary_count=vocab_counts.get(topic.id, 0),
        sentence_count=sentence_counts.get(topic.id, 0),
        question_count=question_counts.get(topic.id, 0),
    )


async def list_vocabulary(
    db: AsyncSession, *, topic_id: uuid.UUID, page: int, page_size: int, cefr_level: str | None
) -> SpeakingVocabularyPageOut:
    await _get_topic_or_404(db, topic_id)
    page = max(1, page)
    page_size = _clamp_page_size(page_size)

    conditions = [SpeakingVocabularyItem.topic_id == topic_id]
    if cefr_level:
        conditions.append(SpeakingVocabularyItem.cefr_level == cefr_level)

    total_items = (
        await db.scalar(
            select(func.count(SpeakingVocabularyItem.id)).where(*conditions)
        )
    ) or 0
    rows = (
        (
            await db.execute(
                select(SpeakingVocabularyItem)
                .where(*conditions)
                .order_by(
                    SpeakingVocabularyItem.source_file, SpeakingVocabularyItem.source_row_number
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    total_pages = (total_items + page_size - 1) // page_size if total_items else 0
    return SpeakingVocabularyPageOut(
        items=[SpeakingVocabularyItemOut.model_validate(r) for r in rows],
        page_info=PageInfoOut(
            page=page, page_size=page_size, total_items=total_items, total_pages=total_pages
        ),
    )


async def list_sentences(
    db: AsyncSession, *, topic_id: uuid.UUID, page: int, page_size: int, cefr_level: str | None
) -> SpeakingReferenceSentencePageOut:
    await _get_topic_or_404(db, topic_id)
    page = max(1, page)
    page_size = _clamp_page_size(page_size)

    conditions = [SpeakingReferenceSentence.topic_id == topic_id]
    if cefr_level:
        conditions.append(SpeakingReferenceSentence.cefr_level == cefr_level)

    total_items = (
        await db.scalar(select(func.count(SpeakingReferenceSentence.id)).where(*conditions))
    ) or 0
    rows = (
        (
            await db.execute(
                select(SpeakingReferenceSentence)
                .where(*conditions)
                .order_by(
                    SpeakingReferenceSentence.source_file,
                    SpeakingReferenceSentence.source_row_number,
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    total_pages = (total_items + page_size - 1) // page_size if total_items else 0
    return SpeakingReferenceSentencePageOut(
        items=[SpeakingReferenceSentenceOut.model_validate(r) for r in rows],
        page_info=PageInfoOut(
            page=page, page_size=page_size, total_items=total_items, total_pages=total_pages
        ),
    )


async def list_questions(
    db: AsyncSession, *, topic_id: uuid.UUID, page: int, page_size: int, cefr_level: str | None
) -> SpeakingQuestionPageOut:
    await _get_topic_or_404(db, topic_id)
    page = max(1, page)
    page_size = _clamp_page_size(page_size)

    conditions = [SpeakingQuestion.topic_id == topic_id]
    if cefr_level:
        conditions.append(SpeakingQuestion.cefr_level == cefr_level)

    total_items = (
        await db.scalar(select(func.count(SpeakingQuestion.id)).where(*conditions))
    ) or 0
    rows = (
        (
            await db.execute(
                select(SpeakingQuestion)
                .where(*conditions)
                .order_by(SpeakingQuestion.source_file, SpeakingQuestion.source_row_number)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    total_pages = (total_items + page_size - 1) // page_size if total_items else 0
    return SpeakingQuestionPageOut(
        items=[SpeakingQuestionOut.model_validate(r) for r in rows],
        page_info=PageInfoOut(
            page=page, page_size=page_size, total_items=total_items, total_pages=total_pages
        ),
    )
