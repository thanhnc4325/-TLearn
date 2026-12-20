"""Unit tests for embedding_readiness.py (LOCAL-RAG-04C-2) — fully offline.
The AsyncSession is mocked; no real PostgreSQL, Ollama, or OpenAI call is
ever made, and no embedding/chat provider method is ever invoked."""

import uuid
from unittest.mock import AsyncMock, MagicMock

from app.services.ai.embedding_config import ActiveEmbeddingConfig
from app.services.ai.embedding_readiness import (
    LessonEmbeddingStatus,
    check_lesson_embedding_readiness,
)


def _identity(
    provider="ollama",
    model="mxbai-embed-large",
    version="ollama-mxbai-embed-large-v1",
    dimension=1024,
) -> ActiveEmbeddingConfig:
    provider_mock = MagicMock()
    provider_mock.embed_query = AsyncMock()
    provider_mock.embed_documents = AsyncMock()
    return ActiveEmbeddingConfig(
        provider_name=provider, model=model, embedding_version=version,
        dimension=dimension, provider=provider_mock,
    )


def _mock_db(*, chunk_id_rows: list, covered_id_rows: list | None = None) -> MagicMock:
    db = MagicMock()
    chunk_result = MagicMock()
    chunk_result.all.return_value = chunk_id_rows
    results = [chunk_result]
    if covered_id_rows is not None:
        covered_result = MagicMock()
        covered_result.all.return_value = covered_id_rows
        results.append(covered_result)
    db.execute = AsyncMock(side_effect=results)
    return db


def _compiled_sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


# --- 1. all chunks covered -> READY ----------------------------------------------


async def test_all_chunks_covered_is_ready() -> None:
    lesson_id = uuid.uuid4()
    c1, c2 = uuid.uuid4(), uuid.uuid4()
    db = _mock_db(chunk_id_rows=[(c1,), (c2,)], covered_id_rows=[(c1,), (c2,)])

    result = await check_lesson_embedding_readiness(db, lesson_id=lesson_id, identity=_identity())

    assert result.status == LessonEmbeddingStatus.READY
    assert result.total_chunks == 2
    assert result.ready_chunks == 2
    assert result.missing_chunk_ids == frozenset()


# --- 2. missing one embedding -> NOT_READY ---------------------------------------


async def test_missing_one_embedding_is_not_ready() -> None:
    c1, c2 = uuid.uuid4(), uuid.uuid4()
    db = _mock_db(chunk_id_rows=[(c1,), (c2,)], covered_id_rows=[(c1,)])

    result = await check_lesson_embedding_readiness(
        db, lesson_id=uuid.uuid4(), identity=_identity()
    )

    assert result.status == LessonEmbeddingStatus.NOT_READY
    assert result.missing_chunk_ids == frozenset({c2})
    assert result.ready_chunks == 1
    assert result.total_chunks == 2


# --- 3. no chunks -> NO_CHUNKS, never READY by default ---------------------------


async def test_no_chunks_is_not_ready_by_default() -> None:
    db = _mock_db(chunk_id_rows=[])

    result = await check_lesson_embedding_readiness(
        db, lesson_id=uuid.uuid4(), identity=_identity()
    )

    assert result.status == LessonEmbeddingStatus.NO_CHUNKS
    assert result.status != LessonEmbeddingStatus.READY
    assert result.total_chunks == 0
    # the coverage query must never run for a lesson with zero chunks
    db.execute.assert_awaited_once()


# --- 4 & 5. identity/dimension filter is applied in the real SQL ----------------


async def test_coverage_query_filters_by_full_identity_including_dimension() -> None:
    lesson_id = uuid.uuid4()
    c1 = uuid.uuid4()
    db = _mock_db(chunk_id_rows=[(c1,)], covered_id_rows=[])
    identity = _identity(
        provider="ollama", model="mxbai-embed-large", version="v1-2026", dimension=1024
    )

    await check_lesson_embedding_readiness(db, lesson_id=lesson_id, identity=identity)

    coverage_stmt = db.execute.call_args_list[1].args[0]
    compiled = _compiled_sql(coverage_stmt)
    assert "ollama" in compiled
    assert "mxbai-embed-large" in compiled
    assert "v1-2026" in compiled
    assert "1024" in compiled
    assert "chunk_embeddings" in compiled


async def test_identity_mismatch_yields_not_ready_not_an_exception() -> None:
    """Simulates: a ChunkEmbedding row exists for this chunk_id but under a
    DIFFERENT identity (or wrong dimension) — the real WHERE clause (proven
    above) would exclude it, so the DB returns no covering row for it."""
    c1 = uuid.uuid4()
    db = _mock_db(chunk_id_rows=[(c1,)], covered_id_rows=[])

    result = await check_lesson_embedding_readiness(
        db, lesson_id=uuid.uuid4(), identity=_identity()
    )

    assert result.status == LessonEmbeddingStatus.NOT_READY
    assert result.missing_chunk_ids == frozenset({c1})


# --- 6. unrelated/extra coverage rows never inflate the result -------------------


async def test_unrelated_chunk_id_in_coverage_result_does_not_inflate_count() -> None:
    """Defensive: even if the DB layer somehow returned a row for a
    chunk_id outside this lesson (should never happen given the real
    .in_() filter), the result must not be corrupted by it."""
    c1 = uuid.uuid4()
    other_lessons_chunk = uuid.uuid4()
    db = _mock_db(chunk_id_rows=[(c1,)], covered_id_rows=[(c1,), (other_lessons_chunk,)])

    result = await check_lesson_embedding_readiness(
        db, lesson_id=uuid.uuid4(), identity=_identity()
    )

    assert result.status == LessonEmbeddingStatus.READY
    assert result.ready_chunks == 1
    assert result.total_chunks == 1


# --- 7. never calls any embedding/chat provider ----------------------------------


async def test_never_calls_embedding_provider() -> None:
    identity = _identity()
    db = _mock_db(chunk_id_rows=[(uuid.uuid4(),)], covered_id_rows=[])

    await check_lesson_embedding_readiness(db, lesson_id=uuid.uuid4(), identity=identity)

    identity.provider.embed_query.assert_not_called()
    identity.provider.embed_documents.assert_not_called()


# --- misc: duplicate chunk_ids in the coverage result are deduped by set logic ---


async def test_duplicate_covered_rows_do_not_overcount() -> None:
    c1 = uuid.uuid4()
    db = _mock_db(chunk_id_rows=[(c1,)], covered_id_rows=[(c1,), (c1,)])

    result = await check_lesson_embedding_readiness(
        db, lesson_id=uuid.uuid4(), identity=_identity()
    )

    assert result.status == LessonEmbeddingStatus.READY
    assert result.ready_chunks == 1
