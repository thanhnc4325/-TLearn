"""Gemini implementation of ChatProvider — used for the RAG-answer chat
generation (chat_service.py). Replaces OpenAI chat/RAG generation entirely.

Model choice (gemini-3.8-flash): verified against Google's own docs at
implementation time, not assumed from training data — the previously
plausible default, gemini-2.5-flash, is scheduled to shut down 2026-10-16.
gemini-3.8-flash is the current stable flagship flash-tier model.

API choice: uses the classic `client.aio.models.generate_content` surface
rather than the newer Interactions API (GA June 2026, now the documented
default for new projects) because its async method signature and full
parameter set could not be independently confirmed from official docs at
implementation time, whereas `client.aio.models.*` was directly confirmed
(and is the same namespace already used for embeddings). `generate_content`
remains officially "fully supported," not deprecated. Revisit if/when the
Interactions API's async surface is confirmed and adoption is desired.
"""

import logging
from typing import TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel

from app.core.config import get_settings
from app.services.ai.chat_provider import ChatProvider

logger = logging.getLogger("tlearn.ai_usage")

T = TypeVar("T", bound=BaseModel)


class GeminiChatConfigError(ValueError):
    """Raised when Gemini chat generation is used without a configured API key."""


class GeminiChatProvider(ChatProvider):
    def __init__(self, *, api_key: str, model: str) -> None:
        if not api_key:
            raise GeminiChatConfigError(
                "GEMINI_API_KEY is not configured — "
                "set it in .env before using Gemini chat generation."
            )
        self._model = model
        self._client = genai.Client(api_key=api_key)

    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        user_id: str | None = None,
    ) -> T:
        response = await self._client.aio.models.generate_content(
            model=self._model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                response_schema=response_model,
            ),
        )
        _log_usage(
            model=self._model, user_id=user_id, usage=getattr(response, "usage_metadata", None)
        )
        if not isinstance(response.parsed, response_model):
            raise ValueError(
                f"Gemini returned a response that did not match the expected schema "
                f"({response_model.__name__})."
            )
        return response.parsed


def _log_usage(*, model: str, user_id: str | None, usage: object) -> None:
    prompt_tokens = getattr(usage, "prompt_token_count", None)
    output_tokens = getattr(usage, "candidates_token_count", None)
    total_tokens = getattr(usage, "total_token_count", None)
    logger.info(
        "ai_usage endpoint=chat provider=gemini model=%s user_id=%s "
        "prompt_tokens=%s output_tokens=%s total_tokens=%s",
        model,
        user_id,
        prompt_tokens,
        output_tokens,
        total_tokens,
    )


_provider: ChatProvider | None = None


def get_chat_provider() -> ChatProvider:
    global _provider
    if _provider is None:
        settings = get_settings()
        _provider = GeminiChatProvider(
            api_key=settings.gemini_api_key, model=settings.gemini_chat_model
        )
    return _provider
