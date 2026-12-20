"""Provider-agnostic interface for structured LLM generation.

Business logic (chat_service.py, and future grading/analytics services) depends
only on this interface, never on a specific AI vendor's SDK — mirrors
embedding_provider.py's role for embeddings.
"""

from abc import ABC, abstractmethod
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class ChatProvider(ABC):
    @abstractmethod
    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        user_id: str | None = None,
    ) -> T:
        """Generates a response constrained to `response_model`'s JSON schema.
        `user_id` is optional and used only for usage/cost logging."""
        raise NotImplementedError
