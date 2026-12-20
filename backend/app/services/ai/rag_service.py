import logging
import time
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.enums import SlideDeckStatus
from app.models.lesson import ChunkEmbedding, SlideChunk, SlideDeck, SlidePage
from app.services.ai.embedding_config import ActiveEmbeddingConfig
from app.services.ai.embedding_provider import EmbeddingProvider
from app.services.slide_processing import TextChunk, chunk_text

logger = logging.getLogger("tlearn.ai_usage")


async def _lookup_cached_embeddings_by_identity(
    db: AsyncSession,
    hashes: list[str],
    identity: ActiveEmbeddingConfig,
) -> dict[str, list[float]]:
    """EMBEDDING-18: cache lookup for a specific embedding identity
    (content_hash + provider + model + embedding_version), reading
    `ChunkEmbedding` — NEVER `SlideChunk.embedding` (that column holds
    OpenAI/Gemini 1536-dim vectors, an entirely different, incompatible
    embedding space from whatever `identity` describes). A vector is only
    ever reused if ALL FOUR fields match exactly; there is no fallback to
    a vector from a different provider/model/version, and nothing here
    writes to either table — a miss is simply an empty entry, left for
    the caller to handle exactly like any other cache miss."""
    if not hashes:
        return {}
    result = await db.execute(
        select(SlideChunk.content_hash, ChunkEmbedding.embedding)
        .join(ChunkEmbedding, ChunkEmbedding.chunk_id == SlideChunk.id)
        .where(
            SlideChunk.content_hash.in_(hashes),
            ChunkEmbedding.provider == identity.provider_name,
            ChunkEmbedding.model == identity.model,
            ChunkEmbedding.embedding_version == identity.embedding_version,
        )
    )
    return {row.content_hash: row.embedding for row in result.all()}


async def embed_and_store_page_chunks(
    db: AsyncSession,
    *,
    page: SlidePage,
    lesson_id: uuid.UUID,
    provider: EmbeddingProvider,
    expected_dimension: int | None = None,
    embedding_identity: ActiveEmbeddingConfig | None = None,
) -> None:
    """Chunks a page's extracted text, reuses cached embeddings by content
    hash (plan §9 caching), embeds the rest in one batch, and persists.

    `provider` is a REQUIRED, explicit argument — no default (local-AI
    provider hardening, 2026-10-28 acceptance-testing round). It used to
    default to the real OpenAI embedding provider (`get_embedding_provider()`)
    whenever a caller omitted it; nothing in production ever reached that
    default (ingestion migrated to `ChunkEmbedding`/`chunk_embedding_write_
    service.py` and never called this function at all), but a future caller
    that simply forgot to pass a provider would have silently incurred real
    OpenAI billing. Omitting `provider` now raises `TypeError` immediately —
    loud and unmistakable — instead of ever constructing a paid provider.

    Safety note (Phase 3.5): `SlideChunk` has no column recording which
    provider/model produced a given embedding — adding one is a schema
    change and out of scope here (see Phase 2's migration plan). Without
    that metadata, the only cache-safety check possible by source alone is
    dimension: when `expected_dimension` is given, any cached vector whose
    length doesn't match it is treated as a cache MISS and re-embedded with
    the current provider, instead of being reused blindly. This closes the
    cross-provider failure mode where a vector from a different-dimension
    provider (e.g. an old 1536-dim Gemini/OpenAI vector) gets silently
    reused for a different-dimension provider (e.g. a 1024-dim Ollama
    model). It does NOT prove semantic compatibility between two models
    that happen to share the same output dimension — that would still
    require persisting provider/model identity, which needs the schema
    change deferred above.

    Cache-identity note (EMBEDDING-18, Phase 2 — lookup only): passing
    `embedding_identity` switches the cache-lookup step (ONLY that step)
    to `_lookup_cached_embeddings_by_identity`, which reads `ChunkEmbedding`
    matched on the full (content_hash, provider, model, embedding_version)
    identity instead of `SlideChunk.embedding` — `expected_dimension` is
    ignored in that case (a full identity match is strictly more precise
    and sufficient on its own). Nothing writes to `ChunkEmbedding` in this
    function; a miss under `embedding_identity` still falls through to the
    same provider-call-and-insert-into-SlideChunk path below as any other
    miss — wiring an actual write path into `ChunkEmbedding` is a separate,
    not-yet-approved future phase. This function has no production call
    site at all today (`ingestion_service.py` uses `chunk_embedding_write_
    service.embed_and_store_chunk_embeddings` instead) — kept only for the
    explicit-provider test coverage below and as a documented, inert
    legacy path."""
    chunks = chunk_text(page.extracted_text)
    if not chunks:
        return

    hashes = [c.content_hash for c in chunks]
    if embedding_identity is not None:
        cached_by_hash = await _lookup_cached_embeddings_by_identity(db, hashes, embedding_identity)
    else:
        cached_result = await db.execute(
            select(SlideChunk.content_hash, SlideChunk.embedding).where(
                SlideChunk.content_hash.in_(hashes)
            )
        )
        cached_by_hash = {
            row.content_hash: row.embedding
            for row in cached_result.all()
            if expected_dimension is None or len(row.embedding) == expected_dimension
        }

    to_embed: list[TextChunk] = [c for c in chunks if c.content_hash not in cached_by_hash]
    if to_embed:
        vectors = await provider.embed_documents([c.text for c in to_embed])
        for chunk, vector in zip(to_embed, vectors, strict=True):
            cached_by_hash[chunk.content_hash] = vector

    for chunk in chunks:
        db.add(
            SlideChunk(
                slide_page_id=page.id,
                lesson_id=lesson_id,
                chunk_text=chunk.text,
                content_hash=chunk.content_hash,
                embedding=cached_by_hash[chunk.content_hash],
            )
        )


async def get_all_lesson_slide_pages(
    db: AsyncSession, *, lesson_id: uuid.UUID
) -> list[SlidePage]:
    """LOCAL-AI-12E: full-lesson-summary retrieval -- returns every
    `SlidePage` of the most recent READY `SlideDeck` for this lesson, in
    `page_number` order (via the `SlideDeck.pages` relationship's own
    `order_by="SlidePage.page_number"`, same ordering lesson_service.py
    already relies on). Mirrors `lesson_service._active_slide_deck`'s exact
    query rather than importing that private helper across modules.

    Deliberately NOT similarity-scored and does NOT touch
    `SlideChunk`/`ChunkEmbedding` at all -- full-lesson mode must cover
    every slide, not just the ones most similar to the user's prompt, and
    `SlidePage.extracted_text` (the source `SlideChunk` is itself chunked
    from) is available as soon as the deck is READY, independent of
    whether the separate chunk-embedding backfill for any particular
    identity has completed (see LOCAL-AI-12E Phase 2 report).

    Returns `[]` if the lesson has no READY deck -- never raises for that
    case; the caller decides how to surface "no slides available"."""
    deck = await db.scalar(
        select(SlideDeck)
        .where(SlideDeck.lesson_id == lesson_id, SlideDeck.status == SlideDeckStatus.READY)
        .options(selectinload(SlideDeck.pages))
        .order_by(SlideDeck.created_at.desc())
        .limit(1)
    )
    if deck is None:
        return []
    # Defensive re-sort (mirrors lesson_service.py's own `sorted(deck.pages,
    # key=lambda p: p.page_number)`), not relying solely on the
    # relationship's `order_by="SlidePage.page_number"` holding at the ORM
    # level for every caller/mock in every context.
    return sorted(deck.pages, key=lambda p: p.page_number)


async def retrieve_relevant_chunks(
    db: AsyncSession,
    *,
    lesson_id: uuid.UUID,
    query: str,
    current_slide_page: int | None = None,
    top_k: int = 5,
    provider: EmbeddingProvider,
) -> list[tuple[SlideChunk, SlidePage, float]]:
    """Embeds the query and does a cosine-distance ANN search scoped to this
    lesson (plan §3/§9/§10), lightly biasing toward the student's current page.

    `provider` is a REQUIRED, explicit argument — no default (local-AI
    provider hardening, 2026-10-28 acceptance-testing round). It used to
    default to the real OpenAI embedding provider (`get_embedding_provider()`)
    whenever a caller omitted it. The sole call site that could omit it,
    `chat_service.send_chat_message()`'s legacy branch (used only when its
    own `retrieval_identity` is omitted), never supplies this `provider`
    argument either — so omitting it now raises `TypeError` immediately at
    that call, instead of ever silently constructing a paid provider."""
    query_vector = await provider.embed_query(query)

    distance = SlideChunk.embedding.cosine_distance(query_vector)
    stmt = (
        select(SlideChunk, SlidePage, distance.label("distance"))
        .join(SlidePage, SlideChunk.slide_page_id == SlidePage.id)
        .where(
            SlideChunk.lesson_id == lesson_id,
            # LOCAL-RAG-08C-3: SlideChunk.embedding is now nullable (a chunk
            # may exist locally with no legacy vector yet) -- excluded here,
            # never passed to cosine_distance/float(), which would raise.
            SlideChunk.embedding.is_not(None),
        )
        .order_by(distance)
        .limit(top_k * 3 if current_slide_page else top_k)
    )
    result = await db.execute(stmt)
    rows = result.all()

    scored: list[tuple[SlideChunk, SlidePage, float]] = []
    for chunk, page, dist in rows:
        similarity = 1 - float(dist)
        if current_slide_page is not None and abs(page.page_number - current_slide_page) <= 1:
            similarity += 0.05  # small boost for chunks near the viewed slide
        scored.append((chunk, page, similarity))

    scored.sort(key=lambda r: r[2], reverse=True)
    return scored[:top_k]


async def retrieve_relevant_chunks_by_identity(
    db: AsyncSession,
    *,
    lesson_id: uuid.UUID,
    query: str,
    identity: ActiveEmbeddingConfig,
    current_slide_page: int | None = None,
    top_k: int = 5,
) -> list[tuple[SlideChunk, SlidePage, float]]:
    """Identity-aware counterpart to `retrieve_relevant_chunks` (LOCAL-RAG-01):
    embeds the query with `identity.provider` and does a cosine-distance ANN
    search against `ChunkEmbedding.embedding` — NEVER `SlideChunk.embedding`
    (an entirely different, incompatible embedding space) — filtered to rows
    matching `identity`'s provider/model/embedding_version AND this lesson.
    Returns the exact same shape as `retrieve_relevant_chunks`, so
    chat_service.py's existing `_build_context`/citation logic works
    unchanged on either result.

    Not called from any production call site in this phase —
    chat_service.py still calls the original `retrieve_relevant_chunks`
    exclusively. Wiring AI Tutor's query path over to this function is a
    separate, not-yet-approved cutover (same reasoning as
    embedding_config.py's own DEFAULT_PROVIDER_NAME note), and requires
    `ChunkEmbedding` rows to actually exist for the lesson being queried —
    which requires the `chunk_embeddings` migration to be applied and a
    re-embedding pass to have run, neither of which has happened yet."""
    query_vector = await identity.provider.embed_query(query)

    distance = ChunkEmbedding.embedding.cosine_distance(query_vector)
    stmt = (
        select(SlideChunk, SlidePage, distance.label("distance"))
        .join(ChunkEmbedding, ChunkEmbedding.chunk_id == SlideChunk.id)
        .join(SlidePage, SlideChunk.slide_page_id == SlidePage.id)
        .where(
            SlideChunk.lesson_id == lesson_id,
            ChunkEmbedding.provider == identity.provider_name,
            ChunkEmbedding.model == identity.model,
            ChunkEmbedding.embedding_version == identity.embedding_version,
        )
        .order_by(distance)
        .limit(top_k * 3 if current_slide_page else top_k)
    )
    # LOCAL-RAG-15C-9B: timing covers only this DB ANN query execution --
    # NOT `embed_query()` above (already timed separately by the embedding
    # provider) and NOT the scoring/sort below. Never logs the query vector,
    # SQL text, or retrieved chunk content.
    ann_query_start = time.monotonic()
    result = await db.execute(stmt)
    rows = result.all()
    ann_query_elapsed_seconds = time.monotonic() - ann_query_start
    logger.info(
        "ollama_retrieval_timing elapsed_seconds=%.3f provider=%s model=%s "
        "embedding_version=%s result_count=%s",
        ann_query_elapsed_seconds,
        identity.provider_name,
        identity.model,
        identity.embedding_version,
        len(rows),
    )

    scored: list[tuple[SlideChunk, SlidePage, float]] = []
    for chunk, page, dist in rows:
        similarity = 1 - float(dist)
        if current_slide_page is not None and abs(page.page_number - current_slide_page) <= 1:
            similarity += 0.05  # small boost for chunks near the viewed slide
        scored.append((chunk, page, similarity))

    scored.sort(key=lambda r: r[2], reverse=True)
    return scored[:top_k]
