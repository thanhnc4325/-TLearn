"""LOCAL-RAG-04C-2: read-only per-lesson embedding-coverage check. Tells a
future caller whether every `SlideChunk` of a lesson already has a
matching `ChunkEmbedding` row for a given embedding identity, so retrieval
can be gated per-lesson instead of being assumed ready — or silently
falling back to a different provider (e.g. OpenAI) for a lesson that
isn't actually covered yet.

Never calls any embedding/chat provider, never writes to the database.
Not imported by `chat_service.py`, `chat.py`, or any other existing module
in this phase — adding this file changes zero current runtime behavior;
wiring it into the AI Tutor route is a separate, not-yet-approved future
phase.
"""

import uuid
from dataclasses import dataclass
from enum import Enum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lesson import ChunkEmbedding, SlideChunk
from app.services.ai.embedding_config import ActiveEmbeddingConfig


class LessonEmbeddingStatus(Enum):
    READY = "ready"
    NOT_READY = "not_ready"
    NO_CHUNKS = "no_chunks"


@dataclass(frozen=True)
class LessonEmbeddingReadiness:
    lesson_id: uuid.UUID
    status: LessonEmbeddingStatus
    total_chunks: int
    ready_chunks: int
    missing_chunk_ids: frozenset[uuid.UUID]


async def check_lesson_embedding_readiness(
    db: AsyncSession, *, lesson_id: uuid.UUID, identity: ActiveEmbeddingConfig
) -> LessonEmbeddingReadiness:
    """A lesson is READY only when EVERY `SlideChunk` it owns has a
    matching `ChunkEmbedding` row for `identity`'s exact (provider, model,
    embedding_version, dimension) — compared per chunk_id via set
    difference, never by comparing totals alone. A lesson with N chunks
    and N `ChunkEmbedding` rows that happen to belong to the WRONG
    identity (or to a different lesson) is therefore correctly NOT_READY,
    not a false-positive READY. A lesson with zero chunks is NO_CHUNKS,
    never READY by default."""
    chunk_id_rows = await db.execute(select(SlideChunk.id).where(SlideChunk.lesson_id == lesson_id))
    chunk_ids = {row[0] for row in chunk_id_rows.all()}

    if not chunk_ids:
        return LessonEmbeddingReadiness(
            lesson_id=lesson_id,
            status=LessonEmbeddingStatus.NO_CHUNKS,
            total_chunks=0,
            ready_chunks=0,
            missing_chunk_ids=frozenset(),
        )

    covered_rows = await db.execute(
        select(ChunkEmbedding.chunk_id).where(
            ChunkEmbedding.chunk_id.in_(chunk_ids),
            ChunkEmbedding.provider == identity.provider_name,
            ChunkEmbedding.model == identity.model,
            ChunkEmbedding.embedding_version == identity.embedding_version,
            ChunkEmbedding.dimension == identity.dimension,
        )
    )
    # Intersect defensively with chunk_ids: the .in_() filter above should
    # already guarantee this, but the result must never be trusted to
    # inflate coverage beyond this lesson's own chunks.
    covered_ids = {row[0] for row in covered_rows.all()} & chunk_ids
    missing_ids = chunk_ids - covered_ids

    status = LessonEmbeddingStatus.READY if not missing_ids else LessonEmbeddingStatus.NOT_READY
    return LessonEmbeddingReadiness(
        lesson_id=lesson_id,
        status=status,
        total_chunks=len(chunk_ids),
        ready_chunks=len(covered_ids),
        missing_chunk_ids=frozenset(missing_ids),
    )
