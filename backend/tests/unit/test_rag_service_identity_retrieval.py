"""Unit tests for `rag_service.retrieve_relevant_chunks_by_identity`
(LOCAL-RAG-01) — the identity-aware retrieval path that queries
`ChunkEmbedding` instead of `SlideChunk.embedding`. The AsyncSession and
EmbeddingProvider are both mocked; no real DB, Ollama, or OpenAI call is
ever made here."""

import uuid
from unittest.mock import AsyncMock, MagicMock

from app.models.lesson import SlideChunk, SlidePage
from app.services.ai.embedding_config import ActiveEmbeddingConfig
from app.services.ai.rag_service import retrieve_relevant_chunks_by_identity


def _mock_db_returning(rows: list) -> MagicMock:
    db = MagicMock()
    execute_result = MagicMock()
    execute_result.all.return_value = rows
    db.execute = AsyncMock(return_value=execute_result)
    return db


def _identity(provider_name="ollama", model="mxbai-embed-large", version="v1", query_vector=None) -> ActiveEmbeddingConfig:
    provider = MagicMock()
    provider.embed_query = AsyncMock(return_value=query_vector or [0.1] * 1024)
    return ActiveEmbeddingConfig(
        provider_name=provider_name, model=model, embedding_version=version,
        dimension=1024, provider=provider,
    )


def _compiled_sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


async def test_query_joins_chunk_embeddings_and_filters_all_identity_fields_and_lesson() -> None:
    lesson_id = uuid.uuid4()
    db = _mock_db_returning(rows=[])
    identity = _identity(provider_name="ollama", model="mxbai-embed-large", version="v1-2026")

    await retrieve_relevant_chunks_by_identity(db, lesson_id=lesson_id, query="what is a blocker?", identity=identity)

    db.execute.assert_awaited_once()
    compiled = _compiled_sql(db.execute.call_args.args[0])
    assert "chunk_embeddings" in compiled
    assert "ollama" in compiled
    assert "mxbai-embed-large" in compiled
    assert "v1-2026" in compiled
    assert lesson_id.hex in compiled.replace("-", "")


def _col_name_used_for_distance(compiled: str) -> bool:
    return "chunk_embeddings.embedding" in compiled


async def test_cosine_distance_is_computed_on_chunk_embeddings_column_not_slide_chunks() -> None:
    db = _mock_db_returning(rows=[])
    identity = _identity()

    await retrieve_relevant_chunks_by_identity(
        db, lesson_id=uuid.uuid4(), query="anything", identity=identity
    )

    compiled = _compiled_sql(db.execute.call_args.args[0])
    assert _col_name_used_for_distance(compiled)


async def test_embeds_query_via_identity_provider_not_openai() -> None:
    db = _mock_db_returning(rows=[])
    identity = _identity(query_vector=[0.42] * 1024)

    await retrieve_relevant_chunks_by_identity(
        db, lesson_id=uuid.uuid4(), query="what is a blocker?", identity=identity
    )

    identity.provider.embed_query.assert_awaited_once_with("what is a blocker?")


async def test_propagates_provider_error_without_falling_back() -> None:
    db = _mock_db_returning(rows=[])
    identity = _identity()
    identity.provider.embed_query = AsyncMock(side_effect=RuntimeError("Could not connect to Ollama"))

    raised = False
    try:
        await retrieve_relevant_chunks_by_identity(db, lesson_id=uuid.uuid4(), query="x", identity=identity)
    except RuntimeError as exc:
        raised = True
        assert "Could not connect to Ollama" in str(exc)

    assert raised
    db.execute.assert_not_called()  # never reaches the DB query on an embedding failure


async def test_orders_results_by_cosine_similarity_descending() -> None:
    lesson_id = uuid.uuid4()
    page_a = SlidePage(id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=3, title="Page A")
    page_b = SlidePage(id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=7, title="Page B")
    chunk_a = SlideChunk(
        id=uuid.uuid4(), slide_page_id=page_a.id, lesson_id=lesson_id,
        chunk_text="about page A", content_hash="hash-a", embedding=[0.1] * 1536,
    )
    chunk_b = SlideChunk(
        id=uuid.uuid4(), slide_page_id=page_b.id, lesson_id=lesson_id,
        chunk_text="about page B", content_hash="hash-b", embedding=[0.2] * 1536,
    )
    db = _mock_db_returning(rows=[(chunk_a, page_a, 0.4), (chunk_b, page_b, 0.1)])
    identity = _identity()

    results = await retrieve_relevant_chunks_by_identity(
        db, lesson_id=lesson_id, query="about page B", identity=identity
    )

    assert results[0][0] is chunk_b  # smaller distance -> higher similarity -> ranked first
    assert results[1][0] is chunk_a


async def test_boosts_current_page_proximity() -> None:
    lesson_id = uuid.uuid4()
    page_near = SlidePage(id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=7, title="Near")
    page_far = SlidePage(id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Far")
    chunk_near = SlideChunk(
        id=uuid.uuid4(), slide_page_id=page_near.id, lesson_id=lesson_id,
        chunk_text="near current slide", content_hash="hash-near", embedding=[0.1] * 1536,
    )
    chunk_far = SlideChunk(
        id=uuid.uuid4(), slide_page_id=page_far.id, lesson_id=lesson_id,
        chunk_text="far from current slide", content_hash="hash-far", embedding=[0.2] * 1536,
    )
    db = _mock_db_returning(rows=[(chunk_far, page_far, 0.3), (chunk_near, page_near, 0.3)])
    identity = _identity()

    results = await retrieve_relevant_chunks_by_identity(
        db, lesson_id=lesson_id, query="anything", identity=identity, current_slide_page=7
    )

    assert results[0][0] is chunk_near


async def test_no_identity_match_returns_empty_list_not_a_fallback_match() -> None:
    db = _mock_db_returning(rows=[])  # simulates: no ChunkEmbedding rows match this identity
    identity = _identity()

    results = await retrieve_relevant_chunks_by_identity(
        db, lesson_id=uuid.uuid4(), query="anything", identity=identity
    )

    assert results == []
