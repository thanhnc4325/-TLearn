"""SMS-PRE-2 foundations: rubric validation, eval-config fingerprint, metrics, gate engine,
and the E-6 quota bypass. Expected values are small hand-computed cases (no model, no data)."""

import math
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services.evaluation import eval_config, metrics, rubric
from app.services.evaluation.metrics import MetricError
from app.services.speaking import speaking_evaluation_service as ses

# --- rubric ---------------------------------------------------------------------------


def test_rubric_weights_come_from_production_and_sum_to_100() -> None:
    assert dict(ses.RUBRIC_MAX_SCORES) == {"content": 40, "grammar": 25, "vocabulary": 20, "fluency": 15}
    assert sum(ses.RUBRIC_MAX_SCORES.values()) == ses.OVERALL_MAX_SCORE == 100
    assert rubric.RUBRIC_VERSION == "speaking_eval_v1"


def test_validate_scores_accepts_half_steps_and_sums() -> None:
    assert rubric.validate_scores({"content": 30.5, "grammar": 20, "vocabulary": 15.5, "fluency": 10}) == 76.0
    assert rubric.with_overall({"content": 40, "grammar": 25, "vocabulary": 20, "fluency": 15})["overall"] == 100


@pytest.mark.parametrize(
    "bad",
    [
        {"content": 30, "grammar": 20, "vocabulary": 15},  # missing dimension
        {"content": 30, "grammar": 20, "vocabulary": 15, "fluency": 10, "pronunciation": 5},  # extra
        {"content": 41, "grammar": 20, "vocabulary": 15, "fluency": 10},  # over max
        {"content": -1, "grammar": 20, "vocabulary": 15, "fluency": 10},  # negative
        {"content": 30.3, "grammar": 20, "vocabulary": 15, "fluency": 10},  # not a 0.5 step
        {"content": float("nan"), "grammar": 20, "vocabulary": 15, "fluency": 10},
        {"content": True, "grammar": 20, "vocabulary": 15, "fluency": 10},
        {"content": "30", "grammar": 20, "vocabulary": 15, "fluency": 10},
    ],
)
def test_validate_scores_rejects_bad_input(bad) -> None:
    with pytest.raises(rubric.RubricError):
        rubric.validate_scores(bad)


def test_pronunciation_is_not_a_scored_dimension() -> None:
    assert "pronunciation" not in rubric.DIMENSIONS


# --- eval config ------------------------------------------------------------------------


def test_eval_config_is_deterministic_and_pins_production_defaults() -> None:
    a = eval_config.build_eval_config()
    b = eval_config.build_eval_config()
    assert eval_config.eval_config_sha256(a) == eval_config.eval_config_sha256(b)
    assert a["generation_params"] == {"think": False}
    assert a["rubric_max_scores"] == {"content": 40, "fluency": 15, "grammar": 25, "vocabulary": 20}


def test_eval_config_changes_when_prompt_or_params_change(monkeypatch) -> None:
    base = eval_config.eval_config_sha256(eval_config.build_eval_config())
    assert base != eval_config.eval_config_sha256(
        eval_config.build_eval_config(generation_params={"temperature": 0.0, "seed": 7})
    )
    assert base != eval_config.eval_config_sha256(eval_config.build_eval_config(repeats=3))
    monkeypatch.setattr(ses, "SYSTEM_PROMPT_TEMPLATE", ses.SYSTEM_PROMPT_TEMPLATE + " ")
    assert base != eval_config.eval_config_sha256(eval_config.build_eval_config())


def test_eval_config_rejects_unknown_generation_params() -> None:
    with pytest.raises(ValueError):
        eval_config.build_eval_config(generation_params={"api_key": "x"})
    with pytest.raises(ValueError):
        eval_config.build_eval_config(repeats=0)


# --- metrics (hand-computed) ------------------------------------------------------------


def test_mae_bias_and_sample_matching() -> None:
    model = {"a": 1, "b": 2, "c": 3, "only_model": 9}
    ref = {"a": 1, "b": 2, "c": 5, "only_ref": 0}
    assert metrics.mae(model, ref) == {"mae": pytest.approx(2 / 3), "n": 3}
    assert metrics.bias(model, ref)["bias"] == pytest.approx(-2 / 3)
    with pytest.raises(MetricError):
        metrics.mae({"x": 1}, {"y": 1})


def test_correlations_known_values_and_undefined_cases() -> None:
    assert metrics.pearson([1, 2, 3], [2, 4, 6]) == pytest.approx(1.0)
    assert metrics.pearson([1, 2, 3], [3, 2, 1]) == pytest.approx(-1.0)
    assert metrics.pearson([1, 1, 1], [1, 2, 3]) is None  # zero variance -> undefined, not 0
    assert metrics.pearson([1], [1]) is None
    assert metrics.spearman([1, 2, 3, 4], [1, 4, 9, 16]) == pytest.approx(1.0)  # monotone
    assert metrics.spearman([1, 2, 2, 3], [1, 2, 2, 3]) == pytest.approx(1.0)  # ties handled
    with pytest.raises(MetricError):
        metrics.pearson([1, 2], [1])


def test_concordance_penalises_constant_offset_unlike_pearson() -> None:
    x = [1.0, 2.0, 3.0, 4.0]
    shifted = [v + 2 for v in x]
    assert metrics.pearson(x, shifted) == pytest.approx(1.0)
    assert metrics.concordance(x, x) == pytest.approx(1.0)
    assert metrics.concordance(x, shifted) < 0.5


def test_within_tolerance_rate() -> None:
    r = metrics.within_tolerance_rate({"a": 10, "b": 12, "c": 20}, {"a": 10, "b": 10, "c": 10}, tau=2)
    assert r["rate"] == pytest.approx(2 / 3) and r["n"] == 3


def test_compare_all_dimensions_reports_each_dimension_and_overall() -> None:
    model = {"s1": {"content": 30, "grammar": 20, "overall": 50}, "s2": {"content": 20, "grammar": 10, "overall": 30}}
    ref = {"s1": {"content": 32, "grammar": 20, "overall": 52}, "s2": {"content": 20, "grammar": 14, "overall": 34}}
    rep = metrics.compare_all_dimensions(model, ref, ["content", "grammar"], tau={"content": 2})
    assert set(rep) == {"content", "grammar", "overall"}
    assert rep["content"]["mae"] == pytest.approx(1.0) and rep["content"]["within_tau_rate"] == 1.0
    assert rep["grammar"]["mae"] == pytest.approx(2.0) and "within_tau_rate" not in rep["grammar"]


def test_suggest_tolerance_is_evidence_not_a_threshold() -> None:
    a = {"s1": {"content": 30, "overall": 60}, "s2": {"content": 20, "overall": 50}, "s3": {"content": 25, "overall": 55}}
    b = {"s1": {"content": 31, "overall": 62}, "s2": {"content": 20, "overall": 53}, "s3": {"content": 28, "overall": 55}}
    s = metrics.suggest_tolerance(a, b, ["content"])
    assert s["content"]["median_abs_diff"] == pytest.approx(1.0) and s["content"]["max_abs_diff"] == 3
    assert set(s["content"]) == {"n", "median_abs_diff", "p75_abs_diff", "p90_abs_diff", "max_abs_diff"}


def test_stability() -> None:
    out = metrics.stability({"a": [10, 10, 10], "b": [10, 14], "c": [5]}, tau=2)
    assert out["samples_used"] == 2 and out["samples_excluded"] == 1
    assert out["max_range"] == 4 and out["share_range_over_tau"] == pytest.approx(0.5)
    assert out["max_std"] == pytest.approx(2.0)  # population std of [10, 14]
    with pytest.raises(MetricError):
        metrics.stability({"a": [1]})


def test_latency_percentiles_interpolate() -> None:
    s = metrics.latency_summary([100, 200, 300, 400, 500])
    assert s["p50_ms"] == 300 and s["max_ms"] == 500 and s["p95_ms"] == pytest.approx(480)


def test_error_rate_and_distribution() -> None:
    e = metrics.error_rate(10, {"timeout": 1, "invalid_schema": 2})
    assert e["error_rate"] == pytest.approx(0.3) and e["by_type"]["timeout"] == 1
    d = metrics.score_distribution([0, 5, 9.9, 10], 10, bins=10)
    assert d["bin_counts"][0] == 1 and d["bin_counts"][5] == 1 and d["bin_counts"][9] == 2
    with pytest.raises(MetricError):
        metrics.error_rate(0, {})


def test_paired_bootstrap_is_seeded_and_contains_mean() -> None:
    diffs = [0.5, -0.5, 1.0, 0.0, 0.25, -0.25, 0.75, 0.1]
    a = metrics.paired_bootstrap_ci(diffs, seed=1)
    assert a == metrics.paired_bootstrap_ci(diffs, seed=1)  # reproducible
    assert a["ci_low"] <= a["mean"] <= a["ci_high"]
    with pytest.raises(MetricError):
        metrics.paired_bootstrap_ci([1.0])


# --- gate engine -----------------------------------------------------------------------------

POLICY = {"min_samples": 60, "max_error_rate": 0.05, "max_mae_delta_vs_baseline": {"overall": 1.0}}
GOOD = {"n_samples": 60, "error_rate": 0.0, "mae_delta_ci": {"overall": {"mean": 0.0, "ci_low": -0.5, "ci_high": 0.4}}}


def test_gate_never_defaults_thresholds() -> None:
    with pytest.raises(MetricError):
        metrics.evaluate_gate({}, GOOD)
    with pytest.raises(MetricError):
        metrics.evaluate_gate({"min_samples": 60}, GOOD)


def test_gate_pass_fail_inconclusive() -> None:
    assert metrics.evaluate_gate(POLICY, GOOD)["verdict"] == "pass"
    few = {**GOOD, "n_samples": 59}
    assert metrics.evaluate_gate(POLICY, few)["verdict"] == "inconclusive"
    errors = {**GOOD, "error_rate": 0.2}
    assert metrics.evaluate_gate(POLICY, errors)["verdict"] == "fail"
    worse = {**GOOD, "mae_delta_ci": {"overall": {"mean": 2.0, "ci_low": 1.5, "ci_high": 2.5}}}
    assert metrics.evaluate_gate(POLICY, worse)["verdict"] == "fail"
    straddle = {**GOOD, "mae_delta_ci": {"overall": {"mean": 0.9, "ci_low": 0.2, "ci_high": 1.6}}}
    assert metrics.evaluate_gate(POLICY, straddle)["verdict"] == "inconclusive"
    assert metrics.evaluate_gate(POLICY, {**GOOD, "mae_delta_ci": {}})["verdict"] == "inconclusive"


def test_gate_fail_beats_inconclusive_and_optional_checks() -> None:
    both = {**GOOD, "n_samples": 5, "error_rate": 0.5}
    assert metrics.evaluate_gate(POLICY, both)["verdict"] == "fail"
    pol = {**POLICY, "max_latency_p95_ms": 30000, "max_overlap_with_training": 0}
    assert metrics.evaluate_gate(pol, GOOD)["verdict"] == "inconclusive"  # latency/overlap not measured
    ok = {**GOOD, "latency_p95_ms": 1000, "training_overlap": 0}
    assert metrics.evaluate_gate(pol, ok)["verdict"] == "pass"
    assert metrics.evaluate_gate(pol, {**ok, "training_overlap": 3})["verdict"] == "fail"
    assert metrics.evaluate_gate(pol, {**ok, "latency_p95_ms": 99999})["verdict"] == "fail"


# --- E-6: internal runs do not consume student quota ---------------------------------------------


def _provider():
    from app.services.speaking.speaking_evaluation_service import SpeakingEvaluationModelOutput  # noqa: F401

    items = [
        {"category": c, "score": s, "max_score": m, "feedback": "x"}
        for c, s, m in [("content", 30, 40), ("grammar", 20, 25), ("vocabulary", 15, 20), ("fluency", 10, 15)]
    ]
    out = ses.SpeakingEvaluationModelOutput(
        rubric_breakdown=items, overall_feedback="ok", grammar_notes=[], vocabulary_notes=[],
        fluency_notes=[], corrected_version="x", strengths=[], suggestions=[],
    )
    p = MagicMock()
    p.generate_structured = AsyncMock(return_value=out)
    return p


async def test_charge_quota_default_true_charges_and_false_does_not() -> None:
    with patch.object(ses, "check_and_increment_ai_quota", new=AsyncMock()) as quota:
        await ses.evaluate_speaking(topic="t", transcript_text="hello there my friend",
                                    low_confidence_words=[], user_id="u", chat_provider=_provider())
        assert quota.await_count == 1  # production default unchanged
        await ses.evaluate_speaking(topic="t", transcript_text="hello there my friend",
                                    low_confidence_words=[], user_id="u", chat_provider=_provider(),
                                    charge_quota=False)
        assert quota.await_count == 1  # internal evaluation: no additional charge


def test_charge_quota_is_not_reachable_from_http_schemas() -> None:
    import inspect

    from app.api.v1 import speaking as speaking_api

    assert "charge_quota" not in inspect.getsource(speaking_api)
