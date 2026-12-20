"""Unit tests for chunk_embedding_write_service.py — fully offline. The
AsyncSession and EmbeddingProvider are both mocked; no real PostgreSQL or
Ollama/OpenAI call is ever made."""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.lesson import SlideChunk
from app.services.ai.chunk_embedding_write_service import (
    ChunkEmbeddingWriteError,
    embed_and_store_chunk_embeddings,
)
from app.services.ai.embedding_config import ActiveEmbeddingConfig


def _identity(dimension: int = 1024) -> ActiveEmbeddingConfig:
    provider = MagicMock()
    provider.embed_documents = AsyncMock(return_value=[])
    return ActiveEmbeddingConfig(
        provider_name="ollama",
        model="mxbai-embed-large",
        embedding_version="ollama-mxbai-embed-large-v1",
        dimension=dimension,
        provider=provider,
    )


def _chunk(content_hash: str, text: str = "some chunk text") -> SlideChunk:
    return SlideChunk(
        id=uuid.uuid4(),
        slide_page_id=uuid.uuid4(),
        lesson_id=uuid.uuid4(),
        chunk_text=text,
        content_hash=content_hash,
        embedding=[0.0] * 1536,  # pre-existing OpenAI embedding, untouched by this service
    )


def _mock_db(lookup_rows: list, returning_ids: list) -> MagicMock:
    db = MagicMock()
    lookup_result = MagicMock()
    lookup_result.all.return_value = lookup_rows
    insert_result = MagicMock()
    insert_result.scalars.return_value.all.return_value = returning_ids
    db.execute = AsyncMock(side_effect=[lookup_result, insert_result])
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    return db


def _lookup_row(content_hash: str, embedding: list[float]) -> MagicMock:
    row = MagicMock()
    row.content_hash = content_hash
    row.embedding = embedding
    return row


# --- 1. cache hit: no provider call, no insert attempt for that vector ----------


async def test_cache_hit_does_not_call_provider() -> None:
    identity = _identity()
    chunk = _chunk("hash-1")
    db = _mock_db(
        lookup_rows=[_lookup_row("hash-1", [0.5] * 1024)],
        returning_ids=[chunk.id],
    )

    result = await embed_and_store_chunk_embeddings(db, chunks=[chunk], identity=identity)

    identity.provider.embed_documents.assert_not_awaited()
    assert result.already_cached == 1
    assert result.inserted == 1


# --- 2. cache miss: insert correct chunk_id + full identity ---------------------


async def test_cache_miss_inserts_with_full_identity_fields() -> None:
    identity = _identity()
    chunk = _chunk("hash-2")
    fresh_vector = [0.1] * 1024
    identity.provider.embed_documents = AsyncMock(return_value=[fresh_vector])
    db = _mock_db(lookup_rows=[], returning_ids=[chunk.id])

    result = await embed_and_store_chunk_embeddings(db, chunks=[chunk], identity=identity)

    identity.provider.embed_documents.assert_awaited_once_with(["some chunk text"])
    insert_stmt = db.execute.call_args_list[1].args[0]
    compiled_values = insert_stmt.compile(compile_kwargs={"literal_binds": True})
    compiled_str = str(compiled_values)
    assert "chunk_embeddings" in compiled_str
    assert "ollama" in compiled_str
    assert "mxbai-embed-large" in compiled_str
    assert "ollama-mxbai-embed-large-v1" in compiled_str
    assert result.inserted == 1
    assert result.already_cached == 0


# --- 3. two different chunk_ids, same hash: one provider call, two rows --------


async def test_same_hash_different_chunk_ids_embeds_once_writes_two_rows() -> None:
    identity = _identity()
    chunk_a = _chunk("shared-hash", text="same text")
    chunk_b = _chunk("shared-hash", text="same text")
    assert chunk_a.id != chunk_b.id
    fresh_vector = [0.2] * 1024
    identity.provider.embed_documents = AsyncMock(return_value=[fresh_vector])
    db = _mock_db(lookup_rows=[], returning_ids=[chunk_a.id, chunk_b.id])

    result = await embed_and_store_chunk_embeddings(
        db, chunks=[chunk_a, chunk_b], identity=identity
    )

    identity.provider.embed_documents.assert_awaited_once_with(["same text"])
    insert_stmt = db.execute.call_args_list[1].args[0]
    compiled = str(insert_stmt.compile(compile_kwargs={"literal_binds": True}))
    assert str(chunk_a.id) in compiled
    assert str(chunk_b.id) in compiled
    assert result.inserted == 2


# --- 4. wrong-dimension vector: raise, nothing inserted -------------------------


async def test_wrong_dimension_vector_raises_and_does_not_insert() -> None:
    identity = _identity(dimension=1024)
    chunk = _chunk("hash-4")
    identity.provider.embed_documents = AsyncMock(return_value=[[0.1] * 768])
    db = _mock_db(lookup_rows=[], returning_ids=[])

    with pytest.raises(ChunkEmbeddingWriteError, match="768-dim"):
        await embed_and_store_chunk_embeddings(db, chunks=[chunk], identity=identity)

    # only the lookup SELECT should have run -- never the insert
    assert db.execute.await_count == 1


# --- 5. missing/extra vectors: raise --------------------------------------------


async def test_too_few_vectors_returned_raises() -> None:
    identity = _identity()
    chunks = [_chunk("hash-5a"), _chunk("hash-5b")]
    identity.provider.embed_documents = AsyncMock(return_value=[[0.1] * 1024])  # only 1 for 2 inputs
    db = _mock_db(lookup_rows=[], returning_ids=[])

    with pytest.raises(ChunkEmbeddingWriteError, match="1 vectors for 2"):
        await embed_and_store_chunk_embeddings(db, chunks=chunks, identity=identity)

    assert db.execute.await_count == 1


async def test_too_many_vectors_returned_raises() -> None:
    identity = _identity()
    chunk = _chunk("hash-5c")
    identity.provider.embed_documents = AsyncMock(
        return_value=[[0.1] * 1024, [0.2] * 1024]  # 2 for 1 input
    )
    db = _mock_db(lookup_rows=[], returning_ids=[])

    with pytest.raises(ChunkEmbeddingWriteError, match="2 vectors for 1"):
        await embed_and_store_chunk_embeddings(db, chunks=[chunk], identity=identity)


# --- 6. provider error propagates, no fallback ----------------------------------


async def test_provider_error_propagates_without_fallback() -> None:
    identity = _identity()
    chunk = _chunk("hash-6")
    identity.provider.embed_documents = AsyncMock(side_effect=RuntimeError("Ollama unreachable"))
    db = _mock_db(lookup_rows=[], returning_ids=[])

    with pytest.raises(RuntimeError, match="Ollama unreachable"):
        await embed_and_store_chunk_embeddings(db, chunks=[chunk], identity=identity)

    assert db.execute.await_count == 1  # only the lookup; insert never attempted


# --- 7. ON CONFLICT: empty RETURNING treated as no new insert ------------------


async def test_conflict_returns_empty_returning_counted_as_not_inserted() -> None:
    identity = _identity()
    chunk = _chunk("hash-7")
    db = _mock_db(
        lookup_rows=[_lookup_row("hash-7", [0.4] * 1024)],
        returning_ids=[],  # RETURNING empty -> conflicted, not inserted
    )

    result = await embed_and_store_chunk_embeddings(db, chunks=[chunk], identity=identity)

    assert result.inserted == 0
    assert result.conflicted == 1
    assert result.already_cached == 1


# --- 8. SQL insert targets the correct unique constraint ------------------------


async def test_insert_sql_targets_correct_unique_constraint() -> None:
    identity = _identity()
    chunk = _chunk("hash-8")
    identity.provider.embed_documents = AsyncMock(return_value=[[0.1] * 1024])
    db = _mock_db(lookup_rows=[], returning_ids=[chunk.id])

    await embed_and_store_chunk_embeddings(db, chunks=[chunk], identity=identity)

    insert_stmt = db.execute.call_args_list[1].args[0]
    compiled = str(insert_stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "ON CONFLICT" in compiled.upper()
    assert "uq_chunk_embeddings_chunk_provider_model_version" in compiled
    assert "DO NOTHING" in compiled.upper()


# --- 9. cache lookup query filters by provider/model/version -------------------


async def test_cache_lookup_sql_filters_by_provider_model_and_version() -> None:
    identity = _identity()
    chunk = _chunk("hash-9")
    identity.provider.embed_documents = AsyncMock(return_value=[[0.1] * 1024])
    db = _mock_db(lookup_rows=[], returning_ids=[chunk.id])

    await embed_and_store_chunk_embeddings(db, chunks=[chunk], identity=identity)

    lookup_stmt = db.execute.call_args_list[0].args[0]
    compiled = str(lookup_stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "ollama" in compiled
    assert "mxbai-embed-large" in compiled
    assert "ollama-mxbai-embed-large-v1" in compiled
    assert "chunk_embeddings" in compiled


# --- 10. never reads or writes SlideChunk.embedding -----------------------------


async def test_never_touches_slide_chunk_embedding_column() -> None:
    identity = _identity()
    chunk = _chunk("hash-10")
    identity.provider.embed_documents = AsyncMock(return_value=[[0.1] * 1024])
    db = _mock_db(lookup_rows=[], returning_ids=[chunk.id])

    await embed_and_store_chunk_embeddings(db, chunks=[chunk], identity=identity)

    for call in db.execute.call_args_list:
        compiled = str(call.args[0].compile(compile_kwargs={"literal_binds": True}))
        assert "slide_chunks.embedding" not in compiled
        assert "UPDATE slide_chunks" not in compiled.upper()
    # the ORM-level SlideChunk object's own embedding field was never reassigned
    assert chunk.embedding == [0.0] * 1536


# --- 11. service never commits or rolls back ------------------------------------


async def test_service_never_commits_or_rolls_back() -> None:
    identity = _identity()
    chunk = _chunk("hash-11")
    identity.provider.embed_documents = AsyncMock(return_value=[[0.1] * 1024])
    db = _mock_db(lookup_rows=[], returning_ids=[chunk.id])

    await embed_and_store_chunk_embeddings(db, chunks=[chunk], identity=identity)

    db.commit.assert_not_awaited()
    db.rollback.assert_not_awaited()


# --- misc: empty input short-circuits without touching db -----------------------


async def test_empty_chunks_list_short_circuits_without_db_call() -> None:
    identity = _identity()
    db = _mock_db(lookup_rows=[], returning_ids=[])

    result = await embed_and_store_chunk_embeddings(db, chunks=[], identity=identity)

    db.execute.assert_not_awaited()
    assert result.inserted == 0
    assert result.already_cached == 0
    assert result.conflicted == 0
