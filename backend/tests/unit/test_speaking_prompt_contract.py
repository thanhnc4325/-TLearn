"""Pins the Speaking prompt/validator CONTRACT around the `compact_v2` introduction (no model, no GPU, no DB).

What must NOT change: the production prompt (`production_long`), the rubric maxima, the validator semantics, the server-side scoring, and
the fact that no production code path selects a trainer prompt profile. These tests describe CURRENT behaviour; they do not tighten or
loosen the production validator. Where the validator is deliberately permissive (0.5-step, repetition) the test says so."""
import hashlib
import importlib.util
import json
import re
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

import app.services.speaking.speaking_evaluation_service as svc
from app.services.speaking.speaking_evaluation_service import (
    OVERALL_MAX_SCORE,
    RUBRIC_MAX_SCORES,
    SpeakingEvaluationModelOutput,
    evaluate_speaking,
)

# frozen BEFORE compact_v2 was written (training/evidence/val_gate/compact_v1_goldens_pre_change.json + production module)
PRODUCTION_LONG_SHA256 = "5d18adb09ecfff7a73bc8e7ba07de8c6501232d9aa7f02380a7891d2c31e27a7"
COMPACT_V1_SYSTEM_SHA256 = "b9501a2064438a9d11f19581ae85dfa455af1123844d967320aeca27cfeae117"


def _load_prompt_module():
    for root in (Path("/training"), Path(__file__).resolve().parents[3] / "training"):
        p = root / "trainer" / "tlearn_trainer" / "prompt.py"
        if p.exists():
            spec = importlib.util.spec_from_file_location("tlearn_prompt_under_test", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    pytest.skip("trainer prompt.py not mounted in this environment")


def _item(category, score=10, max_score=None, **kw):
    return {"category": category, "score": score, "max_score": RUBRIC_MAX_SCORES[category] if max_score is None else max_score,
            "feedback": "f", **kw}


def _payload(**overrides):
    base = {
        "rubric_breakdown": [_item(c, s) for c, s in (("content", 30), ("grammar", 20), ("vocabulary", 16), ("fluency", 12))],
        "overall_feedback": "ok", "grammar_notes": ["g"], "vocabulary_notes": ["v"], "fluency_notes": ["f"],
        "corrected_version": "c", "strengths": ["s"], "suggestions": ["x"],
    }
    base.update(overrides)
    return base


def _validate(obj_or_text):
    text = obj_or_text if isinstance(obj_or_text, str) else json.dumps(obj_or_text)
    return SpeakingEvaluationModelOutput.model_validate_json(text)


# ---- constants and production prompt are untouched ---------------------------------------------------------------------
def test_rubric_maxima_are_the_approved_constants():
    assert RUBRIC_MAX_SCORES == {"content": 40, "grammar": 25, "vocabulary": 20, "fluency": 15}
    assert OVERALL_MAX_SCORE == 100 == sum(RUBRIC_MAX_SCORES.values())


def test_production_long_prompt_is_byte_identical():
    assert hashlib.sha256(svc.SYSTEM_PROMPT_TEMPLATE.encode("utf-8")).hexdigest() == PRODUCTION_LONG_SHA256


def test_production_prompt_states_the_maxima_through_the_constants():
    rendered = svc.SYSTEM_PROMPT_TEMPLATE.format(topic="T", confidence_hint="", transcript="X", overall_max=100,
                                                 content_max=40, grammar_max=25, vocabulary_max=20, fluency_max=15)
    for cat, mx in RUBRIC_MAX_SCORES.items():
        assert re.search(rf'"{cat}" \(tối đa {mx} điểm\)', rendered)


# ---- compact_v1 frozen, compact_v2 consistent with the backend constants -----------------------------------------------------
def test_compact_v1_text_is_byte_identical_and_still_the_default():
    prompt = _load_prompt_module()
    assert hashlib.sha256(prompt.SYSTEM.encode()).hexdigest() == COMPACT_V1_SYSTEM_SHA256 == prompt.SYSTEM_SHA256
    assert prompt.PROFILE == "compact_v1" and prompt.system_for("compact_v1") == prompt.SYSTEM


COMPACT_V2_SYSTEM_SHA256 = "9b4f1d2cc646149630530a5349f4c239e3c365fb802b87989963d21156095f3d"
# every required behaviour as a checkable item; a compact_v2 text is acceptable only if ALL are present
V2_REQUIRED = {
    "maxima_content_40": r"content 40", "maxima_grammar_25": r"grammar 25", "maxima_vocabulary_20": r"vocabulary 20", "maxima_fluency_15": r"fluency 15",
    "never_infer_or_swap": r"never infer or swap", "max_score_equals_category_max": r"max_score = its category maximum",
    "score_between_zero_and_max": r"score 0 to max", "half_point_steps": r"0\.5 steps", "return_only_json": r"Return ONLY the JSON",
    "existing_schema_exactly": r"exactly in the schema", "no_markdown_or_extra_text": r"No Markdown or other text", "avoid_repetition": r"never repeat",
    "concise_evidence_based": r"concise, evidence-based", "no_pronunciation_judgement": r"Never judge pronunciation, accent or intonation\.",
}


def test_compact_v2_states_every_maximum_and_every_required_rule():
    prompt = _load_prompt_module()
    assert prompt.RUBRIC_MAXIMA == RUBRIC_MAX_SCORES
    v2 = prompt.system_for("compact_v2")
    assert hashlib.sha256(v2.encode()).hexdigest() == COMPACT_V2_SYSTEM_SHA256 == prompt.SYSTEM_V2_SHA256
    missing = [k for k, rx in V2_REQUIRED.items() if not re.search(rx, v2)]
    assert missing == [], f"compact_v2 lost required instructions: {missing}"
    # no other number may be attached to a category (guards against a swapped constant)
    assert dict(re.findall(r"(content|grammar|vocabulary|fluency) (\d+)", v2)) == {c: str(m) for c, m in RUBRIC_MAX_SCORES.items()}
    assert v2.startswith("You are the TLearn English speaking examiner."), "identity sentence must be kept"
    assert v2 != prompt.SYSTEM and "Markdown" not in prompt.SYSTEM  # an independent profile, not an alias of compact_v1


def test_unknown_profile_is_rejected_not_defaulted():
    prompt = _load_prompt_module()
    with pytest.raises(ValueError):
        prompt.system_for("production_long")  # the production prompt is NOT a trainer profile
    with pytest.raises(ValueError):
        prompt.system_for("compact_v3")


def test_no_production_code_references_a_trainer_prompt_profile():
    app_root = Path(svc.__file__).resolve().parents[2]  # .../app
    hits = [str(p) for p in app_root.rglob("*.py") if re.search(r"compact_v[12]", p.read_text(encoding="utf-8", errors="ignore"))
            and p.name != "train_config.py"]
    assert hits == [], f"production code must not select a trainer prompt profile: {hits}"


def test_training_config_whitelist_and_serialisation_binding():
    """Approved D3: compact_v2 is trainable and bound to the serving-aligned serialisation; production_long is NOT a trainer profile."""
    cfg_path = Path(svc.__file__).resolve().parents[1] / "ai" / "training" / "train_config.py"
    src = cfg_path.read_text(encoding="utf-8")
    assert re.search(r'PROMPT_PROFILES = \("compact_v1", "compact_v2"\)', src)
    assert re.search(r'PROFILE_TARGET_SERIALIZATION = \{"compact_v1": "jsonb_order_v1", "compact_v2": "serving_sorted_v1"\}', src)
    assert "production_long" not in src.split("PROMPT_PROFILES = ")[1].splitlines()[0]
    prompt = _load_prompt_module()
    assert prompt.PROFILE_SERIALIZATION == {"compact_v1": "jsonb_order_v1", "compact_v2": "serving_sorted_v1"}


# ---- validator behaviour (CURRENT semantics, unchanged) ------------------------------------------------------------------
def test_correct_json_with_correct_maxima_passes():
    out = _validate(_payload())
    assert {i.category: i.max_score for i in out.rubric_breakdown} == RUBRIC_MAX_SCORES


@pytest.mark.parametrize("category,wrong", [("content", 20), ("grammar", 20), ("vocabulary", 15), ("fluency", 20)])
def test_wrong_maximum_for_each_category_is_rejected(category, wrong):
    items = [_item(c, 5, max_score=wrong if c == category else None) for c in RUBRIC_MAX_SCORES]
    with pytest.raises(ValidationError, match=f"'{category}' must have max_score={RUBRIC_MAX_SCORES[category]}"):
        _validate(_payload(rubric_breakdown=items))


def test_score_above_category_maximum_is_rejected():
    items = [_item(c, RUBRIC_MAX_SCORES[c] + (0.5 if c == "fluency" else 0)) for c in RUBRIC_MAX_SCORES]
    with pytest.raises(ValidationError, match="out of bounds"):
        _validate(_payload(rubric_breakdown=items))


def test_negative_score_is_rejected():
    items = [_item(c, -0.5 if c == "grammar" else 5) for c in RUBRIC_MAX_SCORES]
    with pytest.raises(ValidationError, match="out of bounds"):
        _validate(_payload(rubric_breakdown=items))


def test_score_increment_is_NOT_enforced_by_the_production_validator():
    """Characterisation: the 0.5-step rule is a prompt/training convention, not a validator rule. It is deliberately left as is
    (changing validator semantics is out of scope); the gate tooling checks the 0.5 step separately."""
    items = [_item(c, 12.3 if c == "content" else 5) for c in RUBRIC_MAX_SCORES]
    out = _validate(_payload(rubric_breakdown=items))
    assert out.rubric_breakdown[0].score == 12.3


def test_missing_required_field_is_rejected():
    p = _payload()
    del p["corrected_version"]
    with pytest.raises(ValidationError, match="corrected_version"):
        _validate(p)


@pytest.mark.parametrize("text", ["", "not json", "{", '{"rubric_breakdown": [', '```json\n{"a":1}\n```'])
def test_invalid_or_non_json_is_rejected(text):
    with pytest.raises(ValidationError):
        _validate(text)


def test_truncated_json_is_rejected():
    full = json.dumps(_payload())
    with pytest.raises(ValidationError, match="(?i)json"):
        _validate(full[: len(full) // 2])


def test_repetitive_text_that_is_valid_json_is_accepted_by_the_validator():
    """Characterisation: a degenerate-but-parseable answer ("but, but, but ...") is NOT caught by the validator; only truncation/loops that
    break the JSON are. Degeneracy detection lives in the evaluation tooling (val_gate_validate.py), not in production."""
    degenerate = ", ".join(["but"] * 400)
    out = _validate(_payload(overall_feedback=degenerate))
    assert out.overall_feedback.startswith("but, but")


def test_degenerate_output_cut_off_by_the_token_limit_is_rejected():
    raw = json.dumps(_payload(overall_feedback=", ".join(["but"] * 400)))
    with pytest.raises(ValidationError):
        _validate(raw[:-40])  # as produced when generation stops at the token limit mid-string


# ---- server-side scoring is unchanged and does no normalisation -----------------------------------------------------------------
@pytest.mark.asyncio
async def test_overall_score_is_still_the_plain_sum_and_total_is_100():
    result = _validate(_payload())
    provider = type("P", (), {"generate_structured": AsyncMock(return_value=result)})()
    ev = await evaluate_speaking(topic="t", transcript_text="x", low_confidence_words=[], user_id="u", chat_provider=provider, charge_quota=False)
    assert ev.overall_score == 30 + 20 + 16 + 12 and ev.max_score == 100


def test_no_max_score_normalisation_exists_in_the_service():
    src = Path(svc.__file__).read_text(encoding="utf-8")
    assert not re.search(r"normali[sz]e", src, re.I), "server-side max_score normalisation must not be introduced"
    assert src.count("self.max_score != expected_max") == 1


# ---- target serialisation: training must emit the key order that schema-constrained SERVING emits ---------------------------------------
def _evidence(*parts):
    for root in (Path("/training"), Path(__file__).resolve().parents[3] / "training"):
        p = root.joinpath(*parts)
        if p.exists():
            return p
    return None


def _sample_target():
    return _payload(overall_feedback="ok")


def _legacy_jsonb_like(obj):
    """A different (jsonb-like: shorter key first) insertion order, to prove the canonical output does not depend on input order."""
    if isinstance(obj, dict):
        return {k: _legacy_jsonb_like(obj[k]) for k in sorted(obj, key=lambda k: (len(k), k))}
    if isinstance(obj, list):
        return [_legacy_jsonb_like(v) for v in obj]
    return obj


def test_canonical_key_order_is_derived_from_the_production_schema():
    prompt = _load_prompt_module()
    schema = SpeakingEvaluationModelOutput.model_json_schema()
    top = list(schema["properties"])
    item = list(schema["$defs"]["SpeakingRubricItem"]["properties"])
    out = json.loads(prompt.target_text({"target": _sample_target()}, prompt.SERVING_SERIALIZATION))
    # same key SET as the production schema (nothing dropped or invented), at both levels ...
    assert set(out) == set(top)
    assert all(set(i) == set(item) for i in out["rubric_breakdown"])
    # ... and ORDER = what constrained decoding emits (ascending), NOT the schema's declared order
    assert list(out) == sorted(top) != top
    assert all(list(i) == sorted(item) for i in out["rubric_breakdown"])
    assert [list(i)[2:] for i in out["rubric_breakdown"]][0] == ["max_score", "score"], "max_score must precede score, as in serving"


def test_canonical_serialisation_is_deterministic_and_input_order_independent():
    prompt = _load_prompt_module()
    t = _sample_target()
    a = prompt.target_text({"target": t}, prompt.SERVING_SERIALIZATION)
    assert a == prompt.target_text({"target": t}, prompt.SERVING_SERIALIZATION)
    assert a == prompt.target_text({"target": _legacy_jsonb_like(t)}, prompt.SERVING_SERIALIZATION)
    assert a.encode() == a.encode("utf-8") and "\n" not in a and a.count('": ') > 10  # json.dumps default separators, one line


def test_canonical_serialisation_preserves_every_value_and_array_order():
    prompt = _load_prompt_module()
    t = _payload(rubric_breakdown=[_item(c, s) for c, s in (("fluency", 12), ("content", 31), ("vocabulary", 16.5), ("grammar", 20))])  # non-default category order
    text = prompt.target_text({"target": t}, prompt.SERVING_SERIALIZATION)
    assert json.loads(text) == t, "serialisation must be semantically lossless"
    assert [i["category"] for i in json.loads(text)["rubric_breakdown"]] == ["fluency", "content", "vocabulary", "grammar"], "array order is semantic"
    assert _validate(text).rubric_breakdown[2].score == 16.5, "the production validator accepts the canonical text"


def test_legacy_serialisation_is_unchanged_and_default():
    prompt = _load_prompt_module()
    t = _legacy_jsonb_like(_sample_target())
    assert prompt.target_text({"target": t}) == json.dumps(t, ensure_ascii=False) == prompt.target_text({"target": t}, prompt.LEGACY_SERIALIZATION)
    assert prompt.serialization_for("compact_v1") == prompt.LEGACY_SERIALIZATION and prompt.serialization_for("compact_v2") == prompt.SERVING_SERIALIZATION
    with pytest.raises(ValueError):
        prompt.target_text({"target": t}, "alphabetical")


def test_recorded_serving_outputs_use_exactly_the_canonical_key_order():
    """Evidence-based: 32 parseable responses from TWO different models (the untrained feasibility model and the first student), all produced by
    schema-constrained decoding, have the canonical key order at both levels. (Whitespace is model-chosen and is not asserted.)"""
    prompt = _load_prompt_module()
    ev = _evidence("evidence")
    if ev is None:
        pytest.skip("evidence directory not mounted")
    files = sorted((ev / "contract").glob("response_*.json")) + sorted((ev / "val_gate" / "compact_v1_student_run1").glob("resp_*.json"))
    seen = 0
    for f in files:
        try:
            obj = json.loads(json.loads(f.read_text(encoding="utf-8"))["message"]["content"])
        except Exception:  # noqa: BLE001  (truncated / invalid outputs are not evidence of ordering)
            continue
        canon = json.loads(prompt.target_text({"target": obj}, prompt.SERVING_SERIALIZATION))
        assert list(obj) == list(canon), f.name
        assert [list(i) for i in obj["rubric_breakdown"]] == [list(i) for i in canon["rubric_breakdown"]], f.name
        seen += 1
    assert seen >= 30, f"expected >= 30 parseable recorded responses, found {seen}"
