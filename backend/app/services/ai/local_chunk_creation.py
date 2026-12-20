"""LOCAL-RAG-08C-5: creates `SlideChunk` rows locally from an already-
persisted `SlidePage.extracted_text`, with `embedding = NULL` — no
embedding provider call of any kind. Entirely separate from
`rag_service.embed_and_store_page_chunks()` (the existing OpenAI-backed
ingestion path), which this module never touches or modifies.

A real Ollama vector is attached to these rows in a later step (now the
production ingestion path, see `ingestion_service.process_slide_deck()`)
via `chunk_embedding_write_service.embed_and_store_chunk_embeddings()` —
and, for on-demand whole-lesson backfills, via
`reembed_service.reembed_lesson()`. Both already handle already-persisted
`SlideChunk` rows regardless of their legacy `embedding` value, so no
changes were needed there.

Idempotent per page: re-running this for the same `SlidePage` never
creates a duplicate row for a `content_hash` that page already has,
checked by `(slide_page_id, content_hash)` — there is no DB-level unique
constraint enforcing this (SlideChunk has none), so this module enforces
it itself at the application level before inserting.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lesson import SlideChunk, SlidePage
from app.services.slide_processing import chunk_text


async def create_slide_chunks_without_embedding(
    db: AsyncSession, *, page: SlidePage, lesson_id: uuid.UUID
) -> list[SlideChunk]:
    """Chunks `page.extracted_text` with the existing `chunk_text()` and
    creates one `SlideChunk` per new (not-yet-existing) chunk for this
    page, with `embedding=None`. Returns only the newly created rows —
    chunks whose `content_hash` already exists for this `slide_page_id`
    are skipped, not recreated. Empty/whitespace-only text yields no
    chunks at all, matching `chunk_text()`'s own convention."""
    chunks = chunk_text(page.extracted_text)
    if not chunks:
        return []

    hashes = [c.content_hash for c in chunks]
    existing_result = await db.execute(
        select(SlideChunk.content_hash).where(
            SlideChunk.slide_page_id == page.id,
            SlideChunk.content_hash.in_(hashes),
        )
    )
    existing_hashes = {row[0] for row in existing_result.all()}

    created: list[SlideChunk] = []
    for c in chunks:
        if c.content_hash in existing_hashes:
            continue
        slide_chunk = SlideChunk(
            slide_page_id=page.id,
            lesson_id=lesson_id,
            chunk_text=c.text,
            content_hash=c.content_hash,
            embedding=None,
        )
        db.add(slide_chunk)
        created.append(slide_chunk)
    return created
