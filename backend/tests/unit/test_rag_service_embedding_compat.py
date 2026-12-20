"""Verifies rag_service.py's chunking/caching/pgvector-query logic still
works unchanged after swapping the embedding provider from OpenAI to
Gemini — the AsyncSession and EmbeddingProvider are both mocked here, no
real DB or Gemini calls are made."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.lesson import SlideChunk, SlidePage
from app.services.ai.embedding_config import ActiveEmbeddingConfig
from app.services.ai.rag_service import (
    embed_and_store_page_chunks,
    retrieve_relevant_chunks,
    retrieve_relevant_chunks_by_identity,
)
from app.services.slide_processing import TextChunk


def _mock_db_returning(rows: list) -> MagicMock:
    db = MagicMock()
    execute_result = MagicMock()
    execute_result.all.return_value = rows
    db.execute = AsyncMock(return_value=execute_result)
    db.add = MagicMock()
    return db


class _FakeProvider:
    def __init__(self, documents_vectors=None, query_vector=None) -> None:
        self.embed_documents = AsyncMock(return_value=documents_vectors or [])
        self.embed_query = AsyncMock(return_value=query_vector or [0.1] * 1536)


async def test_embed_and_store_page_chunks_calls_embed_documents_for_uncached_chunks() -> None:
    db = _mock_db_returning(rows=[])  # no cached content hashes
    page = SlidePage(
        id=uuid.uuid4(),
        slide_deck_id=uuid.uuid4(),
        page_number=1,
        title="Slide 1",
        extracted_text="Blocker vs impediment: a blocker halts progress completely.",
    )
    fake_vector = [0.2] * 1536
    provider = _FakeProvider(documents_vectors=[fake_vector])
    lesson_id = uuid.uuid4()

    await embed_and_store_page_chunks(db, page=page, lesson_id=lesson_id, provider=provider)

    provider.embed_documents.assert_awaited_once()
    assert db.add.call_count == 1
    stored_chunk = db.add.call_args.args[0]
    assert isinstance(stored_chunk, SlideChunk)
    assert stored_chunk.embedding == fake_vector
    assert stored_chunk.lesson_id == lesson_id
    assert stored_chunk.slide_page_id == page.id


async def test_embed_and_store_page_chunks_skips_embedding_call_when_fully_cached() -> None:
    cached_hash_row = MagicMock(content_hash="anything", embedding=[0.5] * 1536)
    db = _mock_db_returning(rows=[cached_hash_row])
    page = SlidePage(
        id=uuid.uuid4(),
        slide_deck_id=uuid.uuid4(),
        page_number=1,
        title="Slide 1",
        extracted_text="short text",
    )
    provider = _FakeProvider()

    # Force the single chunk's hash to match the cached row so no API call is needed.
    from app.services import slide_processing

    real_chunks = slide_processing.chunk_text(page.extracted_text)
    cached_hash_row.content_hash = real_chunks[0].content_hash

    await embed_and_store_page_chunks(db, page=page, lesson_id=uuid.uuid4(), provider=provider)

    provider.embed_documents.assert_not_awaited()
    assert db.add.call_count == 1


async def test_embed_and_store_page_chunks_noop_on_empty_text() -> None:
    db = _mock_db_returning(rows=[])
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Empty", extracted_text=""
    )
    provider = _FakeProvider()

    await embed_and_store_page_chunks(db, page=page, lesson_id=uuid.uuid4(), provider=provider)

    db.execute.assert_not_called()
    provider.embed_documents.assert_not_awaited()
    db.add.assert_not_called()


async def test_retrieve_relevant_chunks_uses_embed_query_and_cosine_distance_ordering() -> None:
    lesson_id = uuid.uuid4()
    page_a = SlidePage(id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=3, title="Page A")
    page_b = SlidePage(id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=7, title="Page B")
    chunk_a = SlideChunk(
        id=uuid.uuid4(),
        slide_page_id=page_a.id,
        lesson_id=lesson_id,
        chunk_text="about page A",
        content_hash="hash-a",
        embedding=[0.1] * 1536,
    )
    chunk_b = SlideChunk(
        id=uuid.uuid4(),
        slide_page_id=page_b.id,
        lesson_id=lesson_id,
        chunk_text="about page B",
        content_hash="hash-b",
        embedding=[0.2] * 1536,
    )
    # chunk_b is a closer match (smaller cosine distance) than chunk_a.
    db = _mock_db_returning(rows=[(chunk_a, page_a, 0.4), (chunk_b, page_b, 0.1)])
    provider = _FakeProvider(query_vector=[0.9] * 1536)

    results = await retrieve_relevant_chunks(
        db, lesson_id=lesson_id, query="what is on page B?", provider=provider
    )

    provider.embed_query.assert_awaited_once_with("what is on page B?")
    db.execute.assert_called_once()
    assert results[0][0] is chunk_b  # ranked first: higher similarity (1 - 0.1)
    assert results[1][0] is chunk_a


# --- Phase 3.5: dimension-aware cache safety -----------------------------------
#
# SlideChunk has no column recording which provider/model produced a given
# embedding (confirmed from app/models/lesson.py — adding one is a schema
# change, out of scope here; see Phase 2's migration plan for the proposed
# `chunk_embeddings` table). Without that metadata, `expected_dimension` is
# the only safety check source code alone can add: it rejects (treats as a
# cache MISS) any cached vector whose length doesn't match, instead of
# reusing it blindly. It does NOT prove semantic compatibility between two
# models that happen to share the same output dimension — see the final
# test in this section, which documents that remaining, unresolved gap.


async def test_embed_and_store_page_chunks_rejects_wrong_dimension_cache_hit_and_reembeds() -> None:
    """Was Phase 3's xfail test. Now that embed_and_store_page_chunks accepts
    expected_dimension, this is a real (non-xfail) PASS: the stale 1536-dim
    cached vector is rejected and the (now 1024-dim) provider is actually
    called instead of being silently skipped."""
    stale_gemini_vector = [0.5] * 1536  # simulates a vector already in the DB from a prior provider
    cached_hash_row = MagicMock(content_hash="anything", embedding=stale_gemini_vector)
    db = _mock_db_returning(rows=[cached_hash_row])
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Slide 1",
        extracted_text="short text",
    )
    fresh_ollama_vector = [0.9] * 1024
    provider = _FakeProvider(documents_vectors=[fresh_ollama_vector])

    from app.services import slide_processing

    real_chunks = slide_processing.chunk_text(page.extracted_text)
    cached_hash_row.content_hash = real_chunks[0].content_hash  # would-be cache hit by hash alone

    await embed_and_store_page_chunks(
        db, page=page, lesson_id=uuid.uuid4(), provider=provider, expected_dimension=1024
    )

    provider.embed_documents.assert_awaited_once()  # dimension mismatch -> treated as a miss
    stored_chunk = db.add.call_args.args[0]
    assert stored_chunk.embedding == fresh_ollama_vector
    assert len(stored_chunk.embedding) == 1024


async def test_embed_and_store_page_chunks_accepts_cache_hit_with_matching_dimension() -> None:
    """A cache hit whose vector length matches expected_dimension is still
    reused — expected_dimension narrows the cache, it doesn't disable it."""
    cached_hash_row = MagicMock(content_hash="anything", embedding=[0.5] * 1024)
    db = _mock_db_returning(rows=[cached_hash_row])
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Slide 1",
        extracted_text="short text",
    )
    provider = _FakeProvider()

    from app.services import slide_processing

    real_chunks = slide_processing.chunk_text(page.extracted_text)
    cached_hash_row.content_hash = real_chunks[0].content_hash

    await embed_and_store_page_chunks(
        db, page=page, lesson_id=uuid.uuid4(), provider=provider, expected_dimension=1024
    )

    provider.embed_documents.assert_not_awaited()
    stored_chunk = db.add.call_args.args[0]
    assert stored_chunk.embedding == [0.5] * 1024


async def test_embed_and_store_page_chunks_mixed_cache_validates_dimension_per_chunk() -> None:
    """Two chunks on the same page: one has a dimension-compatible cache
    hit (reused), the other has a dimension-mismatched cache hit (rejected,
    re-embedded). Proves the dimension check is applied per-chunk, not
    all-or-nothing for the whole page."""
    good_chunk = TextChunk(text="good chunk text", content_hash="hash-good")
    bad_chunk = TextChunk(text="bad chunk text", content_hash="hash-bad")
    cached_rows = [
        MagicMock(content_hash="hash-good", embedding=[0.1] * 1024),  # compatible
        MagicMock(content_hash="hash-bad", embedding=[0.2] * 1536),  # stale, wrong dim
    ]
    db = _mock_db_returning(rows=cached_rows)
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Mixed",
        extracted_text="irrelevant — chunk_text is patched below",
    )
    fresh_vector_for_bad_chunk = [0.3] * 1024
    provider = _FakeProvider(documents_vectors=[fresh_vector_for_bad_chunk])

    with patch(
        "app.services.ai.rag_service.chunk_text", return_value=[good_chunk, bad_chunk]
    ):
        await embed_and_store_page_chunks(
            db, page=page, lesson_id=uuid.uuid4(), provider=provider, expected_dimension=1024
        )

    # only the mismatched chunk should have gone to the provider
    provider.embed_documents.assert_awaited_once_with(["bad chunk text"])
    assert db.add.call_count == 2
    stored_by_hash = {c.args[0].content_hash: c.args[0] for c in db.add.call_args_list}
    assert stored_by_hash["hash-good"].embedding == [0.1] * 1024  # reused from cache
    assert stored_by_hash["hash-bad"].embedding == fresh_vector_for_bad_chunk  # re-embedded


async def test_embed_and_store_page_chunks_preserves_lesson_and_page_association_on_cache_hit() -> None:
    """Same content_hash reused across two different lessons/pages must
    still produce chunks correctly associated with THEIR OWN lesson/page —
    sharing a cached vector must never leak lesson/page identity."""
    shared_vector = [0.4] * 1024
    cached_hash_row = MagicMock(content_hash="anything", embedding=shared_vector)
    db = _mock_db_returning(rows=[cached_hash_row])
    provider = _FakeProvider()

    from app.services import slide_processing

    page_1 = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Lesson A page",
        extracted_text="shared boilerplate text",
    )
    real_chunks = slide_processing.chunk_text(page_1.extracted_text)
    cached_hash_row.content_hash = real_chunks[0].content_hash
    lesson_a = uuid.uuid4()

    await embed_and_store_page_chunks(
        db, page=page_1, lesson_id=lesson_a, provider=provider, expected_dimension=1024
    )

    stored_chunk = db.add.call_args.args[0]
    assert stored_chunk.lesson_id == lesson_a
    assert stored_chunk.slide_page_id == page_1.id
    assert stored_chunk.embedding == shared_vector
    provider.embed_documents.assert_not_awaited()


async def test_embed_and_store_page_chunks_provider_error_propagates_without_fallback() -> None:
    """A provider failure on cache miss must propagate — never caught to
    fabricate a vector or silently fall back to a different provider."""
    db = _mock_db_returning(rows=[])
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Slide 1",
        extracted_text="some real text to embed",
    )
    provider = _FakeProvider()
    provider.embed_documents = AsyncMock(side_effect=RuntimeError("Ollama unreachable"))

    try:
        await embed_and_store_page_chunks(
            db, page=page, lesson_id=uuid.uuid4(), provider=provider, expected_dimension=1024
        )
        raised = False
    except RuntimeError as exc:
        raised = True
        assert "Ollama unreachable" in str(exc)

    assert raised, "provider error must propagate, not be swallowed"
    db.add.assert_not_called()


async def test_embed_and_store_page_chunks_same_dimension_different_model_is_not_detected() -> None:
    """Documents the REMAINING, UNRESOLVED gap: expected_dimension only
    catches a DIFFERENT dimension. Two different models that happen to
    share the same output dimension are indistinguishable by this check —
    a stale vector from model X (1024-dim) would be silently accepted as
    compatible with model Y (also 1024-dim), even though their embedding
    spaces are not guaranteed to be comparable. This is intentionally left
    unresolved in Phase 3.5: closing it requires persisting provider/model
    identity per embedding (a schema change), which is out of scope here
    and must be approved separately (see Phase 2's `chunk_embeddings`
    proposal)."""
    stale_vector_from_a_different_1024_dim_model = [0.5] * 1024
    cached_hash_row = MagicMock(
        content_hash="anything", embedding=stale_vector_from_a_different_1024_dim_model
    )
    db = _mock_db_returning(rows=[cached_hash_row])
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Slide 1",
        extracted_text="short text",
    )
    provider = _FakeProvider()  # a DIFFERENT 1024-dim model; never actually called below

    from app.services import slide_processing

    real_chunks = slide_processing.chunk_text(page.extracted_text)
    cached_hash_row.content_hash = real_chunks[0].content_hash

    await embed_and_store_page_chunks(
        db, page=page, lesson_id=uuid.uuid4(), provider=provider, expected_dimension=1024
    )

    # Demonstrates the gap: the mismatched-MODEL (but same-dimension) stale
    # vector is accepted as a cache hit, unchanged, because dimension alone
    # cannot distinguish it. This is the documented, approved-to-remain risk.
    provider.embed_documents.assert_not_awaited()
    stored_chunk = db.add.call_args.args[0]
    assert stored_chunk.embedding == stale_vector_from_a_different_1024_dim_model


# --- EMBEDDING-18 (Phase 2): embedding_identity cache lookup --------------------
#
# SQL-level filtering (provider/model/embedding_version) happens in Postgres,
# not Python, so a mocked db.execute can't simulate real WHERE-clause
# filtering by itself. These tests therefore combine two kinds of checks:
# (a) inspecting the constructed SELECT statement's compiled SQL to confirm
# it is scoped to all three identity fields and joins chunk_embeddings
# (never reading SlideChunk.embedding), and (b) exercising the function's
# own hit/miss handling given canned mock rows that stand in for "the DB
# already applied that filter and returned this."


def _identity(provider="ollama", model="mxbai-embed-large", version="v1") -> ActiveEmbeddingConfig:
    return ActiveEmbeddingConfig(
        provider_name=provider, model=model, embedding_version=version,
        dimension=1024, provider=MagicMock(),
    )


def _compiled_sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


async def test_identity_lookup_sql_joins_chunk_embeddings_and_filters_all_three_fields() -> None:
    db = _mock_db_returning(rows=[])
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Slide 1",
        extracted_text="short text",
    )
    identity = _identity(provider="ollama", model="mxbai-embed-large", version="v1-2026")
    provider = _FakeProvider(documents_vectors=[[0.1] * 1024])

    await embed_and_store_page_chunks(
        db, page=page, lesson_id=uuid.uuid4(), provider=provider, embedding_identity=identity
    )

    db.execute.assert_awaited_once()
    compiled = _compiled_sql(db.execute.call_args.args[0])
    assert "chunk_embeddings" in compiled
    assert "ollama" in compiled
    assert "mxbai-embed-large" in compiled
    assert "v1-2026" in compiled
    # must NOT be reading SlideChunk's own 1536-dim embedding column for this path
    assert "slide_chunks.embedding" not in compiled


async def test_identity_lookup_sql_changes_when_model_or_version_differs() -> None:
    db = _mock_db_returning(rows=[])
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Slide 1",
        extracted_text="short text",
    )
    provider = _FakeProvider(documents_vectors=[[0.1] * 1024])

    await embed_and_store_page_chunks(
        db, page=page, lesson_id=uuid.uuid4(), provider=provider,
        embedding_identity=_identity(model="model-a", version="v1"),
    )
    sql_a = _compiled_sql(db.execute.call_args.args[0])

    db2 = _mock_db_returning(rows=[])
    await embed_and_store_page_chunks(
        db2, page=page, lesson_id=uuid.uuid4(), provider=_FakeProvider(documents_vectors=[[0.1] * 1024]),
        embedding_identity=_identity(model="model-b", version="v2"),
    )
    sql_b = _compiled_sql(db2.execute.call_args.args[0])

    assert "model-a" in sql_a and "model-a" not in sql_b
    assert "model-b" in sql_b and "model-b" not in sql_a
    assert "v1" in sql_a and "v2" in sql_b


async def test_identity_cache_hit_reuses_vector_without_calling_provider() -> None:
    cached_row = MagicMock(content_hash="anything", embedding=[0.7] * 1024)
    db = _mock_db_returning(rows=[cached_row])
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Slide 1",
        extracted_text="short text",
    )
    provider = _FakeProvider()

    from app.services import slide_processing

    real_chunks = slide_processing.chunk_text(page.extracted_text)
    cached_row.content_hash = real_chunks[0].content_hash

    await embed_and_store_page_chunks(
        db, page=page, lesson_id=uuid.uuid4(), provider=provider, embedding_identity=_identity()
    )

    provider.embed_documents.assert_not_awaited()
    stored_chunk = db.add.call_args.args[0]
    assert stored_chunk.embedding == [0.7] * 1024


async def test_identity_cache_miss_calls_provider_and_writes_nothing_to_chunk_embeddings() -> None:
    db = _mock_db_returning(rows=[])  # no matching ChunkEmbedding row for this identity
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Slide 1",
        extracted_text="short text",
    )
    fresh_vector = [0.3] * 1024
    provider = _FakeProvider(documents_vectors=[fresh_vector])

    await embed_and_store_page_chunks(
        db, page=page, lesson_id=uuid.uuid4(), provider=provider, embedding_identity=_identity()
    )

    provider.embed_documents.assert_awaited_once()
    # exactly one db.execute call (the SELECT lookup) -- nothing else was
    # issued through db.execute, and the only db.add() is the SlideChunk
    # insert below -- no ChunkEmbedding row is ever constructed or added.
    db.execute.assert_awaited_once()
    assert db.add.call_count == 1
    stored_chunk = db.add.call_args.args[0]
    assert isinstance(stored_chunk, SlideChunk)
    assert stored_chunk.embedding == fresh_vector


async def test_identity_mode_never_falls_back_to_a_different_identity_match() -> None:
    """No OR/lenient matching: the WHERE clause must be a strict AND across
    all three identity fields, never a fallback that would accept a
    partial match."""
    db = _mock_db_returning(rows=[])
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Slide 1",
        extracted_text="short text",
    )
    provider = _FakeProvider(documents_vectors=[[0.1] * 1024])

    await embed_and_store_page_chunks(
        db, page=page, lesson_id=uuid.uuid4(), provider=provider, embedding_identity=_identity()
    )

    compiled = _compiled_sql(db.execute.call_args.args[0]).upper()
    assert " OR " not in compiled


async def test_omitting_embedding_identity_still_queries_slide_chunks_embedding_column() -> None:
    """Regression guard for the OpenAI path: with no embedding_identity,
    the lookup must still be the ORIGINAL SlideChunk.embedding query, not
    the new chunk_embeddings JOIN."""
    db = _mock_db_returning(rows=[])
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Slide 1",
        extracted_text="short text",
    )
    provider = _FakeProvider(documents_vectors=[[0.2] * 1536])

    await embed_and_store_page_chunks(db, page=page, lesson_id=uuid.uuid4(), provider=provider)

    compiled = _compiled_sql(db.execute.call_args.args[0])
    assert "slide_chunks.embedding" in compiled
    assert "chunk_embeddings" not in compiled


# --- LOCAL-RAG-08C-3: SlideChunk.embedding is now nullable --------------------


async def test_retrieve_relevant_chunks_sql_excludes_null_embedding_rows() -> None:
    db = _mock_db_returning(rows=[])
    provider = _FakeProvider(query_vector=[0.1] * 1536)

    await retrieve_relevant_chunks(db, lesson_id=uuid.uuid4(), query="anything", provider=provider)

    db.execute.assert_called_once()
    compiled = str(
        db.execute.call_args.args[0].compile(compile_kwargs={"literal_binds": True})
    )
    assert "IS NOT NULL" in compiled.upper()


async def test_retrieve_relevant_chunks_still_returns_1536_dim_rows_unaffected() -> None:
    """Regression guard: excluding NULL rows must not change ranking/output
    for the normal case where every row already has a real vector."""
    lesson_id = uuid.uuid4()
    page = SlidePage(id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="P")
    chunk = SlideChunk(
        id=uuid.uuid4(), slide_page_id=page.id, lesson_id=lesson_id,
        chunk_text="text", content_hash="hash-a", embedding=[0.1] * 1536,
    )
    db = _mock_db_returning(rows=[(chunk, page, 0.2)])
    provider = _FakeProvider(query_vector=[0.9] * 1536)

    results = await retrieve_relevant_chunks(db, lesson_id=lesson_id, query="q", provider=provider)

    assert results == [(chunk, page, 1 - 0.2)]


async def test_identity_retrieval_distance_uses_chunk_embeddings_not_legacy_column() -> None:
    """Pin: the identity-aware path's cosine-distance expression operates on
    ChunkEmbedding.embedding, never on the (now-nullable) legacy
    SlideChunk.embedding column -- this phase's edit to the legacy function
    must not change that. (The SELECT clause still includes
    slide_chunks.embedding as plain row data, since the ORM selects the
    whole SlideChunk entity -- that alone is harmless and expected; what
    matters is which column feeds the <=> distance operator.)"""
    db = _mock_db_returning(rows=[])
    identity = _identity()
    identity.provider.embed_query = AsyncMock(return_value=[0.1] * 1024)

    await retrieve_relevant_chunks_by_identity(
        db, lesson_id=uuid.uuid4(), query="anything", identity=identity
    )

    compiled = _compiled_sql(db.execute.call_args.args[0])
    assert "slide_chunks.embedding <=>" not in compiled
    assert "chunk_embeddings.embedding <=>" in compiled


async def test_retrieve_relevant_chunks_boosts_current_page_proximity() -> None:
    lesson_id = uuid.uuid4()
    page_near = SlidePage(id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=7, title="Near")
    page_far = SlidePage(id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Far")
    chunk_near = SlideChunk(
        id=uuid.uuid4(),
        slide_page_id=page_near.id,
        lesson_id=lesson_id,
        chunk_text="near current slide",
        content_hash="hash-near",
        embedding=[0.1] * 1536,
    )
    chunk_far = SlideChunk(
        id=uuid.uuid4(),
        slide_page_id=page_far.id,
        lesson_id=lesson_id,
        chunk_text="far from current slide",
        content_hash="hash-far",
        embedding=[0.2] * 1536,
    )
    # Equal distance -> without the boost these would tie; the page-7 chunk
    # should win once the +0.05 proximity boost (unchanged logic) applies.
    db = _mock_db_returning(rows=[(chunk_far, page_far, 0.3), (chunk_near, page_near, 0.3)])
    provider = _FakeProvider()

    results = await retrieve_relevant_chunks(
        db, lesson_id=lesson_id, query="anything", current_slide_page=7, provider=provider
    )

    assert results[0][0] is chunk_near


# --- LOCAL-RAG-15C-9B: ANN query timing instrumentation -------------------------------
# `time.monotonic` is patched at rag_service's own module reference only --
# chat_service.py and the Ollama provider modules each hold their own
# separate `time.monotonic` reference, untouched by this patch.


async def test_identity_retrieval_ann_timing_logged_on_success(caplog) -> None:
    identity = _identity()
    identity.provider.embed_query = AsyncMock(return_value=[0.1] * 1024)
    chunk = SlideChunk(
        id=uuid.uuid4(),
        slide_page_id=uuid.uuid4(),
        lesson_id=uuid.uuid4(),
        chunk_text="irrelevant",
        content_hash="hash-a",
        embedding=None,
    )
    page = SlidePage(id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=4, title="P")
    db = _mock_db_returning(rows=[(chunk, page, 0.2)])

    fake_times = iter([50.0, 52.5])
    with patch(
        "app.services.ai.rag_service.time.monotonic", side_effect=lambda: next(fake_times)
    ), caplog.at_level("INFO", logger="tlearn.ai_usage"):
        results = await retrieve_relevant_chunks_by_identity(
            db, lesson_id=uuid.uuid4(), query="anything", identity=identity
        )

    timing_records = [
        r for r in caplog.records if r.getMessage().startswith("ollama_retrieval_timing")
    ]
    assert len(timing_records) == 1
    elapsed, provider_name, model, version, count = timing_records[0].args
    assert elapsed == pytest.approx(2.5)
    assert provider_name == identity.provider_name
    assert model == identity.model
    assert version == identity.embedding_version
    assert count == 1
    # instrumentation must not alter the function's actual return value
    assert results == [(chunk, page, 1 - 0.2)]


async def test_identity_retrieval_ann_timing_measured_independently_of_embed_query() -> None:
    """The timer must bracket only the DB execute()/all() call -- NOT
    `identity.provider.embed_query()`, which already has its own, separate
    timing (ollama_embedding_provider.py). Proven here via call ordering:
    embed_query must complete before the first `time.monotonic()` call."""
    call_order: list[str] = []
    identity = _identity()

    async def _embed_query(_query: str) -> list[float]:
        call_order.append("embed_query")
        return [0.1] * 1024

    identity.provider.embed_query = _embed_query
    db = _mock_db_returning(rows=[])

    fake_times = iter([10.0, 10.1])

    def _fake_monotonic() -> float:
        call_order.append("monotonic")
        return next(fake_times)

    with patch("app.services.ai.rag_service.time.monotonic", side_effect=_fake_monotonic):
        await retrieve_relevant_chunks_by_identity(
            db, lesson_id=uuid.uuid4(), query="anything", identity=identity
        )

    assert call_order == ["embed_query", "monotonic", "monotonic"]


async def test_identity_retrieval_ann_timing_log_never_contains_query_text(caplog) -> None:
    identity = _identity()
    identity.provider.embed_query = AsyncMock(return_value=[0.1] * 1024)
    db = _mock_db_returning(rows=[])
    secret_query = "UNIQUE_QUERY_TEXT_SHOULD_NEVER_APPEAR_IN_RETRIEVAL_TIMING_LOG"

    with caplog.at_level("INFO", logger="tlearn.ai_usage"):
        await retrieve_relevant_chunks_by_identity(
            db, lesson_id=uuid.uuid4(), query=secret_query, identity=identity
        )

    timing_records = [
        r for r in caplog.records if r.getMessage().startswith("ollama_retrieval_timing")
    ]
    assert len(timing_records) == 1
    assert secret_query not in caplog.text


# --- 2026-10-28 provider hardening: no silent OpenAI default --------------------
# `embed_and_store_page_chunks()`/`retrieve_relevant_chunks()` used to
# default to the real OpenAI embedding provider (`get_embedding_provider()`)
# whenever a caller omitted `provider` -- nothing in production ever
# reached that default (ingestion moved to `chunk_embedding_write_service`
# before this round; AI Tutor retrieval always supplies `retrieval_identity`
# so chat_service.py never reaches the `provider`-less branch either), but
# a future caller that simply forgot to pass a provider would have silently
# incurred real OpenAI billing. `provider` is now a required argument with
# no default at all, and the OpenAI factory import was removed from this
# module entirely -- it is structurally impossible for rag_service.py to
# construct a paid provider, not just unlikely to.


def test_rag_service_module_has_no_reference_to_openai_factory_at_all() -> None:
    """Strongest possible guard against a reintroduced silent default:
    the OpenAI embedding factory isn't just unused, it isn't imported."""
    import app.services.ai.rag_service as rag_service_module

    assert not hasattr(rag_service_module, "get_embedding_provider")


async def test_embed_and_store_page_chunks_requires_explicit_provider_no_default() -> None:
    db = _mock_db_returning(rows=[])
    page = SlidePage(
        id=uuid.uuid4(), slide_deck_id=uuid.uuid4(), page_number=1, title="Slide 1",
        extracted_text="some real text to embed",
    )

    with pytest.raises(TypeError, match="provider"):
        await embed_and_store_page_chunks(db, page=page, lesson_id=uuid.uuid4())


async def test_retrieve_relevant_chunks_requires_explicit_provider_no_default() -> None:
    db = _mock_db_returning(rows=[])

    with pytest.raises(TypeError, match="provider"):
        await retrieve_relevant_chunks(db, lesson_id=uuid.uuid4(), query="anything")
