"""Unit tests for local_chunk_creation.py (LOCAL-RAG-08C-5) — fully
offline. The AsyncSession is mocked; no real PostgreSQL, Ollama, or
OpenAI call is ever made, and no embedding provider is ever touched."""

import uuid
from unittest.mock import AsyncMock, MagicMock

from app.models.lesson import SlideChunk, SlidePage
from app.services.ai.local_chunk_creation import create_slide_chunks_without_embedding
from app.services.slide_processing import chunk_text


def _mock_db(existing_hash_rows: list) -> MagicMock:
    db = MagicMock()
    result = MagicMock()
    result.all.return_value = existing_hash_rows
    db.execute = AsyncMock(return_value=result)
    db.add = MagicMock()
    return db


def _page(text: str) -> SlidePage:
    return SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1,
        title="Page 1", extracted_text=text,
    )


async def test_creates_chunks_with_embedding_none() -> None:
    page = _page("Some real extracted text content for chunking.")
    lesson_id = uuid.uuid4()
    db = _mock_db(existing_hash_rows=[])

    created = await create_slide_chunks_without_embedding(db, page=page, lesson_id=lesson_id)

    assert len(created) >= 1
    for chunk in created:
        assert isinstance(chunk, SlideChunk)
        assert chunk.embedding is None
        assert chunk.slide_page_id == page.id
        assert chunk.lesson_id == lesson_id
    assert db.add.call_count == len(created)


async def test_preserves_content_and_hash_matching_chunk_text() -> None:
    text = "Vocab Focus: Blocker vs Impediment\nA blocker halts progress completely."
    page = _page(text)
    db = _mock_db(existing_hash_rows=[])

    created = await create_slide_chunks_without_embedding(db, page=page, lesson_id=uuid.uuid4())

    expected = chunk_text(text)
    assert [c.chunk_text for c in created] == [e.text for e in expected]
    assert [c.content_hash for c in created] == [e.content_hash for e in expected]


async def test_empty_text_yields_no_chunks_and_no_db_write() -> None:
    page = _page("")
    db = _mock_db(existing_hash_rows=[])

    created = await create_slide_chunks_without_embedding(db, page=page, lesson_id=uuid.uuid4())

    assert created == []
    db.execute.assert_not_called()
    db.add.assert_not_called()


async def test_never_touches_any_embedding_provider() -> None:
    """Trip-wire: this helper takes no provider argument at all and must
    never import/construct one -- verified structurally by the fact that
    creating chunks succeeds with a bare MagicMock db and no provider of
    any kind in scope."""
    page = _page("Some text.")
    db = _mock_db(existing_hash_rows=[])

    created = await create_slide_chunks_without_embedding(db, page=page, lesson_id=uuid.uuid4())

    assert len(created) >= 1
    assert all(c.embedding is None for c in created)


async def test_does_not_create_chunk_embedding_rows() -> None:
    """This module never imports or calls chunk_embedding_write_service --
    only SlideChunk rows are added, never ChunkEmbedding."""
    page = _page("Some text that produces a chunk.")
    db = _mock_db(existing_hash_rows=[])

    await create_slide_chunks_without_embedding(db, page=page, lesson_id=uuid.uuid4())

    for call in db.add.call_args_list:
        assert isinstance(call.args[0], SlideChunk)


async def test_idempotent_skips_already_existing_content_hash_for_same_page() -> None:
    text = "Vocab Focus: Blocker vs Impediment\nA blocker halts progress completely."
    page = _page(text)
    expected = chunk_text(text)
    assert len(expected) >= 1
    # simulate: this page's first chunk hash already exists in the DB
    already_existing = [(expected[0].content_hash,)]
    db = _mock_db(existing_hash_rows=already_existing)

    created = await create_slide_chunks_without_embedding(db, page=page, lesson_id=uuid.uuid4())

    created_hashes = {c.content_hash for c in created}
    assert expected[0].content_hash not in created_hashes
    assert len(created) == len(expected) - 1


async def test_rerunning_with_all_hashes_already_present_creates_nothing() -> None:
    text = "Vocab Focus: Blocker vs Impediment\nA blocker halts progress completely."
    page = _page(text)
    expected = chunk_text(text)
    already_existing = [(e.content_hash,) for e in expected]
    db = _mock_db(existing_hash_rows=already_existing)

    created = await create_slide_chunks_without_embedding(db, page=page, lesson_id=uuid.uuid4())

    assert created == []
    db.add.assert_not_called()


async def test_existing_hash_lookup_is_scoped_to_this_slide_page_id() -> None:
    page = _page("Some text.")
    db = _mock_db(existing_hash_rows=[])

    await create_slide_chunks_without_embedding(db, page=page, lesson_id=uuid.uuid4())

    compiled = str(db.execute.call_args.args[0].compile(compile_kwargs={"literal_binds": True}))
    assert str(page.id).replace("-", "") in compiled.replace("-", "")
