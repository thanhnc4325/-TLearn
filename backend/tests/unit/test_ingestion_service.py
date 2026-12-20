"""Unit tests for ingestion_service.py's local-AI cutover (slide ingestion
no longer depends on OpenAI) — fully offline. AsyncSession, storage_service,
extract_pages and the embedding provider are all mocked/monkeypatched; no
real PostgreSQL, Ollama, or OpenAI call is ever made."""

import uuid
from unittest.mock import AsyncMock, MagicMock

from app.models.enums import SlideDeckStatus, SlideFileType
from app.models.lesson import SlideDeck
from app.services.ai import ingestion_service
from app.services.ai.embedding_config import ActiveEmbeddingConfig
from app.services.slide_processing import ExtractedPage


def _deck() -> SlideDeck:
    return SlideDeck(
        id=uuid.uuid4(),
        lesson_id=uuid.uuid4(),
        original_file_path="decks/fake.pdf",
        file_type=SlideFileType.PDF,
        status=SlideDeckStatus.PROCESSING,
    )


def _mock_db() -> MagicMock:
    db = MagicMock()
    db.get = AsyncMock()
    db.add = MagicMock()
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    hash_lookup_result = MagicMock()
    hash_lookup_result.all.return_value = []
    insert_result = MagicMock()
    insert_result.scalars.return_value.all.return_value = []
    # local_chunk_creation's existing-hash lookup, then
    # chunk_embedding_write_service's cache lookup, then its insert —
    # three SELECT/INSERT executes per page with real content.
    db.execute = AsyncMock(side_effect=[hash_lookup_result, hash_lookup_result, insert_result])
    return db


def _identity() -> ActiveEmbeddingConfig:
    provider = MagicMock()
    provider.embed_documents = AsyncMock(return_value=[[0.0] * 1024])
    return ActiveEmbeddingConfig(
        provider_name="ollama",
        model="mxbai-embed-large",
        embedding_version="ollama-mxbai-embed-large-v1",
        dimension=1024,
        provider=provider,
    )


async def test_process_slide_deck_embeds_via_ollama_identity_not_openai(monkeypatch) -> None:
    deck = _deck()
    db = _mock_db()
    db.get.return_value = deck
    identity = _identity()

    monkeypatch.setattr(ingestion_service, "get_ollama_retrieval_identity", lambda: identity)
    monkeypatch.setattr(
        ingestion_service,
        "extract_pages",
        lambda *, file_bytes, file_type: [
            ExtractedPage(page_number=1, title="P1", extracted_text="Some real slide text.", image_bytes=None)
        ],
    )
    monkeypatch.setattr(
        ingestion_service.storage_service, "read_bytes", lambda path: b"fake-bytes"
    )

    await ingestion_service.process_slide_deck(db, deck_id=deck.id)

    assert deck.status == SlideDeckStatus.READY
    assert deck.processing_error is None
    identity.provider.embed_documents.assert_awaited_once()


async def test_process_slide_deck_marks_failed_on_ollama_error(monkeypatch) -> None:
    deck = _deck()
    db = _mock_db()
    db.get.return_value = deck
    identity = _identity()
    identity.provider.embed_documents = AsyncMock(
        side_effect=RuntimeError("Could not connect to Ollama at http://host.docker.internal:11434")
    )

    monkeypatch.setattr(ingestion_service, "get_ollama_retrieval_identity", lambda: identity)
    monkeypatch.setattr(
        ingestion_service,
        "extract_pages",
        lambda *, file_bytes, file_type: [
            ExtractedPage(page_number=1, title="P1", extracted_text="Some real slide text.", image_bytes=None)
        ],
    )
    monkeypatch.setattr(
        ingestion_service.storage_service, "read_bytes", lambda path: b"fake-bytes"
    )

    await ingestion_service.process_slide_deck(db, deck_id=deck.id)

    assert deck.status == SlideDeckStatus.FAILED
    assert "Ollama" in deck.processing_error


async def test_process_slide_deck_skips_embedding_for_empty_page_text(monkeypatch) -> None:
    deck = _deck()
    db = _mock_db()
    db.get.return_value = deck
    identity = _identity()

    monkeypatch.setattr(ingestion_service, "get_ollama_retrieval_identity", lambda: identity)
    monkeypatch.setattr(
        ingestion_service,
        "extract_pages",
        lambda *, file_bytes, file_type: [
            ExtractedPage(page_number=1, title="Blank", extracted_text="", image_bytes=None)
        ],
    )
    monkeypatch.setattr(
        ingestion_service.storage_service, "read_bytes", lambda path: b"fake-bytes"
    )

    await ingestion_service.process_slide_deck(db, deck_id=deck.id)

    assert deck.status == SlideDeckStatus.READY
    identity.provider.embed_documents.assert_not_awaited()


async def test_process_slide_deck_not_found_logs_and_returns(monkeypatch) -> None:
    db = _mock_db()
    db.get.return_value = None

    await ingestion_service.process_slide_deck(db, deck_id=uuid.uuid4())

    db.commit.assert_not_awaited()
