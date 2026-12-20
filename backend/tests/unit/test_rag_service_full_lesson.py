"""Unit tests for `rag_service.get_all_lesson_slide_pages` (LOCAL-AI-12E) —
the full-lesson-summary retrieval path. Deliberately does NOT touch
SlideChunk/ChunkEmbedding at all (see the function's own docstring); these
tests only exercise the SlideDeck/SlidePage query. AsyncSession is mocked;
no real DB call is ever made."""

import uuid
from unittest.mock import AsyncMock, MagicMock

from app.models.enums import SlideDeckStatus
from app.models.lesson import SlideDeck, SlidePage
from app.services.ai.rag_service import get_all_lesson_slide_pages


def _mock_db_scalar(deck) -> MagicMock:
    db = MagicMock()
    db.scalar = AsyncMock(return_value=deck)
    return db


def _compiled_sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


def _page(deck_id: uuid.UUID, page_number: int) -> SlidePage:
    return SlidePage(
        id=uuid.uuid4(),
        slide_deck_id=deck_id,
        page_number=page_number,
        title=f"Page {page_number}",
        extracted_text=f"content of page {page_number}",
    )


async def test_query_filters_by_lesson_id_and_ready_status() -> None:
    lesson_id = uuid.uuid4()
    db = _mock_db_scalar(None)

    await get_all_lesson_slide_pages(db, lesson_id=lesson_id)

    db.scalar.assert_awaited_once()
    compiled = _compiled_sql(db.scalar.call_args.args[0])
    assert lesson_id.hex in compiled.replace("-", "")
    assert SlideDeckStatus.READY.value in compiled


async def test_returns_empty_list_when_no_ready_deck() -> None:
    db = _mock_db_scalar(None)

    result = await get_all_lesson_slide_pages(db, lesson_id=uuid.uuid4())

    assert result == []


async def test_returns_pages_sorted_by_page_number_not_insert_order() -> None:
    deck_id = uuid.uuid4()
    # Deliberately out of order, as the relationship's own ordering might
    # not be exercised at all by a mock -- the function must not rely on
    # whatever order `.pages` happens to already be in.
    deck = MagicMock(spec=SlideDeck)
    deck.pages = [_page(deck_id, 3), _page(deck_id, 1), _page(deck_id, 2)]
    db = _mock_db_scalar(deck)

    result = await get_all_lesson_slide_pages(db, lesson_id=uuid.uuid4())

    assert [p.page_number for p in result] == [1, 2, 3]


async def test_returns_all_pages_of_the_deck() -> None:
    deck_id = uuid.uuid4()
    deck = MagicMock(spec=SlideDeck)
    deck.pages = [_page(deck_id, n) for n in range(1, 19)]  # 18 slides
    db = _mock_db_scalar(deck)

    result = await get_all_lesson_slide_pages(db, lesson_id=uuid.uuid4())

    assert len(result) == 18
    assert [p.page_number for p in result] == list(range(1, 19))
