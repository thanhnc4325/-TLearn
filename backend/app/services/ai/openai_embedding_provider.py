"""OpenAI implementation of EmbeddingProvider — RAG document/query embeddings.
Chat/RAG-answer generation is a separate concern (Phase 4 migration), still
on Gemini until then — see gemini_chat_provider.py.

Dimension note: text-embedding-3-small's default output dimension is 1536,
matching the existing pgvector column `vector(1536)` exactly (see
app/models/lesson.py::EMBEDDING_DIM) — no schema/migration change needed
for this provider swap. `dimensions` is still passed explicitly below so
the intent is documented and the value isn't silently dependent on
OpenAI's current default.

Normalization note: per OpenAI's docs, text-embedding-3-small/large outputs
are already unit-length — no manual normalization step is needed (unlike
the previous Gemini provider, which had to normalize itself).

Task-type note: unlike Gemini's embed_content (RETRIEVAL_DOCUMENT vs
RETRIEVAL_QUERY), OpenAI's embeddings API has no task-type parameter —
embed_documents and embed_query both call the same underlying endpoint.
"""

from openai import AsyncOpenAI

from app.core.config import get_settings
from app.services.ai.embedding_provider import EmbeddingProvider

OUTPUT_DIMENSIONS = 1536


class OpenAIEmbeddingConfigError(ValueError):
    """Raised when OpenAI embeddings are used without a configured API key."""


class OpenAIEmbeddingProvider(EmbeddingProvider):
    def __init__(self, *, api_key: str, model: str) -> None:
        if not api_key:
            raise OpenAIEmbeddingConfigError(
                "OPENAI_API_KEY is not configured — set it in .env before using OpenAI embeddings."
            )
        self._model = model
        self._client = AsyncOpenAI(api_key=api_key)

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._embed(texts)

    async def embed_query(self, text: str) -> list[float]:
        [vector] = await self._embed([text])
        return vector

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        response = await self._client.embeddings.create(
            model=self._model,
            input=texts,
            dimensions=OUTPUT_DIMENSIONS,
        )
        if not response.data:
            raise ValueError("OpenAI embeddings.create returned no embedding data.")
        return [item.embedding for item in response.data]


_provider: EmbeddingProvider | None = None


def get_embedding_provider() -> EmbeddingProvider:
    global _provider
    if _provider is None:
        settings = get_settings()
        _provider = OpenAIEmbeddingProvider(
            api_key=settings.openai_api_key, model=settings.openai_embedding_model
        )
    return _provider
