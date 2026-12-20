"""Ollama implementation of EmbeddingProvider — local embedding via
mxbai-embed-large, served by Ollama's HTTP API.

Standalone in this phase: nothing in rag_service.py or any other
get_embedding_provider() call site imports or uses this module yet. Cutover
is a separate, explicitly-approved future phase (see Phase 2 migration plan).

Dimension note: mxbai-embed-large outputs 1024-dim vectors (confirmed via
real Ollama API calls against the running model, Phase 1B/1C of the Ollama
evaluation) — NOT 1536. This is INCOMPATIBLE with the existing
`slide_chunks.embedding vector(1536)` column as-is. This file does not
read, write, or otherwise touch that column or any database state.

Prefix note (confirmed via mixedbread-ai/mxbai-embed-large-v1's model card
on Hugging Face, and via `ollama show mxbai-embed-large --template` which
printed `TEMPLATE {{ .Prompt }}` — i.e. Ollama does NOT auto-apply any
instruction prefix on its own): documents are embedded with no prefix;
queries get exactly one QUERY_PREFIX prepended.

Endpoint note: uses `/api/embeddings` (singular `prompt` string), the same
endpoint already exercised manually in the Phase 1B/1C evaluation scripts.
Ollama's newer `/api/embed` endpoint supports batched `input` lists, but
that endpoint's behavior was never verified against this model in this
project, so `embed_documents` calls `/api/embeddings` once per text instead
of assuming the batched endpoint behaves identically.

Token-limit note: Ollama reports `num_ctx 512` for this model (verified via
`ollama show`). The 512-token check done in Phase 1C used tiktoken's
cl100k_base encoding as an ESTIMATE ONLY — NOT mxbai-embed-large's real
WordPiece/BERT tokenizer — so no claim is made here that input is verified
under the real limit. This provider does NOT truncate or rechunk input; an
over-limit input is left to whatever Ollama itself does with it (truncate
internally, degrade quality, or error) and is not specially handled here.
A real tokenizer-based guard is deferred to a future phase.

Vector validation note (EMBEDDING-09): every element of a returned vector
is checked with `math.isfinite()` — NaN, +inf, -inf, and any non-numeric
element are rejected outright, never substituted or silently dropped.

Known limitation, NOT fixed here (EMBEDDING-08/09): on an HTTP error this
provider only reports `response.status_code` in the raised message — it
does not parse Ollama's JSON error body to distinguish "model not pulled"
from "server unreachable for another reason." No verified fixture of
Ollama's real error body for a missing model exists in this project yet,
so no such parsing is implemented here rather than guessing its shape.
"""

import logging
import math
import time

import httpx

from app.services.ai import gpu_guard
from app.services.ai.embedding_provider import EmbeddingProvider

logger = logging.getLogger("tlearn.ai_usage")

DEFAULT_BASE_URL = "http://host.docker.internal:11434"
DEFAULT_MODEL = "mxbai-embed-large"
# Master 4.1.1 (cold start): a per-ATTEMPT timeout that covers a cold load of the embedding model (measured 15-19 s from disk, more when the model file is not in the OS cache) with margin,
# and ONE bounded retry that is taken only after a TIMEOUT (see `_embed_one`). Connection errors, HTTP errors and malformed answers are never retried: they are not cold-start symptoms.
DEFAULT_TIMEOUT_SECONDS = 45.0
DEFAULT_MAX_ATTEMPTS = 2
EXPECTED_DIMENSIONS = 1024
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class OllamaEmbeddingError(RuntimeError):
    """Raised for any Ollama embedding failure: HTTP error, connection
    error, timeout, invalid JSON, or a malformed/wrong-dimension response.
    Never caught internally to fabricate or fall back to a substitute
    vector, and never triggers a fallback to another provider."""


class OllamaEmbeddingTimeout(OllamaEmbeddingError):
    """The embedding request did not answer within the per-attempt timeout (typically a model that is still loading). A subclass, so every existing
    `except OllamaEmbeddingError` keeps working; it is the ONLY failure `_embed_one` retries."""


class OllamaEmbeddingProvider(EmbeddingProvider):
    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_MODEL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout
        self._max_attempts = max(1, int(max_attempts))

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return [await self._embed_one(text) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        return await self._embed_one(QUERY_PREFIX + text)

    async def _embed_one(self, prompt: str) -> list[float]:
        """One embedding, with at most `max_attempts` attempts and ONLY after a timeout. Idempotent by nature (an embedding has no side effect); a successful first attempt makes exactly one call."""
        for attempt in range(1, self._max_attempts + 1):
            try:
                await gpu_guard.check_before_request()      # same GPU as the chat model: same limits
                return await self._embed_attempt(prompt)
            except gpu_guard.GpuPaused as exc:
                raise OllamaEmbeddingError("AI paused to protect the GPU") from exc
            except OllamaEmbeddingTimeout:
                if attempt >= self._max_attempts:
                    raise
                logger.warning(
                    "ollama_embedding retry model=%s attempt=%d/%d reason=timeout (the model may still be loading)",
                    self._model, attempt + 1, self._max_attempts,
                )
        raise AssertionError("unreachable")  # pragma: no cover

    async def _embed_attempt(self, prompt: str) -> list[float]:
        # LOCAL-RAG-15C-8C: `total_start` brackets this whole method;
        # `http_wait_seconds` (below) brackets only the `client.post()` call
        # itself -- deliberately NOT called "inference time", since it still
        # includes network transit and whatever Ollama does before replying
        # (which may include model loading), none of which this process can
        # separate out from actual generation time.
        total_start = time.monotonic()
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            http_start = time.monotonic()
            try:
                response = await gpu_guard.guarded(client.post(
                    f"{self._base_url}/api/embeddings",
                    json={"model": self._model, "prompt": prompt},
                ))
            except httpx.TimeoutException as exc:
                elapsed = time.monotonic() - total_start
                logger.warning(
                    "ollama_embedding timeout model=%s base_url=%s timeout=%s elapsed_seconds=%.3f",
                    self._model, self._base_url, self._timeout, elapsed,
                )
                raise OllamaEmbeddingTimeout(
                    f"Ollama embedding request timed out after {self._timeout}s"
                ) from exc
            except httpx.ConnectError as exc:
                elapsed = time.monotonic() - total_start
                logger.warning(
                    "ollama_embedding connect_error model=%s base_url=%s elapsed_seconds=%.3f",
                    self._model, self._base_url, elapsed,
                )
                raise OllamaEmbeddingError(
                    f"Could not connect to Ollama at {self._base_url}"
                ) from exc
            except httpx.HTTPError as exc:
                elapsed = time.monotonic() - total_start
                logger.warning(
                    "ollama_embedding http_error model=%s base_url=%s error=%s "
                    "elapsed_seconds=%.3f",
                    self._model, self._base_url, type(exc).__name__, elapsed,
                )
                raise OllamaEmbeddingError(f"Ollama embedding request failed: {exc}") from exc
            http_wait_seconds = time.monotonic() - http_start

        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            logger.warning(
                "ollama_embedding bad_status model=%s status=%s",
                self._model, response.status_code,
            )
            raise OllamaEmbeddingError(
                f"Ollama returned HTTP {response.status_code} for model {self._model!r}"
            ) from exc

        try:
            body = response.json()
        except ValueError as exc:
            raise OllamaEmbeddingError("Ollama response was not valid JSON") from exc

        if not isinstance(body, dict):
            raise OllamaEmbeddingError("Ollama response was not a JSON object")
        if "embedding" not in body:
            raise OllamaEmbeddingError("Ollama response is missing the 'embedding' field")

        vector = body["embedding"]
        if not isinstance(vector, list) or not vector:
            raise OllamaEmbeddingError("Ollama response 'embedding' field is empty or not a list")

        if len(vector) != EXPECTED_DIMENSIONS:
            raise OllamaEmbeddingError(
                f"Ollama returned a {len(vector)}-dim vector for model {self._model!r}, "
                f"expected {EXPECTED_DIMENSIONS}. Not truncating or padding."
            )

        for value in vector:
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise OllamaEmbeddingError(
                    "Ollama returned a vector containing a non-finite or non-numeric "
                    "element (NaN, +inf, -inf, or an invalid value). Not substituting "
                    "or discarding individual values."
                )

        total_seconds = time.monotonic() - total_start
        logger.info(
            "ollama_embedding_timing model=%s base_url=%s http_wait_seconds=%.3f "
            "total_seconds=%.3f",
            self._model, self._base_url, http_wait_seconds, total_seconds,
        )
        return vector


def get_ollama_embedding_provider() -> EmbeddingProvider:
    """Standalone factory with hardcoded defaults — NOT registered as the
    app's get_embedding_provider() and not read from app.core.config.
    Config-driven base_url/model/timeout and wiring into rag_service.py are
    deferred to the (separately approved) phase that cuts RAG over to this
    provider."""
    return OllamaEmbeddingProvider()
