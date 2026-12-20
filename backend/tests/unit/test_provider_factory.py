"""Unit tests for the provider factory: no network, no Redis, no model load."""
import dataclasses

import pytest

from app.models.enums import AiModelOrigin, AiModelStatus
from app.services.ai.model_selection import Audience, OptionFacts, SelectionError
from app.services.ai.ollama_chat_provider import OllamaChatProvider
from app.services.ai.provider_factory import ProviderFactory

DIG = "a" * 64
BASE = OptionFacts("b", "Qwen3:8B", "v1", AiModelStatus.ACTIVE, AiModelOrigin.EXTERNAL_PULL, True, True, True, True, True, DIG, DIG, True, artifact_ref="qwen3:8b", config_sha256="1" * 64)
STUD = dataclasses.replace(BASE, option_id="s", display_name="Qwen3-1.7B", version_id="v2", origin=AiModelOrigin.TRAINING_OUTPUT, is_baseline=False, is_default=False,
                           artifact_ref="tlearn-student:1", config_sha256="2" * 64)
SENTINEL = object()


class FakeLimiter:
    pass


def make(**kw):
    limiters = []

    def lf():
        limiters.append(FakeLimiter())
        return limiters[-1]

    f = ProviderFactory(base_url="http://ollama.invalid:11434", baseline_tag="qwen3:8b", limiter_factory=lf, legacy_baseline_provider=lambda: SENTINEL, **kw)
    return f, limiters


def test_baseline_returns_the_existing_legacy_provider_unchanged():
    f, limiters = make()
    assert f.for_option(BASE, Audience.STUDENT) is SENTINEL and f.for_option(BASE, Audience.TEACHER) is SENTINEL
    assert limiters == []


def test_eligible_non_baseline_gets_its_own_provider_bound_to_its_tag_and_cached_by_config():
    f, limiters = make()
    p = f.for_option(STUD, Audience.STUDENT)
    assert isinstance(p, OllamaChatProvider) and p._model == "tlearn-student:1" and p._base_url == "http://ollama.invalid:11434"
    assert f.for_option(STUD, Audience.TEACHER) is p and len(limiters) == 1
    assert p._limiter is limiters[0], "the injected (shared Redis) limiter is used, not a private in-memory one"
    changed = dataclasses.replace(STUD, config_sha256="3" * 64)
    assert f.for_option(changed, Audience.STUDENT) is not p


def test_two_factories_do_not_share_mutable_state():
    a, _ = make()
    b, _ = make()
    assert a.for_option(STUD, Audience.STUDENT) is not b.for_option(STUD, Audience.STUDENT)


@pytest.mark.parametrize("kw,code", [
    ({"status": AiModelStatus.APPROVED}, "not_active"),
    ({"status": AiModelStatus.REGISTERED}, "not_active"),
    ({"is_training_checkpoint": True}, "training_output"),
    ({"installed_digest": "b" * 64}, "stale_digest"),
    ({"contract_valid": False}, "contract_mismatch"),
    ({"binding_active": False}, "binding_inactive"),
])
def test_ineligible_options_never_get_a_provider(kw, code):
    f, limiters = make()
    with pytest.raises(SelectionError) as e:
        f.for_option(dataclasses.replace(STUD, **kw), Audience.STUDENT)
    assert e.value.code == code and limiters == []


def test_baseline_with_a_changed_digest_is_refused_not_silently_served():
    f, _ = make()
    with pytest.raises(SelectionError) as e:
        f.for_option(dataclasses.replace(BASE, installed_digest="c" * 64), Audience.STUDENT)
    assert e.value.code == "stale_digest"


def test_no_fallback_or_other_vendor_in_the_module():
    import inspect

    import app.services.ai.provider_factory as m
    src = inspect.getsource(m).lower()
    assert "gemini" not in src
    assert "except" not in src, "no try/except fallback path in the factory"
    assert "openai" not in src and "genai" not in src
