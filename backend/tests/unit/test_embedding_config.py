"""Unit tests for embedding_config.py — fully offline. No real Ollama,
OpenAI, PostgreSQL or Redis is ever touched; provider constructors are
exercised for real (they are cheap, pure-Python object construction with
no network I/O), but nothing here calls embed_query/embed_documents."""

import pytest

from app.services.ai import embedding_config as cfg_module
from app.services.ai.embedding_config import (
    ActiveEmbeddingConfig,
    CacheIdentity,
    UnknownEmbeddingProviderError,
    build_embedding_config_for,
    cache_identity_for,
    find_cached_embedding,
    get_active_embedding_config,
    get_ollama_retrieval_identity,
)
from app.services.ai.ollama_embedding_provider import (
    EXPECTED_DIMENSIONS as OLLAMA_EXPECTED_DIMENSIONS,
)
from app.services.ai.ollama_embedding_provider import OllamaEmbeddingProvider
from app.services.ai.openai_embedding_provider import (
    OUTPUT_DIMENSIONS as OPENAI_OUTPUT_DIMENSIONS,
)
from app.services.ai.openai_embedding_provider import (
    OpenAIEmbeddingConfigError,
    OpenAIEmbeddingProvider,
)


@pytest.fixture(autouse=True)
def _reset_singleton():
    """Mirrors how one would reset any of the existing
    `_provider`-style singletons in this codebase between tests."""
    cfg_module._active_config = None
    cfg_module._ollama_retrieval_identity = None
    yield
    cfg_module._active_config = None
    cfg_module._ollama_retrieval_identity = None


# --- provider selection ---------------------------------------------------------


def test_build_config_for_openai_selects_openai_provider(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.ai.embedding_config.get_settings",
        lambda: type("S", (), {"openai_api_key": "fake-key", "openai_embedding_model": "text-embedding-3-small"})(),
    )
    config = build_embedding_config_for("openai")
    assert config.provider_name == "openai"
    assert isinstance(config.provider, OpenAIEmbeddingProvider)


def test_build_config_for_ollama_selects_ollama_provider() -> None:
    config = build_embedding_config_for("ollama")
    assert config.provider_name == "ollama"
    assert isinstance(config.provider, OllamaEmbeddingProvider)


def test_unknown_provider_name_raises_clear_error_not_silent_default() -> None:
    with pytest.raises(UnknownEmbeddingProviderError, match="unknown-thing"):
        build_embedding_config_for("unknown-thing")


# --- model/version/dimension consistency with the provider ---------------------


def test_openai_config_dimension_matches_provider_module_constant(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.ai.embedding_config.get_settings",
        lambda: type("S", (), {"openai_api_key": "fake-key", "openai_embedding_model": "text-embedding-3-small"})(),
    )
    config = build_embedding_config_for("openai")
    assert config.dimension == OPENAI_OUTPUT_DIMENSIONS


def test_ollama_config_dimension_matches_provider_module_constant() -> None:
    config = build_embedding_config_for("ollama")
    assert config.dimension == OLLAMA_EXPECTED_DIMENSIONS


def test_ollama_config_has_non_latest_embedding_version() -> None:
    """Phase 4A.1 rationale: must never trust a mutable registry tag like
    ':latest' as the version identifier."""
    config = build_embedding_config_for("ollama")
    assert config.embedding_version != "latest"
    assert ":latest" not in config.embedding_version


# --- provider init errors propagate, no fallback --------------------------------


def test_openai_provider_init_error_propagates_unmodified(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.ai.embedding_config.get_settings",
        lambda: type("S", (), {"openai_api_key": "", "openai_embedding_model": "text-embedding-3-small"})(),
    )
    with pytest.raises(OpenAIEmbeddingConfigError):
        build_embedding_config_for("openai")


def test_provider_init_failure_never_falls_back_to_a_different_provider(monkeypatch) -> None:
    """If building the requested provider fails, the function must raise
    -- never silently construct and return a DIFFERENT provider instead."""
    openai_called = {"value": False}

    def _fake_openai_init(*args, **kwargs):
        openai_called["value"] = True
        raise AssertionError("OpenAI provider must never be constructed as a fallback")

    monkeypatch.setattr(
        "app.services.ai.embedding_config.OllamaEmbeddingProvider",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("Ollama unreachable")),
    )
    monkeypatch.setattr("app.services.ai.embedding_config.OpenAIEmbeddingProvider", _fake_openai_init)

    with pytest.raises(RuntimeError, match="Ollama unreachable"):
        build_embedding_config_for("ollama")

    assert openai_called["value"] is False


# --- single, consistent config across repeated calls ----------------------------


def test_get_active_embedding_config_returns_the_same_instance_every_call(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.ai.embedding_config.get_settings",
        lambda: type("S", (), {"openai_api_key": "fake-key", "openai_embedding_model": "text-embedding-3-small"})(),
    )
    first = get_active_embedding_config()
    second = get_active_embedding_config()
    assert first is second
    assert first.provider is second.provider


def test_get_active_embedding_config_defaults_to_openai_matching_current_rag_service(monkeypatch) -> None:
    """Creating this module must not silently change what provider is
    active today -- rag_service.py still imports openai_embedding_provider
    directly, unaffected by this module's existence."""
    monkeypatch.setattr(
        "app.services.ai.embedding_config.get_settings",
        lambda: type("S", (), {"openai_api_key": "fake-key", "openai_embedding_model": "text-embedding-3-small"})(),
    )
    config = get_active_embedding_config()
    assert config.provider_name == "openai"


# --- EMBEDDING-16: resolve-time logging -----------------------------------------


def test_first_resolve_logs_all_four_fields_and_no_secrets(monkeypatch, caplog) -> None:
    monkeypatch.setattr(
        "app.services.ai.embedding_config.get_settings",
        lambda: type("S", (), {"openai_api_key": "super-secret-fake-key-xyz", "openai_embedding_model": "text-embedding-3-small"})(),
    )
    with caplog.at_level("INFO", logger="tlearn.ai_usage"):
        config = get_active_embedding_config()

    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert "embedding_config_resolved" in message
    assert f"provider={config.provider_name}" in message
    assert f"model={config.model}" in message
    assert f"embedding_version={config.embedding_version}" in message
    assert f"dimension={config.dimension}" in message
    assert "super-secret-fake-key-xyz" not in message


def test_second_resolve_in_same_process_does_not_log_again(monkeypatch, caplog) -> None:
    monkeypatch.setattr(
        "app.services.ai.embedding_config.get_settings",
        lambda: type("S", (), {"openai_api_key": "fake-key", "openai_embedding_model": "text-embedding-3-small"})(),
    )
    with caplog.at_level("INFO", logger="tlearn.ai_usage"):
        get_active_embedding_config()
        get_active_embedding_config()
        get_active_embedding_config()

    assert len(caplog.records) == 1


def test_build_embedding_config_for_does_not_log_resolve_event(monkeypatch, caplog) -> None:
    """The public, unmemoized builder used directly by tests/future
    multi-provider call sites is NOT the "process resolve" event -- only
    get_active_embedding_config()'s first call is."""
    monkeypatch.setattr(
        "app.services.ai.embedding_config.get_settings",
        lambda: type("S", (), {"openai_api_key": "fake-key", "openai_embedding_model": "text-embedding-3-small"})(),
    )
    with caplog.at_level("INFO", logger="tlearn.ai_usage"):
        build_embedding_config_for("openai")

    assert not any("embedding_config_resolved" in r.getMessage() for r in caplog.records)


# --- LOCAL-RAG-15A-2: shared Ollama retrieval identity --------------------------


def test_get_ollama_retrieval_identity_returns_ollama_config() -> None:
    config = get_ollama_retrieval_identity()
    assert config.provider_name == "ollama"
    assert config.dimension == OLLAMA_EXPECTED_DIMENSIONS
    assert isinstance(config.provider, OllamaEmbeddingProvider)


def test_get_ollama_retrieval_identity_is_memoized() -> None:
    first = get_ollama_retrieval_identity()
    second = get_ollama_retrieval_identity()
    assert first is second
    assert first.provider is second.provider


def test_get_ollama_retrieval_identity_does_not_change_default_provider(monkeypatch) -> None:
    """The default singleton (get_active_embedding_config(), used by
    ingestion/other call sites) must stay on DEFAULT_PROVIDER_NAME
    regardless of whether get_ollama_retrieval_identity() was ever
    called in this process."""
    monkeypatch.setattr(
        "app.services.ai.embedding_config.get_settings",
        lambda: type(
            "S",
            (),
            {"openai_api_key": "fake-key", "openai_embedding_model": "text-embedding-3-small"},
        )(),
    )
    get_ollama_retrieval_identity()
    default_config = get_active_embedding_config()
    assert default_config.provider_name == "openai"


def test_get_ollama_retrieval_identity_matches_build_embedding_config_for_ollama() -> None:
    """Must never diverge from the canonical, unmemoized builder."""
    cached = get_ollama_retrieval_identity()
    fresh = build_embedding_config_for("ollama")
    assert cached.provider_name == fresh.provider_name
    assert cached.model == fresh.model
    assert cached.embedding_version == fresh.embedding_version
    assert cached.dimension == fresh.dimension


# --- cache identity ---------------------------------------------------------------


def _config(provider_name: str, model: str, version: str) -> ActiveEmbeddingConfig:
    return ActiveEmbeddingConfig(
        provider_name=provider_name, model=model, embedding_version=version,
        dimension=1024, provider=OllamaEmbeddingProvider(),
    )


def test_cache_identity_differs_when_provider_differs() -> None:
    a = cache_identity_for("hash1", _config("openai", "m", "v1"))
    b = cache_identity_for("hash1", _config("ollama", "m", "v1"))
    assert a != b


def test_cache_identity_differs_when_model_differs() -> None:
    a = cache_identity_for("hash1", _config("ollama", "model-a", "v1"))
    b = cache_identity_for("hash1", _config("ollama", "model-b", "v1"))
    assert a != b


def test_cache_identity_differs_when_embedding_version_differs() -> None:
    a = cache_identity_for("hash1", _config("ollama", "m", "v1"))
    b = cache_identity_for("hash1", _config("ollama", "m", "v2"))
    assert a != b


def test_cache_hit_only_when_identity_matches_on_every_field() -> None:
    target = cache_identity_for("hash1", _config("ollama", "mxbai-embed-large", "v1"))
    exact_match_vector = [0.1] * 1024
    candidates = [
        (cache_identity_for("hash1", _config("openai", "mxbai-embed-large", "v1")), [0.2] * 1536),
        (cache_identity_for("hash1", _config("ollama", "other-model", "v1")), [0.3] * 1024),
        (cache_identity_for("hash1", _config("ollama", "mxbai-embed-large", "v2")), [0.4] * 1024),
        (cache_identity_for("hash2", _config("ollama", "mxbai-embed-large", "v1")), [0.5] * 1024),
        (target, exact_match_vector),
    ]

    result = find_cached_embedding(candidates, target)

    assert result == exact_match_vector


def test_cache_miss_when_no_candidate_matches_full_identity() -> None:
    target = cache_identity_for("hash1", _config("ollama", "mxbai-embed-large", "v1"))
    candidates = [
        (cache_identity_for("hash1", _config("openai", "mxbai-embed-large", "v1")), [0.2] * 1536),
    ]

    result = find_cached_embedding(candidates, target)

    assert result is None


def test_cache_identity_is_a_plain_comparable_value_object() -> None:
    a = CacheIdentity(content_hash="h", provider_name="ollama", model="m", embedding_version="v1")
    b = CacheIdentity(content_hash="h", provider_name="ollama", model="m", embedding_version="v1")
    assert a == b
