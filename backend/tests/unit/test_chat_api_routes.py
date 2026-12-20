"""Unit tests for the chat API route's exception mapping — calls the route
function directly (bypassing FastAPI's dependency-injection layer, which
only matters when Depends() defaults aren't already supplied). Verifies
LessonNotFoundError -> 404, and that a Gemini-provider ValueError (schema
mismatch, missing API key) is NOT conflated into the same 404."""

import inspect
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api.v1.chat import get_chat_history as get_chat_history_route
from app.api.v1.chat import send_chat_message as send_chat_message_route
from app.api.v1.chat import send_message_feedback as send_message_feedback_route
from app.models.enums import AccountStatus, UserRole
from app.models.user import User
from app.schemas.chat import ChatSendRequest
from app.services.ai.chat_service import LessonEmbeddingNotReadyError, LessonNotFoundError
from app.services.ai.embedding_readiness import LessonEmbeddingStatus
from app.services.ai.ollama_chat_provider import OllamaChatError
from app.services.ai.ollama_embedding_provider import OllamaEmbeddingError


def _make_user(role: UserRole) -> User:
    return User(
        id=uuid.uuid4(),
        email=f"{role.value}@example.com",
        hashed_password="x",
        full_name=role.value.title(),
        role=role,
        account_status=AccountStatus.ACTIVE,
    )


def _make_student() -> User:
    return _make_user(UserRole.STUDENT)


def _role_dependency(route_func):
    """Pulls the actual `require_role(...)` closure wired into a route's
    `current_user` parameter, so tests exercise the exact Depends() object
    deployed on that route -- not a freshly-constructed require_role() call
    that merely proves the generic mechanism works (already covered by
    test_deps.py)."""
    default = inspect.signature(route_func).parameters["current_user"].default
    return default.dependency


# --- LOCAL-AI-12D: AI Tutor is no longer STUDENT-only -----------------------
# Previously `require_role(UserRole.STUDENT)` rejected TEACHER/ADMIN with a
# 403 even though they can view the same lesson (assert_can_view_lesson
# bypasses enrollment for TEACHER/ADMIN) -- see LOCAL-AI-12D Phase 1 report.


@pytest.mark.parametrize("role", [UserRole.STUDENT, UserRole.TEACHER, UserRole.ADMIN])
async def test_send_chat_message_role_dependency_allows_student_teacher_admin(role) -> None:
    dependency = _role_dependency(send_chat_message_route)
    user = _make_user(role)

    result = await dependency(current_user=user)

    assert result is user


@pytest.mark.parametrize("role", [UserRole.STUDENT, UserRole.TEACHER, UserRole.ADMIN])
async def test_get_chat_history_role_dependency_allows_student_teacher_admin(role) -> None:
    dependency = _role_dependency(get_chat_history_route)
    user = _make_user(role)

    result = await dependency(current_user=user)

    assert result is user


@pytest.mark.parametrize("role", [UserRole.STUDENT, UserRole.TEACHER, UserRole.ADMIN])
async def test_send_message_feedback_role_dependency_allows_student_teacher_admin(role) -> None:
    dependency = _role_dependency(send_message_feedback_route)
    user = _make_user(role)

    result = await dependency(current_user=user)

    assert result is user


async def test_route_maps_lesson_not_found_error_to_404() -> None:
    with patch(
        "app.api.v1.chat.chat_service.send_chat_message",
        AsyncMock(side_effect=LessonNotFoundError("Lesson not found")),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await send_chat_message_route(
                lesson_id=uuid.uuid4(),
                payload=ChatSendRequest(prompt="hi"),
                db=MagicMock(),
                current_user=_make_student(),
            )

    assert exc_info.value.status_code == 404


async def test_route_does_not_map_gemini_schema_mismatch_to_404() -> None:
    with patch(
        "app.api.v1.chat.chat_service.send_chat_message",
        AsyncMock(
            side_effect=ValueError(
                "Gemini returned a response that did not match the expected schema (ChatAnswer)."
            )
        ),
    ):
        with pytest.raises(ValueError):
            await send_chat_message_route(
                lesson_id=uuid.uuid4(),
                payload=ChatSendRequest(prompt="hi"),
                db=MagicMock(),
                current_user=_make_student(),
            )


# --- LOCAL-CHAT-01: AI Tutor routed to Ollama at this call site -----------------


async def test_route_passes_ollama_chat_provider_to_send_chat_message() -> None:
    sentinel_provider = object()
    send_mock = AsyncMock(return_value=MagicMock())
    with patch("app.api.v1.chat.chat_service.send_chat_message", send_mock), patch(
        "app.api.v1.chat.get_ollama_chat_provider", return_value=sentinel_provider
    ):
        await send_chat_message_route(
            lesson_id=uuid.uuid4(),
            payload=ChatSendRequest(prompt="hi"),
            db=MagicMock(),
            current_user=_make_student(),
        )

    _, kwargs = send_mock.call_args
    assert kwargs["chat_provider"] is sentinel_provider


async def test_route_maps_ollama_chat_error_to_503_not_500() -> None:
    with patch(
        "app.api.v1.chat.chat_service.send_chat_message",
        AsyncMock(side_effect=OllamaChatError("Could not connect to Ollama at http://host.docker.internal:11434")),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await send_chat_message_route(
                lesson_id=uuid.uuid4(),
                payload=ChatSendRequest(prompt="hi"),
                db=MagicMock(),
                current_user=_make_student(),
            )

    assert exc_info.value.status_code == 503
    # user-facing message must not leak the raw internal error string
    assert "host.docker.internal" not in exc_info.value.detail


# --- LOCAL-RAG-04C-1: OllamaEmbeddingError handling -------------------------------------


async def test_route_maps_ollama_embedding_error_to_503_not_500() -> None:
    timeout_error = OllamaEmbeddingError("Ollama embedding request timed out after 30.0s")
    with patch(
        "app.api.v1.chat.chat_service.send_chat_message",
        AsyncMock(side_effect=timeout_error),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await send_chat_message_route(
                lesson_id=uuid.uuid4(),
                payload=ChatSendRequest(prompt="hi"),
                db=MagicMock(),
                current_user=_make_student(),
            )

    assert exc_info.value.status_code == 503
    assert "30.0s" not in exc_info.value.detail


# --- LOCAL-RAG-15A-2: Ollama retrieval identity wired into the route --------------------


async def test_route_passes_ollama_retrieval_identity_to_send_chat_message() -> None:
    """The production route must now always pass `retrieval_identity`, so
    `chat_service.send_chat_message` can no longer take the legacy OpenAI
    retrieval branch from this call site."""
    sentinel_identity = object()
    send_mock = AsyncMock(return_value=MagicMock())
    with patch("app.api.v1.chat.chat_service.send_chat_message", send_mock), patch(
        "app.api.v1.chat.get_ollama_chat_provider", return_value=MagicMock()
    ), patch("app.api.v1.chat.get_ollama_retrieval_identity", return_value=sentinel_identity):
        await send_chat_message_route(
            lesson_id=uuid.uuid4(),
            payload=ChatSendRequest(prompt="hi"),
            db=MagicMock(),
            current_user=_make_student(),
        )

    _, kwargs = send_mock.call_args
    assert kwargs["retrieval_identity"] is sentinel_identity


async def test_route_maps_lesson_embedding_not_ready_error_to_503_not_500() -> None:
    not_ready_error = LessonEmbeddingNotReadyError(uuid.uuid4(), LessonEmbeddingStatus.NOT_READY)
    with patch(
        "app.api.v1.chat.chat_service.send_chat_message",
        AsyncMock(side_effect=not_ready_error),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await send_chat_message_route(
                lesson_id=uuid.uuid4(),
                payload=ChatSendRequest(prompt="hi"),
                db=MagicMock(),
                current_user=_make_student(),
            )

    assert exc_info.value.status_code == 503
    # user-facing message must not leak internal status/lesson_id details,
    # and must not be confused with the lesson-not-found (404) case
    assert "NOT_READY" not in exc_info.value.detail
    assert exc_info.value.detail != ""
