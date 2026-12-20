"""Single source of truth for "which embedding provider/model/version is
active" (EMBEDDING-10/11 design reports) — a future ingestion or query call
site that genuinely needs the system-wide default (rather than Ollama
specifically) would obtain it through `get_active_embedding_config()`
rather than constructing one independently, so the two can never diverge.

⚠️ `get_active_embedding_config()`/`DEFAULT_PROVIDER_NAME` have NO
production caller at all (confirmed 2026-10-28, provider-hardening round)
— every actual production call site (ingestion, AI Tutor retrieval) uses
`get_ollama_retrieval_identity()` below instead, which is unaffected by
`DEFAULT_PROVIDER_NAME`. `DEFAULT_PROVIDER_NAME` is still `"openai"` (see
the note below for why it was intentionally left unchanged), so calling
`get_active_embedding_config()` constructs a REAL `OpenAIEmbeddingProvider`
requiring `OPENAI_API_KEY`. For any RAG/AI-Tutor embedding need, use
`get_ollama_retrieval_identity()`, never this function — it is not a safe
"just get me the default embedding provider" call.

NOT wired into `rag_service.py` or `ingestion_service.py` — creating this
module changed zero runtime behavior, and it still does. Hooking
ingestion/retrieval over to this module's `get_active_embedding_config()`
as the default (rather than each calling `get_ollama_retrieval_identity()`
directly, as they do today) is a separate, not-yet-approved future phase.

Default provider note: `DEFAULT_PROVIDER_NAME = "openai"` is kept
unchanged, rather than flipped to "ollama", specifically so this file's own
tests (`test_get_active_embedding_config_defaults_to_openai_matching_
current_rag_service` and others pinning `"openai"`) keep proving "this
module's mere existence changes nothing" — flipping the default would
require rewriting those pinning tests to prove the opposite claim, which is
a real RAG-cutover decision this round deliberately did not make (the fix
here is closing the *silent-fallback* risk at each actual call site, not
redeciding which provider is the system's nominal default). Since nothing
calls this function in production, the value of this constant has no
runtime effect today either way.

Lifecycle note: this module uses the same plain module-global singleton
pattern already established in `openai_embedding_provider.py`
(`_provider`/`get_embedding_provider()`) and `gemini_chat_provider.py`
(`_provider`/`get_chat_provider()`), rather than `functools.lru_cache` —
chosen for consistency with the existing codebase convention, and because
a bare global is trivial to reset between tests
(`embedding_config._active_config = None`), the same way one would reset
either of those two existing singletons. `get_active_embedding_config()`
takes NO arguments — this is deliberate: a parameterized "pick any
provider" function would let two callers end up with two independently
resolved configs that happen to differ, defeating the "single source of
truth" guarantee. Use `build_embedding_config_for(provider_name)` (public,
unmemoized) in tests that need to exercise a specific provider's
construction path directly.

Dimension note: `ActiveEmbeddingConfig.dimension` is never an
independently-declared value — it is always the exact
`EXPECTED_DIMENSIONS`/`OUTPUT_DIMENSIONS` constant already exported by the
corresponding provider module, so it cannot drift from what that
provider's own code enforces.
"""

import logging
from dataclasses import dataclass

from app.core.config import get_settings
from app.services.ai.embedding_provider import EmbeddingProvider
from app.services.ai.ollama_embedding_provider import (
    DEFAULT_MODEL as OLLAMA_DEFAULT_MODEL,
)
from app.services.ai.ollama_embedding_provider import (
    EXPECTED_DIMENSIONS as OLLAMA_EXPECTED_DIMENSIONS,
)
from app.services.ai.ollama_embedding_provider import OllamaEmbeddingProvider
from app.services.ai.openai_embedding_provider import (
    OUTPUT_DIMENSIONS as OPENAI_OUTPUT_DIMENSIONS,
)
from app.services.ai.openai_embedding_provider import OpenAIEmbeddingProvider

logger = logging.getLogger("tlearn.ai_usage")

DEFAULT_PROVIDER_NAME = "openai"

# Operator-managed version identifiers (Phase 4A.1 rationale: a mutable
# registry tag like Ollama's `:latest` must never be trusted as an
# immutable version on its own). These are hardcoded here, not read from
# any registry/API, and not yet persisted anywhere (ChunkEmbedding is not
# written by this module).
_EMBEDDING_VERSIONS = {
    "openai": "openai-text-embedding-3-small-default",
    "ollama": "ollama-mxbai-embed-large-v1",
}


class UnknownEmbeddingProviderError(ValueError):
    """Raised for a `provider_name` this module does not know how to
    build. Never silently falls back to a different provider."""


@dataclass(frozen=True)
class ActiveEmbeddingConfig:
    provider_name: str
    model: str
    embedding_version: str
    dimension: int
    provider: EmbeddingProvider


@dataclass(frozen=True)
class CacheIdentity:
    """The full identity of one stored embedding — content_hash alone is
    NEVER sufficient (see EMBEDDING-08/10: rag_service.py's current cache
    is global and provider-agnostic, keyed only on content_hash)."""

    content_hash: str
    provider_name: str
    model: str
    embedding_version: str


def cache_identity_for(content_hash: str, config: ActiveEmbeddingConfig) -> CacheIdentity:
    return CacheIdentity(
        content_hash=content_hash,
        provider_name=config.provider_name,
        model=config.model,
        embedding_version=config.embedding_version,
    )


def find_cached_embedding(
    candidates: list[tuple[CacheIdentity, list[float]]],
    identity: CacheIdentity,
) -> list[float] | None:
    """Pure, DB-free lookup: returns the vector whose identity matches
    `identity` on EVERY field (content_hash, provider, model, version), or
    None. Models what a future chunk_embeddings-backed cache query should
    filter by. Does not touch rag_service.py's real query in this phase."""
    for candidate_identity, vector in candidates:
        if candidate_identity == identity:
            return vector
    return None


def build_embedding_config_for(provider_name: str) -> ActiveEmbeddingConfig:
    """Constructs a fresh (unmemoized) config for an explicit provider
    name. Used directly by tests that need to exercise a specific
    provider's construction path; production code should prefer
    `get_active_embedding_config()` so there is only one resolved config
    in play at a time."""
    provider: EmbeddingProvider
    if provider_name == "openai":
        settings = get_settings()
        provider = OpenAIEmbeddingProvider(
            api_key=settings.openai_api_key, model=settings.openai_embedding_model
        )
        return ActiveEmbeddingConfig(
            provider_name="openai",
            model=settings.openai_embedding_model,
            embedding_version=_EMBEDDING_VERSIONS["openai"],
            dimension=OPENAI_OUTPUT_DIMENSIONS,
            provider=provider,
        )
    if provider_name == "ollama":
        provider = OllamaEmbeddingProvider()
        return ActiveEmbeddingConfig(
            provider_name="ollama",
            model=OLLAMA_DEFAULT_MODEL,
            embedding_version=_EMBEDDING_VERSIONS["ollama"],
            dimension=OLLAMA_EXPECTED_DIMENSIONS,
            provider=provider,
        )
    raise UnknownEmbeddingProviderError(f"Unknown embedding provider_name: {provider_name!r}")


_active_config: ActiveEmbeddingConfig | None = None


def get_active_embedding_config() -> ActiveEmbeddingConfig:
    """The ONLY function ingestion and query call sites should use (once
    wired in, in a future phase) to obtain the embedding provider —
    guarantees both sides always see the exact same
    ActiveEmbeddingConfig/provider instance. Takes no arguments on
    purpose; see module docstring."""
    global _active_config
    if _active_config is None:
        _active_config = build_embedding_config_for(DEFAULT_PROVIDER_NAME)
        # EMBEDDING-16: logged exactly once per process, right here in the
        # build branch -- never on the cached-return path below. Lets
        # tlearn-api and tlearn-worker logs be diffed to catch the two
        # processes resolving a different provider/model/version/dimension
        # (see EMBEDDING-14B: worker has no --watch, so a stale process can
        # silently keep an old resolution after a code change elsewhere).
        logger.info(
            "embedding_config_resolved provider=%s model=%s embedding_version=%s dimension=%s",
            _active_config.provider_name,
            _active_config.model,
            _active_config.embedding_version,
            _active_config.dimension,
        )
    return _active_config


_ollama_retrieval_identity: ActiveEmbeddingConfig | None = None


def get_ollama_retrieval_identity() -> ActiveEmbeddingConfig:
    """Memoized Ollama embedding identity, independent of
    `get_active_embedding_config()`'s `DEFAULT_PROVIDER_NAME` singleton
    (which stays "openai" and continues serving ingestion/other call
    sites, completely unaffected by this function). For callers that
    explicitly need the Ollama identity regardless of the system-wide
    default -- today, only the AI Tutor chat route (LOCAL-RAG-15A-2).

    Reuses `build_embedding_config_for("ollama")` for construction, so
    the cached config can never diverge from what that function would
    build directly -- this only adds a process-lifetime cache on top,
    the same side-effect profile as `get_active_embedding_config()`'s
    own cache."""
    global _ollama_retrieval_identity
    if _ollama_retrieval_identity is None:
        _ollama_retrieval_identity = build_embedding_config_for("ollama")
    return _ollama_retrieval_identity
