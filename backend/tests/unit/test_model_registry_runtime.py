"""Unit tests for the pure parts of the registry runtime loader (no DB, no network)."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from app.models.enums import AiEvaluationStatus, AiModelOrigin, AiModelStatus
from app.services.ai.model_registry import runtime as rt
from app.services.ai.model_selection import Audience, SelectionError, build_options, resolve_option

DIG = "d" * 64


def row(option="speaking-qwen3-8b", ref="qwen3:8b", status=AiModelStatus.ACTIVE, origin=AiModelOrigin.EXTERNAL_PULL, baseline=True, default=True, active=True,
        students=True, teachers=True, digest=DIG, name="Qwen3:8B"):
    b = NS(public_option_id=option, active=active, is_default=default, selectable_by_students=students, selectable_by_teachers=teachers)
    v = NS(id=f"id-{option}", status=status, origin=origin, is_baseline=baseline, artifact_digest=digest, artifact_ref=ref, version_label="v1", config_sha256="c" * 64,
           evaluation_status=AiEvaluationStatus.PASSED)
    m = NS(display_name=name, key=ref.replace(":", "-"))
    return b, v, m


def test_mapping_carries_registry_identity_and_provider_digest():
    f = rt.facts_from_rows([row()], installed_digests={"qwen3:8b": DIG})[0]
    assert (f.option_id, f.artifact_ref, f.registered_digest, f.installed_digest, f.version_label, f.config_sha256) == ("speaking-qwen3-8b", "qwen3:8b", DIG, DIG, "v1", "c" * 64)
    assert f.contract_valid is True and f.is_training_checkpoint is False


def test_baseline_resolves_and_candidate_is_refused_end_to_end():
    rows = [row(), row(option="speaking-qwen3-1p7b", ref="tlearn-student:1", status=AiModelStatus.APPROVED, origin=AiModelOrigin.TRAINING_OUTPUT,
                       baseline=False, default=False, digest="e" * 64, name="Qwen3-1.7B")]
    facts = rt.facts_from_rows(rows, installed_digests={"qwen3:8b": DIG, "tlearn-student:1": "e" * 64})
    assert resolve_option(None, facts, Audience.STUDENT).artifact_ref == "qwen3:8b"
    with pytest.raises(SelectionError) as e:
        resolve_option("speaking-qwen3-1p7b", facts, Audience.TEACHER)
    assert e.value.code == "not_active"
    labels = [o.label for o in build_options(facts, Audience.STUDENT)]
    assert labels == ["Qwen3:8B (Khuyến nghị)"]          # Master 4.2 (M-D1): the approved-but-not-active candidate is not listed at all
    assert [o.label for o in build_options(facts, Audience.STUDENT, include_unavailable=True)] == ["Qwen3:8B (Khuyến nghị)", "Qwen3-1.7B (Đang phát triển)"]


def test_active_non_baseline_is_still_refused_until_a_serving_contract_checker_accepts_it():
    r = row(option="x", ref="tlearn-student:1", origin=AiModelOrigin.TRAINING_OUTPUT, baseline=False, default=False)
    facts = rt.facts_from_rows([row(), r], installed_digests={"qwen3:8b": DIG, "tlearn-student:1": DIG})
    with pytest.raises(SelectionError) as e:
        resolve_option("x", facts, Audience.STUDENT)
    assert e.value.code == "contract_mismatch"
    ok = rt.facts_from_rows([row(), r], installed_digests={"qwen3:8b": DIG, "tlearn-student:1": DIG}, contract_checker=lambda v: True)
    assert resolve_option("x", ok, Audience.STUDENT).option_id == "x"


def test_checkpoint_origin_is_never_servable_even_when_everything_else_is_green():
    r = row(option="ck", ref="ckpt-1", origin=AiModelOrigin.TRAINING_CHECKPOINT, baseline=False, default=False)
    facts = rt.facts_from_rows([row(), r], installed_digests={"qwen3:8b": DIG, "ckpt-1": DIG}, contract_checker=lambda v: True)
    with pytest.raises(SelectionError) as e:
        resolve_option("ck", facts, Audience.STUDENT)
    assert e.value.code == "training_output"


def test_missing_or_changed_provider_digest_makes_the_baseline_unrecommended():
    facts = rt.facts_from_rows([row()], installed_digests={"qwen3:8b": None})
    assert build_options(facts, Audience.STUDENT) == [] and build_options(facts, Audience.STUDENT, include_unavailable=True)[0].badge is None
    with pytest.raises(SelectionError) as e:
        resolve_option(None, facts, Audience.STUDENT)
    assert e.value.code == "no_default_model"
    stale = rt.facts_from_rows([row()], installed_digests={"qwen3:8b": "f" * 64})
    with pytest.raises(SelectionError):
        resolve_option("speaking-qwen3-8b", stale, Audience.STUDENT)


def test_two_active_defaults_are_ambiguous_and_refused():
    facts = rt.facts_from_rows([row(), row(option="other", ref="other:1")], installed_digests={"qwen3:8b": DIG, "other:1": DIG})
    with pytest.raises(SelectionError) as e:
        resolve_option(None, facts, Audience.STUDENT)
    assert e.value.code == "ambiguous_default"


def test_digest_probe_caches_per_tag_and_expires_and_does_not_cache_failures_for_long():
    calls, now = [], [0.0]

    async def fn(tag):
        calls.append(tag)
        return None if tag == "down" else "dig-" + tag

    probe = rt.DigestProbe(fn, ttl=30, failure_ttl=3, clock=lambda: now[0])

    async def go():
        assert await probe("a") == "dig-a" and await probe("a") == "dig-a"
        assert calls == ["a"]
        now[0] = 31
        await probe("a")
        assert calls == ["a", "a"]
        assert await probe("down") is None
        now[0] = 33
        await probe("down")
        assert calls.count("down") == 1
        now[0] = 35
        await probe("down")
        assert calls.count("down") == 2

    asyncio.run(go())


def test_module_has_no_write_statements():
    import inspect
    src = inspect.getsource(rt)
    assert not any(w in src for w in ("db.add(", "db.commit(", "db.delete(", ".flush(", "insert(", "update(", "delete("))
