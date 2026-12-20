"""Provider-agnostic interface for text-to-speech (AI Speaking Partner,
Phase 3) — mirrors `ChatProvider`/`EmbeddingProvider`'s role exactly: the
rest of the Speaking Partner code depends only on this interface, never on
a specific TTS engine, so swapping engines later (a real possibility — see
AI_CENTER_IMPLEMENTATION_PLAN.md §4.1's license trade-off discussion)
touches one implementation module, not every call site."""

from abc import ABC, abstractmethod


class TtsError(RuntimeError):
    """Raised for any TTS failure (engine not found, synthesis failed,
    empty output) — one clear error type for callers to catch, never a
    raw subprocess/OS exception. Callers (process_turn()) must treat a
    TtsError as non-fatal to the turn itself: the AI's text reply is still
    valuable without audio (see conversation_service.py)."""


class TtsProvider(ABC):
    @abstractmethod
    async def synthesize(self, text: str) -> bytes:
        """Returns WAV audio bytes for `text`. Raises `TtsError` on any
        failure -- never returns empty/silent bytes as if it were a
        successful synthesis."""
        raise NotImplementedError
