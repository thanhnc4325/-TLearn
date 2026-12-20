"""Chat-provider factory driven by an already-resolved, eligible model option (production program, Phase 1 slice 3).

The client only ever names an option id; `model_selection.resolve_option` turns it into `OptionFacts`; this factory turns those facts into the provider
that will talk to Ollama. Rules:
  * it re-checks eligibility itself (`assert_servable`) - it never builds a provider for an option that is not ACTIVE / verified;
  * the legacy production baseline returns the EXISTING `get_ollama_chat_provider()` singleton unchanged (same prompt path, same limiter, same behaviour);
  * any other eligible option gets its own `OllamaChatProvider` bound to that option's artifact tag, cached per factory instance by
    (base_url, artifact_ref, config_sha256) - a changed config hash gives a new provider; no module-level mutable state;
  * all providers share the cross-process Redis semaphore (same limiter name and budget), so quotas/concurrency stay global;
  * there is no fallback of any kind here: an ineligible option raises, a provider failure surfaces as OllamaChatError to the caller.
Constructing a provider performs no network call and loads no model.

Nothing in the application imports this module yet.
"""

from collections.abc import Callable
from typing import Any

from app.services.ai.chat_provider import ChatProvider
from app.services.ai.model_selection import Audience, OptionFacts, assert_servable
from app.services.ai.ollama_chat_provider import OllamaChatProvider, get_ollama_chat_provider


def _redis_limiter_from_settings() -> Any:
    from app.core.config import get_settings
    from app.core.rate_limit import get_redis
    from app.services.ai.redis_concurrency_limiter import RedisConcurrencyLimiter

    s = get_settings()
    return RedisConcurrencyLimiter(
        redis=get_redis(), name=s.ollama_redis_semaphore_name, max_concurrent=s.ollama_chat_max_concurrent, max_queued=s.ollama_chat_max_queued,
        max_queue_wait_seconds=s.ollama_chat_queue_wait_seconds, lease_seconds=s.ollama_semaphore_lease_seconds,
        renew_interval_seconds=s.ollama_semaphore_renew_interval_seconds, poll_interval_seconds=s.ollama_semaphore_poll_interval_seconds,
    )


class ProviderFactory:
    def __init__(
        self,
        *,
        base_url: str,
        baseline_tag: str,
        limiter_factory: Callable[[], Any] = _redis_limiter_from_settings,
        legacy_baseline_provider: Callable[[], ChatProvider] = get_ollama_chat_provider,
    ) -> None:
        self._base_url, self._baseline_tag = base_url, baseline_tag
        self._limiter_factory, self._legacy = limiter_factory, legacy_baseline_provider
        self._cache: dict[tuple[str, str, str], ChatProvider] = {}

    def for_option(self, facts: OptionFacts, audience: Audience) -> ChatProvider:
        assert_servable(facts, audience)
        if facts.is_baseline and facts.artifact_ref == self._baseline_tag:
            return self._legacy()
        if not facts.artifact_ref:
            raise ValueError("option has no artifact reference")
        key = (self._base_url, facts.artifact_ref, facts.config_sha256)
        provider = self._cache.get(key)
        if provider is None:
            provider = OllamaChatProvider(base_url=self._base_url, model=facts.artifact_ref, limiter=self._limiter_factory())
            self._cache[key] = provider
        return provider
