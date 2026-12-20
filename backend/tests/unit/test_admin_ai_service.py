"""Unit tests for admin_ai_service (AI Center, AI_CENTER_IMPLEMENTATION_PLAN.md
§2) — every external dependency (DB, Ollama httpx client, Redis, arq) is
mocked. Asserts the central guarantee: every number comes from a real
COUNT/query or a real health probe, never a fabricated placeholder, and
the ingestion retry only ever re-enqueues the EXISTING
`process_slide_deck_task` job, never a second pipeline."""

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import HTTPException
from redis.exceptions import ConnectionError as RedisConnectionError

from app.models.enums import ChatRole, SlideDeckStatus, SlideFileType, SpeakingSubmissionStatus
from app.models.lesson import SlideDeck, SlidePage
from app.models.speaking import SpeakingSessionTurn, SpeakingSubmission
from app.services import admin_ai_service
from app.services.ai.embedding_readiness import LessonEmbeddingReadiness, LessonEmbeddingStatus
from app.services.ai.ollama_embedding_provider import OllamaEmbeddingError


def _make_deck(**overrides) -> SlideDeck:
    defaults = dict(
        id=uuid.uuid4(),
        lesson_id=uuid.uuid4(),
        original_file_path="x.pdf",
        file_type=SlideFileType.PDF,
        status=SlideDeckStatus.READY,
        processing_error=None,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    defaults.update(overrides)
    return SlideDeck(**defaults)


def _mock_db(*, scalar_results=None, execute_results: list | None = None) -> MagicMock:
    db = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    if scalar_results is not None:
        db.scalar = AsyncMock(side_effect=scalar_results)
    else:
        db.scalar = AsyncMock(return_value=0)

    if execute_results is not None:
        db.execute = AsyncMock(side_effect=execute_results)
    return db


def _execute_result(*, first=None, all_rows=None, scalars_all=None) -> MagicMock:
    result = MagicMock()
    result.first.return_value = first
    result.all.return_value = all_rows or []
    result.scalars.return_value.all.return_value = scalars_all or []
    return result


# --- _check_ollama -----------------------------------------------------------------


class _FakeAsyncClient:
    def __init__(self, response=None, raise_error=None) -> None:
        self._response = response
        self._raise_error = raise_error

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, _url):
        if self._raise_error:
            raise self._raise_error
        return self._response


def _fake_response(json_data: dict) -> MagicMock:
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value=json_data)
    return resp


async def test_check_ollama_reports_pulled_models_when_reachable() -> None:
    client = _FakeAsyncClient(
        response=_fake_response({"models": [{"name": "qwen3:8b"}, {"name": "mxbai-embed-large"}]})
    )
    with patch("app.services.admin_ai_service.httpx.AsyncClient", return_value=client):
        result = await admin_ai_service._check_ollama()

    assert result.reachable is True
    assert result.error is None
    assert result.chat_model_pulled is True
    assert result.embedding_model_pulled is True
    assert "qwen3:8b" in result.pulled_models


async def test_check_ollama_reports_unreachable_on_connect_error() -> None:
    client = _FakeAsyncClient(raise_error=httpx.ConnectError("refused"))
    with patch("app.services.admin_ai_service.httpx.AsyncClient", return_value=client):
        result = await admin_ai_service._check_ollama()

    assert result.reachable is False
    assert result.error is not None
    # Unknown, not False: with no /api/tags response "not pulled" cannot be claimed.
    assert result.chat_model_pulled is None
    assert result.embedding_model_pulled is None
    assert result.pulled_models == []


# --- _check_worker -----------------------------------------------------------------


async def test_check_worker_parses_arq_health_key() -> None:
    fake_redis = MagicMock()
    fake_redis.get = AsyncMock(
        return_value="Nov-08 06:10:44 j_complete=4 j_failed=1 j_retried=2 j_ongoing=3 queued=5"
    )
    fake_redis.zcard = AsyncMock(return_value=5)
    with patch("app.services.admin_ai_service.get_redis", return_value=fake_redis):
        result = await admin_ai_service._check_worker()

    assert result.alive is True
    assert (result.jobs_completed, result.jobs_failed, result.jobs_retried) == (4, 1, 2)
    assert (result.jobs_ongoing, result.queued_jobs) == (3, 5)


async def test_check_worker_reports_dead_when_heartbeat_key_missing() -> None:
    fake_redis = MagicMock()
    fake_redis.get = AsyncMock(return_value=None)
    fake_redis.zcard = AsyncMock(return_value=0)
    with patch("app.services.admin_ai_service.get_redis", return_value=fake_redis):
        result = await admin_ai_service._check_worker()

    assert result.alive is False
    assert result.jobs_completed is None


async def test_check_worker_is_unknown_when_redis_unreachable() -> None:
    fake_redis = MagicMock()
    fake_redis.get = AsyncMock(side_effect=RedisConnectionError("down"))
    with patch("app.services.admin_ai_service.get_redis", return_value=fake_redis):
        result = await admin_ai_service._check_worker()

    assert result.alive is None
    assert result.error is not None


# --- _check_redis ------------------------------------------------------------------


async def test_check_redis_reports_in_flight_and_waiting_counts() -> None:
    fake_redis = MagicMock()
    fake_redis.ping = AsyncMock(return_value=True)
    fake_limiter = MagicMock()
    fake_limiter.get_in_flight_count = AsyncMock(return_value=3)
    fake_limiter.get_waiting_count = AsyncMock(return_value=1)

    with (
        patch("app.services.admin_ai_service.get_redis", return_value=fake_redis),
        patch("app.services.admin_ai_service.RedisConcurrencyLimiter", return_value=fake_limiter),
    ):
        result = await admin_ai_service._check_redis()

    assert result.reachable is True
    assert result.in_flight_requests == 3
    assert result.waiting_requests == 1


async def test_check_redis_reports_unreachable_without_fabricating_counts() -> None:
    fake_redis = MagicMock()
    fake_redis.ping = AsyncMock(side_effect=RedisConnectionError("down"))

    with patch("app.services.admin_ai_service.get_redis", return_value=fake_redis):
        result = await admin_ai_service._check_redis()

    assert result.reachable is False
    assert result.in_flight_requests is None
    assert result.waiting_requests is None


# --- get_overview ------------------------------------------------------------------


async def test_get_overview_maps_each_count_in_order() -> None:
    # documents_total, documents_ready, documents_processing, documents_failed,
    # total_chunks, total_embeddings, total_speaking_submissions,
    # total_speaking_session_turns -- exactly the order get_overview issues them.
    db = _mock_db(scalar_results=[10, 7, 2, 1, 50, 50, 20, 30])

    fake_ollama_status = admin_ai_service.AiOllamaStatusOut(
        reachable=True,
        pulledModels=["qwen3:8b"],
        chatModelConfigured="qwen3:8b",
        chatModelPulled=True,
        embeddingModelConfigured="mxbai-embed-large",
        embeddingModelPulled=True,
    )
    fake_redis_status = admin_ai_service.AiRedisStatusOut(
        reachable=True, inFlightRequests=0, waitingRequests=0
    )
    with (
        patch("app.services.admin_ai_service._check_ollama", AsyncMock(return_value=fake_ollama_status)),
        patch("app.services.admin_ai_service._check_redis", AsyncMock(return_value=fake_redis_status)),
        patch(
            "app.services.admin_ai_service._check_worker",
            AsyncMock(return_value=admin_ai_service.AiWorkerStatusOut(alive=True)),
        ),
    ):
        overview = await admin_ai_service.get_overview(db)

    assert overview.documents_total == 10
    assert overview.documents_ready == 7
    assert overview.documents_processing == 2
    assert overview.documents_failed == 1
    assert overview.total_chunks == 50
    assert overview.total_embeddings == 50
    assert overview.total_speaking_submissions == 20
    assert overview.total_speaking_session_turns == 30
    assert overview.gpu_ram_monitoring_supported is False
    assert overview.embedding_identity.provider_name == "ollama"
    assert overview.embedding_identity.dimension == 1024


# --- list_documents ------------------------------------------------------------------


async def test_list_documents_joins_lesson_and_course_titles_and_counts_chunks() -> None:
    deck = _make_deck()
    db = _mock_db(
        scalar_results=[1, 4],  # total_items, then this deck's chunk_count
        execute_results=[_execute_result(all_rows=[(deck, "Lesson 1", "Course A")])],
    )

    result = await admin_ai_service.list_documents(db, page=1, page_size=20)

    assert result.page_info.total_items == 1
    assert len(result.items) == 1
    item = result.items[0]
    assert item.lesson_title == "Lesson 1"
    assert item.course_title == "Course A"
    assert item.chunk_count == 4
    assert item.status == SlideDeckStatus.READY


# --- get_document_detail ------------------------------------------------------------


async def test_get_document_detail_includes_pages_and_embedding_readiness() -> None:
    deck = _make_deck()
    page = SlidePage(
        id=uuid.uuid4(),
        slide_deck_id=deck.id,
        page_number=1,
        title="Page 1",
        extracted_text="x" * 10,
    )
    db = _mock_db(
        scalar_results=[6],  # chunk_count
        execute_results=[
            _execute_result(first=(deck, "Lesson 1", "Course A")),
            _execute_result(scalars_all=[page]),
        ],
    )
    readiness = LessonEmbeddingReadiness(
        lesson_id=deck.lesson_id,
        status=LessonEmbeddingStatus.READY,
        total_chunks=6,
        ready_chunks=6,
        missing_chunk_ids=frozenset(),
    )
    with patch(
        "app.services.admin_ai_service.check_lesson_embedding_readiness",
        AsyncMock(return_value=readiness),
    ):
        detail = await admin_ai_service.get_document_detail(db, deck_id=deck.id)

    assert detail.document.chunk_count == 6
    assert detail.embedding_status == "ready"
    assert detail.embedding_total_chunks == 6
    assert len(detail.pages) == 1
    assert detail.pages[0].title == "Page 1"


async def test_get_document_detail_raises_404_when_not_found() -> None:
    db = _mock_db(execute_results=[_execute_result(first=None)])

    with pytest.raises(HTTPException) as exc_info:
        await admin_ai_service.get_document_detail(db, deck_id=uuid.uuid4())

    assert exc_info.value.status_code == 404


# --- retry_document ------------------------------------------------------------------


async def test_retry_document_reenqueues_existing_task_for_failed_deck() -> None:
    deck = _make_deck(status=SlideDeckStatus.FAILED, processing_error="boom")
    db = _mock_db(
        scalar_results=[2],  # chunk_count
        execute_results=[_execute_result(first=(deck, "Lesson 1", "Course A"))],
    )
    fake_pool = MagicMock()
    fake_pool.enqueue_job = AsyncMock()

    with patch("app.services.admin_ai_service.get_arq_pool", AsyncMock(return_value=fake_pool)):
        result = await admin_ai_service.retry_document(db, deck_id=deck.id)

    assert deck.status == SlideDeckStatus.PROCESSING
    assert deck.processing_error is None
    db.commit.assert_awaited_once()
    fake_pool.enqueue_job.assert_awaited_once_with("process_slide_deck_task", str(deck.id))
    assert result.status == SlideDeckStatus.PROCESSING


async def test_retry_document_rejects_a_deck_that_is_not_failed() -> None:
    deck = _make_deck(status=SlideDeckStatus.READY)
    db = _mock_db(execute_results=[_execute_result(first=(deck, "Lesson 1", "Course A"))])

    with pytest.raises(HTTPException) as exc_info:
        await admin_ai_service.retry_document(db, deck_id=deck.id)

    assert exc_info.value.status_code == 409
    db.commit.assert_not_awaited()


# --- list_recent_jobs ----------------------------------------------------------------


async def test_list_recent_jobs_merges_and_sorts_across_entities() -> None:
    now = datetime.now(UTC)
    deck = _make_deck(status=SlideDeckStatus.FAILED, created_at=now)
    submission = SpeakingSubmission(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        lesson_id=None,
        topic="Ordering food",
        audio_file_path="x",
        status=SpeakingSubmissionStatus.PROCESSING,
        submitted_at=now,
    )
    turn = SpeakingSessionTurn(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        turn_index=2,
        role=ChatRole.USER,
        status=SpeakingSubmissionStatus.FAILED,
        audio_file_path="x",
        created_at=now,
    )
    db = _mock_db(
        execute_results=[
            _execute_result(all_rows=[(deck, "Lesson 1")]),
            _execute_result(scalars_all=[submission]),
            _execute_result(scalars_all=[turn]),
        ]
    )

    result = await admin_ai_service.list_recent_jobs(db)

    kinds = {job.kind for job in result.items}
    assert kinds == {"document_ingestion", "speaking_submission", "speaking_session_turn"}
    assert len(result.items) == 3


# --- run_rag_evaluation --------------------------------------------------------------


async def test_run_rag_evaluation_raises_404_for_unknown_lesson() -> None:
    db = MagicMock()
    db.get = AsyncMock(return_value=None)

    with pytest.raises(HTTPException) as exc_info:
        await admin_ai_service.run_rag_evaluation(
            db,
            lesson_id=uuid.uuid4(),
            query="hello",
            top_k=5,
            generate_answer=False,
            admin_user_id=uuid.uuid4(),
            chat_provider=None,
        )

    assert exc_info.value.status_code == 404


async def test_run_rag_evaluation_returns_retrieved_chunks_without_generating_answer() -> None:
    lesson = MagicMock()
    db = MagicMock()
    db.get = AsyncMock(return_value=lesson)

    readiness = LessonEmbeddingReadiness(
        lesson_id=uuid.uuid4(),
        status=LessonEmbeddingStatus.READY,
        total_chunks=3,
        ready_chunks=3,
        missing_chunk_ids=frozenset(),
    )
    chunk = MagicMock(id=uuid.uuid4(), chunk_text="some text")
    page = MagicMock(page_number=1, title="Page 1")

    with (
        patch(
            "app.services.admin_ai_service.check_lesson_embedding_readiness",
            AsyncMock(return_value=readiness),
        ),
        patch(
            "app.services.admin_ai_service.retrieve_relevant_chunks_by_identity",
            AsyncMock(return_value=[(chunk, page, 0.9)]),
        ),
    ):
        result = await admin_ai_service.run_rag_evaluation(
            db,
            lesson_id=uuid.uuid4(),
            query="What is this about?",
            top_k=5,
            generate_answer=False,
            admin_user_id=uuid.uuid4(),
            chat_provider=None,
        )

    assert result.embedding_status == "ready"
    assert len(result.retrieved_chunks) == 1
    assert result.retrieved_chunks[0].similarity == 0.9
    assert result.answer is None
    assert result.answer_error is None


async def test_run_rag_evaluation_generates_answer_from_retrieved_context() -> None:
    lesson = MagicMock()
    db = MagicMock()
    db.get = AsyncMock(return_value=lesson)

    readiness = LessonEmbeddingReadiness(
        lesson_id=uuid.uuid4(),
        status=LessonEmbeddingStatus.READY,
        total_chunks=1,
        ready_chunks=1,
        missing_chunk_ids=frozenset(),
    )
    chunk = MagicMock(id=uuid.uuid4(), chunk_text="Paris is the capital of France.")
    page = MagicMock(page_number=1, title="Page 1")
    fake_provider = MagicMock()
    fake_provider.generate_structured = AsyncMock(
        return_value=admin_ai_service._RagEvalAnswerOutput(answer="Paris.")
    )

    with (
        patch(
            "app.services.admin_ai_service.check_lesson_embedding_readiness",
            AsyncMock(return_value=readiness),
        ),
        patch(
            "app.services.admin_ai_service.retrieve_relevant_chunks_by_identity",
            AsyncMock(return_value=[(chunk, page, 0.95)]),
        ),
        patch("app.services.admin_ai_service.check_and_increment_ai_quota", AsyncMock()) as quota,
    ):
        result = await admin_ai_service.run_rag_evaluation(
            db,
            lesson_id=uuid.uuid4(),
            query="What is the capital of France?",
            top_k=5,
            generate_answer=True,
            admin_user_id=uuid.uuid4(),
            chat_provider=fake_provider,
        )

    quota.assert_awaited_once()
    assert result.answer == "Paris."
    assert result.answer_error is None


async def test_run_rag_evaluation_sets_answer_error_when_nothing_was_retrieved() -> None:
    lesson = MagicMock()
    db = MagicMock()
    db.get = AsyncMock(return_value=lesson)

    readiness = LessonEmbeddingReadiness(
        lesson_id=uuid.uuid4(),
        status=LessonEmbeddingStatus.NO_CHUNKS,
        total_chunks=0,
        ready_chunks=0,
        missing_chunk_ids=frozenset(),
    )
    fake_provider = MagicMock()
    fake_provider.generate_structured = AsyncMock()

    with (
        patch(
            "app.services.admin_ai_service.check_lesson_embedding_readiness",
            AsyncMock(return_value=readiness),
        ),
        patch(
            "app.services.admin_ai_service.retrieve_relevant_chunks_by_identity",
            AsyncMock(return_value=[]),
        ),
    ):
        result = await admin_ai_service.run_rag_evaluation(
            db,
            lesson_id=uuid.uuid4(),
            query="anything",
            top_k=5,
            generate_answer=True,
            admin_user_id=uuid.uuid4(),
            chat_provider=fake_provider,
        )

    assert result.answer is None
    assert result.answer_error is not None
    fake_provider.generate_structured.assert_not_awaited()


async def test_run_rag_evaluation_surfaces_embedding_outage_as_503() -> None:
    lesson = MagicMock()
    db = MagicMock()
    db.get = AsyncMock(return_value=lesson)

    readiness = LessonEmbeddingReadiness(
        lesson_id=uuid.uuid4(),
        status=LessonEmbeddingStatus.READY,
        total_chunks=3,
        ready_chunks=3,
        missing_chunk_ids=frozenset(),
    )
    with (
        patch(
            "app.services.admin_ai_service.check_lesson_embedding_readiness",
            AsyncMock(return_value=readiness),
        ),
        patch(
            "app.services.admin_ai_service.retrieve_relevant_chunks_by_identity",
            AsyncMock(side_effect=OllamaEmbeddingError("down")),
        ),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await admin_ai_service.run_rag_evaluation(
                db,
                lesson_id=uuid.uuid4(),
                query="anything",
                top_k=5,
                generate_answer=False,
                admin_user_id=uuid.uuid4(),
                chat_provider=None,
            )

    assert exc_info.value.status_code == 503
