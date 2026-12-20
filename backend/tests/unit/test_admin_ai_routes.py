"""Unit tests for the admin_ai API routes — calls route functions
directly (bypassing FastAPI's DI layer), same convention as
test_speaking_sessions_routes.py. Verifies each route delegates to
admin_ai_service with the right arguments, and that the RAG-eval route
only constructs a chat provider when the caller actually asked for a
generated answer (never an unconditional extra Ollama call)."""

import uuid
from unittest.mock import AsyncMock, patch

from app.api.v1.admin_ai import get_ai_document_detail as get_detail_route
from app.api.v1.admin_ai import get_ai_overview as get_overview_route
from app.api.v1.admin_ai import list_ai_documents as list_documents_route
from app.api.v1.admin_ai import list_ai_jobs as list_jobs_route
from app.api.v1.admin_ai import retry_ai_document as retry_document_route
from app.api.v1.admin_ai import run_ai_rag_eval_query as rag_eval_route
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.admin_ai import RagEvalRequest


def _make_admin() -> User:
    return User(
        id=uuid.uuid4(), email="admin@example.com", hashed_password="x",
        full_name="Admin", role=UserRole.ADMIN,
    )


async def test_get_ai_overview_route_delegates_to_service() -> None:
    admin = _make_admin()
    sentinel = object()
    with patch(
        "app.api.v1.admin_ai.admin_ai_service.get_overview", AsyncMock(return_value=sentinel)
    ) as mocked:
        result = await get_overview_route(db="db", _current_user=admin)

    mocked.assert_awaited_once_with("db")
    assert result is sentinel


async def test_list_ai_documents_route_passes_pagination_through() -> None:
    admin = _make_admin()
    sentinel = object()
    with patch(
        "app.api.v1.admin_ai.admin_ai_service.list_documents", AsyncMock(return_value=sentinel)
    ) as mocked:
        result = await list_documents_route(page=2, page_size=10, db="db", _current_user=admin)

    mocked.assert_awaited_once_with("db", page=2, page_size=10)
    assert result is sentinel


async def test_get_ai_document_detail_route_delegates_with_deck_id() -> None:
    admin = _make_admin()
    deck_id = uuid.uuid4()
    sentinel = object()
    with patch(
        "app.api.v1.admin_ai.admin_ai_service.get_document_detail", AsyncMock(return_value=sentinel)
    ) as mocked:
        result = await get_detail_route(deck_id, db="db", _current_user=admin)

    mocked.assert_awaited_once_with("db", deck_id=deck_id)
    assert result is sentinel


async def test_retry_ai_document_route_delegates_with_deck_id() -> None:
    admin = _make_admin()
    deck_id = uuid.uuid4()
    sentinel = object()
    with patch(
        "app.api.v1.admin_ai.admin_ai_service.retry_document", AsyncMock(return_value=sentinel)
    ) as mocked:
        result = await retry_document_route(deck_id, db="db", _current_user=admin)

    mocked.assert_awaited_once_with("db", deck_id=deck_id)
    assert result is sentinel


async def test_list_ai_jobs_route_delegates_to_service() -> None:
    admin = _make_admin()
    sentinel = object()
    with patch(
        "app.api.v1.admin_ai.admin_ai_service.list_recent_jobs", AsyncMock(return_value=sentinel)
    ) as mocked:
        result = await list_jobs_route(db="db", _current_user=admin)

    mocked.assert_awaited_once_with("db")
    assert result is sentinel


async def test_rag_eval_route_passes_none_chat_provider_when_answer_not_requested() -> None:
    admin = _make_admin()
    payload = RagEvalRequest(lessonId=uuid.uuid4(), query="hi", topK=5, generateAnswer=False)
    sentinel = object()
    with (
        patch(
            "app.api.v1.admin_ai.admin_ai_service.run_rag_evaluation",
            AsyncMock(return_value=sentinel),
        ) as mocked,
        patch("app.api.v1.admin_ai.get_ollama_chat_provider") as get_provider,
    ):
        result = await rag_eval_route(payload, db="db", current_user=admin)

    get_provider.assert_not_called()
    _, kwargs = mocked.call_args
    assert kwargs["chat_provider"] is None
    assert kwargs["generate_answer"] is False
    assert kwargs["admin_user_id"] == admin.id
    assert result is sentinel


async def test_rag_eval_route_builds_ollama_provider_when_answer_requested() -> None:
    admin = _make_admin()
    payload = RagEvalRequest(lessonId=uuid.uuid4(), query="hi", topK=5, generateAnswer=True)
    sentinel = object()
    fake_provider = object()
    with (
        patch(
            "app.api.v1.admin_ai.admin_ai_service.run_rag_evaluation",
            AsyncMock(return_value=sentinel),
        ) as mocked,
        patch(
            "app.api.v1.admin_ai.get_ollama_chat_provider", return_value=fake_provider
        ) as get_provider,
    ):
        result = await rag_eval_route(payload, db="db", current_user=admin)

    get_provider.assert_called_once()
    _, kwargs = mocked.call_args
    assert kwargs["chat_provider"] is fake_provider
    assert kwargs["generate_answer"] is True
    assert result is sentinel
