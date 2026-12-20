"""Provider-agnostic interface for turning text into embedding vectors.

RAG code (rag_service.py) depends only on this interface, never on a
specific AI vendor's SDK — so swapping providers (as happened once already,
OpenAI -> Gemini) touches one implementation module, not every call site.
"""

from abc import ABC, abstractmethod


class EmbeddingProvider(ABC):
    @abstractmethod
    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embeds chunk/document text for storage (retrieval corpus side)."""
        raise NotImplementedError

    @abstractmethod
    async def embed_query(self, text: str) -> list[float]:
        """Embeds a single user query for similarity search."""
        raise NotImplementedError
