"""Unit tests for reembed_service.py (LOCAL-RAG-01) — fully offline. The
AsyncSession and the delegated write-service call are both
mocked/patched; no real PostgreSQL, Ollama, or OpenAI call is ever made."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from app.models.lesson import SlideChunk
from app.services.ai.chunk_embedding_write_service import ChunkEmbeddingWriteResult
from app.services.ai.embedding_config import ActiveEmbeddingConfig
from app.services.ai.reembed_service import reembed_lesson


def _identity() -> ActiveEmbeddingConfig:
    return ActiveEmbeddingConfig(
        provider_name="ollama", model="mxbai-embed-large",
        embedding_version="ollama-mxbai-embed-large-v1", dimension=1024, provider=MagicMock(),
    )


def _chunk(lesson_id: uuid.UUID) -> SlideChunk:
    return SlideChunk(
        id=uuid.uuid4(), slide_page_id=uuid.uuid4(), lesson_id=lesson_id,
        chunk_text="some text", content_hash="hash-1", embedding=[0.0] * 1536,
    )


def _mock_db(scalars_rows: list) -> MagicMock:
    db = MagicMock()
    select_result = MagicMock()
    select_result.scalars.return_value.all.return_value = scalars_rows
    db.execute = AsyncMock(return_value=select_result)
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    return db


def _compiled_sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


async def test_loads_only_chunks_scoped_to_the_given_lesson() -> None:
    lesson_id = uuid.uuid4()
    db = _mock_db(scalars_rows=[])

    with patch(
        "app.services.ai.reembed_service.embed_and_store_chunk_embeddings",
        AsyncMock(return_value=ChunkEmbeddingWriteResult(inserted=0, already_cached=0, conflicted=0)),
    ):
        await reembed_lesson(db, lesson_id=lesson_id, identity=_identity())

    db.execute.assert_awaited_once()
    compiled = _compiled_sql(db.execute.call_args.args[0])
    assert "slide_chunks" in compiled
    assert lesson_id.hex in compiled.replace("-", "")


async def test_delegates_loaded_chunks_and_identity_to_write_service() -> None:
    lesson_id = uuid.uuid4()
    chunk = _chunk(lesson_id)
    identity = _identity()
    db = _mock_db(scalars_rows=[chunk])
    write_mock = AsyncMock(
        return_value=ChunkEmbeddingWriteResult(inserted=1, already_cached=0, conflicted=0)
    )

    with patch("app.services.ai.reembed_service.embed_and_store_chunk_embeddings", write_mock):
        result = await reembed_lesson(db, lesson_id=lesson_id, identity=identity)

    write_mock.assert_awaited_once_with(db, chunks=[chunk], identity=identity)
    assert result.inserted == 1


async def test_returns_the_write_services_result_unchanged() -> None:
    lesson_id = uuid.uuid4()
    db = _mock_db(scalars_rows=[])
    expected = ChunkEmbeddingWriteResult(inserted=3, already_cached=2, conflicted=1)

    with patch(
        "app.services.ai.reembed_service.embed_and_store_chunk_embeddings",
        AsyncMock(return_value=expected),
    ):
        result = await reembed_lesson(db, lesson_id=lesson_id, identity=_identity())

    assert result is expected


async def test_never_commits_or_rolls_back() -> None:
    lesson_id = uuid.uuid4()
    db = _mock_db(scalars_rows=[])

    with patch(
        "app.services.ai.reembed_service.embed_and_store_chunk_embeddings",
        AsyncMock(return_value=ChunkEmbeddingWriteResult(inserted=0, already_cached=0, conflicted=0)),
    ):
        await reembed_lesson(db, lesson_id=lesson_id, identity=_identity())

    db.commit.assert_not_awaited()
    db.rollback.assert_not_awaited()


async def test_empty_lesson_passes_empty_chunks_list_through() -> None:
    lesson_id = uuid.uuid4()
    identity = _identity()
    db = _mock_db(scalars_rows=[])
    write_mock = AsyncMock(
        return_value=ChunkEmbeddingWriteResult(inserted=0, already_cached=0, conflicted=0)
    )

    with patch("app.services.ai.reembed_service.embed_and_store_chunk_embeddings", write_mock):
        await reembed_lesson(db, lesson_id=lesson_id, identity=identity)

    write_mock.assert_awaited_once_with(db, chunks=[], identity=identity)
