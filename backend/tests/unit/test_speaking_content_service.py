"""Unit tests for speaking_content_service (read-only catalog queries) —
AsyncSession is always mocked; the full real-data behavior (counts,
filtering, pagination against the actual imported 1208/420/231 rows) was
separately verified against the real dev database by calling the live
endpoints — see the final report for those curl-level checks."""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.services import speaking_content_service


def _mock_db(*, get_return: object = None, execute_return=None, scalar_return=None) -> MagicMock:
    db = MagicMock()
    db.get = AsyncMock(return_value=get_return)
    db.execute = AsyncMock(return_value=execute_return)
    db.scalar = AsyncMock(return_value=scalar_return)
    return db


class _FakeCategory:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _FakeTopic:
    def __init__(self, **kw):
        self.__dict__.update(kw)


# --- list_categories ---------------------------------------------------------


async def test_list_categories_maps_rows_with_topic_counts() -> None:
    cat1 = _FakeCategory(
        id=uuid.uuid4(), code="daily_conversation", name="Daily Conversation", description=None
    )
    cat2 = _FakeCategory(
        id=uuid.uuid4(), code="ielts_generated", name="IELTS-style", description=None
    )
    execute_result = MagicMock()
    execute_result.all = MagicMock(return_value=[(cat1, 10), (cat2, 0)])
    db = _mock_db(execute_return=execute_result)

    result = await speaking_content_service.list_categories(db)

    assert len(result) == 2
    assert result[0].code == "daily_conversation"
    assert result[0].topic_count == 10
    assert result[1].topic_count == 0


# --- list_topics_by_category: 404 on missing category -----------------------


async def test_list_topics_by_category_raises_404_when_category_missing() -> None:
    db = _mock_db(get_return=None)
    with pytest.raises(HTTPException) as exc_info:
        await speaking_content_service.list_topics_by_category(db, category_id=uuid.uuid4())
    assert exc_info.value.status_code == 404


# --- get_topic_detail: 404 on missing topic ---------------------------------


async def test_get_topic_detail_raises_404_when_topic_missing() -> None:
    db = _mock_db(get_return=None)
    with pytest.raises(HTTPException) as exc_info:
        await speaking_content_service.get_topic_detail(db, topic_id=uuid.uuid4())
    assert exc_info.value.status_code == 404


# --- list_vocabulary: 404 propagates, pagination math --------------------


async def test_list_vocabulary_raises_404_when_topic_missing() -> None:
    db = _mock_db(get_return=None)
    with pytest.raises(HTTPException) as exc_info:
        await speaking_content_service.list_vocabulary(
            db, topic_id=uuid.uuid4(), page=1, page_size=20, cefr_level=None
        )
    assert exc_info.value.status_code == 404


async def test_list_vocabulary_computes_total_pages_correctly() -> None:
    topic = _FakeTopic(id=uuid.uuid4())
    db = _mock_db(get_return=topic, scalar_return=45)
    scalars_result = MagicMock()
    scalars_result.all = MagicMock(return_value=[])
    execute_result = MagicMock()
    execute_result.scalars = MagicMock(return_value=scalars_result)
    db.execute = AsyncMock(return_value=execute_result)

    result = await speaking_content_service.list_vocabulary(
        db, topic_id=topic.id, page=1, page_size=20, cefr_level=None
    )

    assert result.page_info.total_items == 45
    assert result.page_info.total_pages == 3  # ceil(45/20)


async def test_list_vocabulary_zero_results_has_zero_total_pages() -> None:
    topic = _FakeTopic(id=uuid.uuid4())
    db = _mock_db(get_return=topic, scalar_return=0)
    scalars_result = MagicMock()
    scalars_result.all = MagicMock(return_value=[])
    execute_result = MagicMock()
    execute_result.scalars = MagicMock(return_value=scalars_result)
    db.execute = AsyncMock(return_value=execute_result)

    result = await speaking_content_service.list_vocabulary(
        db, topic_id=topic.id, page=1, page_size=20, cefr_level=None
    )

    assert result.page_info.total_items == 0
    assert result.page_info.total_pages == 0
    assert result.items == []


def test_clamp_page_size_bounds() -> None:
    assert speaking_content_service._clamp_page_size(0) == 1
    assert speaking_content_service._clamp_page_size(9999) == speaking_content_service.MAX_PAGE_SIZE
    assert speaking_content_service._clamp_page_size(20) == 20
