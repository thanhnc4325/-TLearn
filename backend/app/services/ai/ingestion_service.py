import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import SlideDeckStatus
from app.models.lesson import SlideDeck, SlidePage
from app.services.ai.chunk_embedding_write_service import embed_and_store_chunk_embeddings
from app.services.ai.embedding_config import get_ollama_retrieval_identity
from app.services.ai.local_chunk_creation import create_slide_chunks_without_embedding
from app.services.slide_processing import extract_pages
from app.services.storage_service import storage_service

logger = logging.getLogger("tlearn.ingestion")


async def process_slide_deck(db: AsyncSession, *, deck_id: uuid.UUID) -> None:
    """Extracts pages, renders images, chunks text, and embeds the chunks
    with the local Ollama provider — runs out-of-request as a background job
    (plan §11/§13).

    AI-provider note (local-AI cutover): embedding generation uses
    `get_ollama_retrieval_identity()` — the exact same Ollama
    (mxbai-embed-large) identity `chat.py`'s AI Tutor route already requires
    for retrieval (`get_ollama_retrieval_identity`/
    `check_lesson_embedding_readiness`). Writing the two with the same
    identity is what makes a freshly-ingested lesson immediately queryable
    by AI Tutor, with no separate backfill step. This replaces the previous
    `rag_service.embed_and_store_page_chunks()` call, which embedded via
    OpenAI into the legacy `SlideChunk.embedding` column — a column no
    production route has read from since AI Tutor's retrieval moved to the
    identity-scoped `ChunkEmbedding` table (see `chat.py`, which always
    passes `retrieval_identity`). That OpenAI path is intentionally left in
    place in `rag_service.py` (not deleted) as a dormant fallback, but this
    call site no longer depends on `OPENAI_API_KEY` or OpenAI API credits.
    Any Ollama failure (down, model not pulled, bad response) raises here
    exactly like an OpenAI failure used to, and is caught by the
    try/except below — deck marked FAILED with the real error message, never
    silently marked READY."""
    deck = await db.get(SlideDeck, deck_id)
    if deck is None:
        logger.warning("process_slide_deck: deck %s not found", deck_id)
        return

    try:
        file_bytes = storage_service.read_bytes(deck.original_file_path)
        pages = extract_pages(file_bytes=file_bytes, file_type=deck.file_type)
        identity = get_ollama_retrieval_identity()

        for extracted in pages:
            image_path = None
            if extracted.image_bytes:
                image_path = storage_service.save_bytes(
                    f"slides/{deck.id}",
                    f"page-{extracted.page_number}.png",
                    extracted.image_bytes,
                )

            slide_page = SlidePage(
                slide_deck_id=deck.id,
                page_number=extracted.page_number,
                title=extracted.title,
                extracted_text=extracted.extracted_text,
                image_path=image_path,
            )
            db.add(slide_page)
            await db.flush()

            created_chunks = await create_slide_chunks_without_embedding(
                db, page=slide_page, lesson_id=deck.lesson_id
            )
            if created_chunks:
                await db.flush()
                await embed_and_store_chunk_embeddings(
                    db, chunks=created_chunks, identity=identity
                )

        deck.status = SlideDeckStatus.READY
        deck.processing_error = None
        await db.commit()
    except Exception as exc:  # noqa: BLE001 — surfaced to the teacher via status endpoint
        await db.rollback()
        deck.status = SlideDeckStatus.FAILED
        deck.processing_error = str(exc)[:2000]
        await db.commit()
        logger.exception("process_slide_deck failed for deck %s", deck_id)
