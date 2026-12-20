"""LOCAL-RAG-01: thin orchestration limited to a single lesson's
already-persisted `SlideChunk` rows — loads them and delegates the actual
embed+write work to `chunk_embedding_write_service.embed_and_store_chunk_embeddings`.

Not registered as an API endpoint or ARQ task in this phase (that wiring is
a separate, not-yet-approved future phase) — callable directly from tests
or a future endpoint/task. Never commits/rolls back, same
transaction-ownership contract as `embed_and_store_chunk_embeddings` itself:
the caller owns the transaction boundary.

Real-data note: migration `0b5f720db72b` (adds `chunk_embeddings`) is
applied on the running `tlearn-postgres` instance (re-confirmed via
`alembic current` during the local-AI provider audit, 2026-10-28), and
every pre-existing lesson's chunks already had full `ChunkEmbedding`
coverage under the Ollama identity by that point (verified read-only;
some earlier, unrecorded session/backfill populated them — this module's
own git history was not traced to confirm whether `reembed_lesson` itself
was ever actually invoked for that backfill or whether it happened some
other way). This module itself still does not run or check for that
migration — it is a plain on-demand tool, not wired into any API route or
ARQ task; the production embedding path for NEWLY ingested slides is
`ingestion_service.process_slide_deck()`, not this function."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lesson import SlideChunk
from app.services.ai.chunk_embedding_write_service import (
    ChunkEmbeddingWriteResult,
    embed_and_store_chunk_embeddings,
)
from app.services.ai.embedding_config import ActiveEmbeddingConfig


async def reembed_lesson(
    db: AsyncSession, *, lesson_id: uuid.UUID, identity: ActiveEmbeddingConfig
) -> ChunkEmbeddingWriteResult:
    """Loads every `SlideChunk` row belonging to `lesson_id` and embeds+
    stores a `ChunkEmbedding` for each under `identity`, reusing any
    existing vector that already matches `identity` by content hash."""
    result = await db.execute(select(SlideChunk).where(SlideChunk.lesson_id == lesson_id))
    chunks = list(result.scalars().all())
    return await embed_and_store_chunk_embeddings(db, chunks=chunks, identity=identity)
