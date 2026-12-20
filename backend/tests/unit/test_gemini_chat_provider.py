"""Unit tests for GeminiChatProvider — the google-genai client is always
mocked here; no real network calls are made."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import BaseModel

from app.services.ai.gemini_chat_provider import GeminiChatConfigError, GeminiChatProvider


class _Answer(BaseModel):
    answer: str
    suggested_questions: list[str]


def _mock_client_returning(parsed: object, usage: object = None) -> MagicMock:
    client = MagicMock()
    response = MagicMock()
    response.parsed = parsed
    response.usage_metadata = usage
    client.aio.models.generate_content = AsyncMock(return_value=response)
    return client


def _make_provider(client: MagicMock) -> GeminiChatProvider:
    with patch("app.services.ai.gemini_chat_provider.genai.Client", return_value=client):
        return GeminiChatProvider(api_key="fake-key", model="gemini-3.8-flash")


# --- missing API key handling -------------------------------------------------------


def test_raises_clear_error_without_api_key() -> None:
    with pytest.raises(GeminiChatConfigError, match="GEMINI_API_KEY"):
        GeminiChatProvider(api_key="", model="gemini-3.8-flash")


def test_constructs_client_only_with_api_key_present() -> None:
    client = _mock_client_returning(_Answer(answer="ok", suggested_questions=[]))
    with patch(
        "app.services.ai.gemini_chat_provider.genai.Client", return_value=client
    ) as ctor:
        GeminiChatProvider(api_key="fake-key", model="gemini-3.8-flash")
    ctor.assert_called_once_with(api_key="fake-key")


# --- successful structured generation ------------------------------------------------


async def test_generate_structured_returns_parsed_model() -> None:
    expected = _Answer(answer="**Blocker** means...", suggested_questions=["Q1?", "Q2?"])
    client = _mock_client_returning(expected)
    provider = _make_provider(client)

    result = await provider.generate_structured(
        system_prompt="system rules", user_prompt="what is a blocker?", response_model=_Answer
    )

    assert result is expected


async def test_generate_structured_passes_system_instruction_and_schema() -> None:
    client = _mock_client_returning(_Answer(answer="ok", suggested_questions=[]))
    provider = _make_provider(client)

    await provider.generate_structured(
        system_prompt="my system prompt", user_prompt="my question", response_model=_Answer
    )

    _, kwargs = client.aio.models.generate_content.call_args
    assert kwargs["model"] == "gemini-3.8-flash"
    assert kwargs["contents"] == "my question"
    config = kwargs["config"]
    assert config.system_instruction == "my system prompt"
    assert config.response_mime_type == "application/json"
    assert config.response_schema is _Answer


async def test_raises_when_response_not_parsed() -> None:
    client = _mock_client_returning(None)
    provider = _make_provider(client)

    with pytest.raises(ValueError, match="did not match the expected schema"):
        await provider.generate_structured(
            system_prompt="s", user_prompt="u", response_model=_Answer
        )


# --- Gemini API error propagation -----------------------------------------------------


async def test_api_error_propagates_to_caller() -> None:
    client = MagicMock()
    client.aio.models.generate_content = AsyncMock(
        side_effect=RuntimeError("simulated Gemini generation failure")
    )
    provider = _make_provider(client)

    with pytest.raises(RuntimeError, match="simulated Gemini generation failure"):
        await provider.generate_structured(
            system_prompt="s", user_prompt="u", response_model=_Answer
        )
