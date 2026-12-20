"""EMBEDDING-21 (Phase 3A) — standalone write service: creates and stores
`ChunkEmbedding` rows for ALREADY-PERSISTED `SlideChunk` rows. Entirely
separate from `rag_service.py`'s `embed_and_store_page_chunks` (which
creates NEW `SlideChunk` rows and writes `SlideChunk.embedding`) — this
module never touches `SlideChunk.embedding` and never creates `SlideChunk`
rows at all; `ChunkEmbedding` has no `chunk_text` column, so it can only
ever attach an additional embedding to a chunk that already exists.

AI-provider cutover (local-AI audit): this IS now the production write path
for new slide ingestion — `ingestion_service.process_slide_deck()` calls
`create_slide_chunks_without_embedding()` then this function, under
`get_ollama_retrieval_identity()`, instead of the legacy OpenAI-backed
`rag_service.embed_and_store_page_chunks()`. `reembed_service.py`'s
whole-lesson batch orchestration (EMBEDDING-20 contract) remains a
separate, not-yet-wired-into-any-task tool for backfilling existing
lessons on demand, unrelated to this per-page production path.

Transaction note: this function never calls `db.commit()`/`db.rollback()`
— the caller (the future orchestration) owns transaction boundaries, the
same separation of concerns already used between `ingestion_service.py`
(commits) and `rag_service.py::embed_and_store_page_chunks` (only
`db.add()`s).

Cache vs. write identity note (EMBEDDING-20): cache LOOKUP is keyed by
`content_hash` (to reuse a vector across different chunk_ids sharing
identical text, saving provider calls) + provider/model/embedding_version.
The actual INSERT is always keyed by the specific `chunk_id` — two chunks
sharing a hash still get two separate `ChunkEmbedding` rows (the unique
constraint is on `chunk_id`, not `content_hash`), just with a vector value
computed only once per unique hash.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lesson import ChunkEmbedding, SlideChunk
from app.services.ai.embedding_config import ActiveEmbeddingConfig

_UNIQUE_CONSTRAINT_NAME = "uq_chunk_embeddings_chunk_provider_model_version"


class ChunkEmbeddingWriteError(RuntimeError):
    """Raised for any invalid provider response (wrong vector count, wrong
    dimension) encountered while preparing embeddings to write. Never
    caught internally to insert a partial or substituted vector, and never
    triggers a fallback to a different provider."""


@dataclass(frozen=True)
class ChunkEmbeddingWriteResult:
    inserted: int
    already_cached: int
    conflicted: int


async def _lookup_existing_embeddings_by_identity(
    db: AsyncSession,
    hashes: list[str],
    identity: ActiveEmbeddingConfig,
) -> dict[str, list[float]]:
    """Read-only cache lookup, local to this module (deliberately not
    importing rag_service.py's private `_lookup_cached_embeddings_by_identity`
    across modules — this phase's file scope is this new file only).
    Matches a vector ONLY when content_hash + provider + model +
    embedding_version ALL agree; never reads `SlideChunk.embedding`."""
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


async def embed_and_store_chunk_embeddings(
    db: AsyncSession,
    *,
    chunks: list[SlideChunk],
    identity: ActiveEmbeddingConfig,
) -> ChunkEmbeddingWriteResult:
    """Embeds and stores `ChunkEmbedding` rows for `chunks` under the given
    `identity`. `chunks` must already be persisted (real `.id`). Never
    writes `SlideChunk.embedding`, never creates `SlideChunk` rows, never
    commits/rolls back, never falls back to a different provider on error."""
    if not chunks:
        return ChunkEmbeddingWriteResult(inserted=0, already_cached=0, conflicted=0)

    hashes = list({chunk.content_hash for chunk in chunks})
    cached_by_hash = await _lookup_existing_embeddings_by_identity(db, hashes, identity)

    hashes_needing_embed = [h for h in hashes if h not in cached_by_hash]
    already_cached_count = sum(
        1 for chunk in chunks if chunk.content_hash not in hashes_needing_embed
    )

    if hashes_needing_embed:
        text_by_hash: dict[str, str] = {}
        for chunk in chunks:
            text_by_hash.setdefault(chunk.content_hash, chunk.chunk_text)
        texts_to_embed = [text_by_hash[h] for h in hashes_needing_embed]

        vectors = await identity.provider.embed_documents(texts_to_embed)

        if len(vectors) != len(texts_to_embed):
            raise ChunkEmbeddingWriteError(
                f"Provider returned {len(vectors)} vectors for {len(texts_to_embed)} "
                "input texts — refusing to guess a mapping; not inserting anything."
            )
        for vector in vectors:
            if len(vector) != identity.dimension:
                raise ChunkEmbeddingWriteError(
                    f"Provider {identity.provider_name!r}/{identity.model!r} returned a "
                    f"{len(vector)}-dim vector, expected {identity.dimension}. Not inserting."
                )

        for content_hash, vector in zip(hashes_needing_embed, vectors, strict=True):
            cached_by_hash[content_hash] = vector

    rows = [
        {
            "chunk_id": chunk.id,
            "provider": identity.provider_name,
            "model": identity.model,
            "embedding_version": identity.embedding_version,
            "dimension": identity.dimension,
            "embedding": cached_by_hash[chunk.content_hash],
        }
        for chunk in chunks
    ]

    stmt = (
        pg_insert(ChunkEmbedding)
        .values(rows)
        .on_conflict_do_nothing(constraint=_UNIQUE_CONSTRAINT_NAME)
        .returning(ChunkEmbedding.id)
    )
    result = await db.execute(stmt)
    inserted_count = len(result.scalars().all())
    conflicted_count = len(rows) - inserted_count

    return ChunkEmbeddingWriteResult(
        inserted=inserted_count,
        already_cached=already_cached_count,
        conflicted=conflicted_count,
    )
