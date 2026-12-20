"""Evaluation runner with fake scorers: no model, GPU, network or database."""
import asyncio
import json

import pytest

from app.services.ai import evaluation_runner as er

REF = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.0}


def items(n=12, kind="silver", levels=("A2", "B1")):
    return [er.EvalItem(f"i{k}", "food", "I like rice", levels[k % len(levels)], dict(REF), kind) for k in range(n)]


def model(name, digest, fn, contract="c" * 64, prompt="p" * 64):
    return er.ModelUnderTest(name, digest, fn, contract, prompt, option_id=name)


def perfect():
    async def f(item):
        return dict(REF)
    return f


def off_by(delta):
    async def f(item):
        return {k: v - delta for k, v in REF.items()}
    return f


CFG = er.RunConfig("silver_v1", "a" * 64, seed=7, temperature=0.0)


def run(its, base, cand, cfg=CFG):
    return asyncio.run(er.run_evaluation(its, base, cand, cfg))


def test_identical_inputs_metadata_and_never_a_decision():
    r = run(items(), model("qwen3:8b", "d1", perfect()), model("qwen3:1.7b", "d2", off_by(2)))
    assert r["decision"] == "not_decided_owner_review_required"
    assert r["dataset"]["item_ids"] == [f"i{k}" for k in range(12)] and r["dataset"]["sha256"] == "a" * 64
    assert [row["item_id"] for row in r["models"]["baseline"]["rows"]] == [row["item_id"] for row in r["models"]["candidate"]["rows"]]
    assert r["config"]["seed"] == 7 and r["config"]["temperature"] == 0.0
    assert r["models"]["baseline"]["artifact_digest"] == "d1" and r["models"]["candidate"]["prompt_hash"] == "p" * 64


def test_silver_data_is_labelled_pseudo_label_agreement_never_human_accuracy():
    r = run(items(), model("a", "d1", perfect()), model("b", "d2", off_by(2)))
    assert r["evidence_kinds"] == {"validator_compliance": True, "agreement_with_pseudo_labels": True, "agreement_with_human_gold": False}
    o = r["models"]["candidate"]["overall"]
    assert "agreement_with_human_gold" not in o and o["agreement_with_pseudo_labels"]["total_mean_abs_error"] == pytest.approx(8.0)
    assert "NOT human accuracy" in o["agreement_with_pseudo_labels"]["reference"]
    assert r["models"]["baseline"]["overall"]["agreement_with_pseudo_labels"]["total_within_tolerance"] == 1.0


def test_human_agreement_only_when_every_item_is_gold_and_a_mixed_set_never_claims_it():
    gold = run(items(kind="gold"), model("a", "d1", perfect()), model("b", "d2", off_by(1)))
    assert gold["evidence_kinds"]["agreement_with_human_gold"] and "agreement_with_pseudo_labels" not in gold["models"]["baseline"]["overall"]
    mixed = items(6, "gold") + [er.EvalItem(f"s{k}", "t", "x", "B1", dict(REF), "silver") for k in range(6)]
    r = run(mixed, model("a", "d1", perfect()), model("b", "d2", perfect()))
    assert r["evidence_kinds"]["agreement_with_human_gold"] is False and "agreement_with_human_gold" not in r["models"]["baseline"]["overall"]


def test_malformed_failed_and_out_of_range_outputs_are_counted_not_hidden():
    calls = {"n": 0}

    async def flaky(item):
        calls["n"] += 1
        if calls["n"] % 4 == 0:
            raise TimeoutError("boom")
        if calls["n"] % 4 == 1:
            return {"content": 99, "grammar": 1, "vocabulary": 1, "fluency": 1}     # out of range
        if calls["n"] % 4 == 2:
            return {"content": 1}                                                    # missing dimensions
        return dict(REF)
    r = run(items(8), model("a", "d1", perfect()), model("b", "d2", flaky))
    o = r["models"]["candidate"]["overall"]
    assert (o["n"], o["scored"], o["malformed"], o["missing_or_failed"]) == (8, 2, 4, 2)
    assert o["validator_compliance"]["rate"] == 0.25 and r["models"]["candidate"]["rows"][3].get("error_type") == "TimeoutError"


def test_all_failed_model_reports_no_agreement_instead_of_a_number():
    async def dead(item):
        raise RuntimeError("down")
    o = run(items(4), model("a", "d1", perfect()), model("b", "d2", dead))["models"]["candidate"]["overall"]
    assert o["scored"] == 0 and o["agreement_with_pseudo_labels"] is None


def test_grouped_by_level_with_small_sample_flag_and_a_seeded_interval():
    its = items(12, levels=("A2", "B1")) + [er.EvalItem("odd", "t", "x", "C1", dict(REF), "silver")]
    r = run(its, model("a", "d1", perfect()), model("b", "d2", off_by(1)))
    lv = r["models"]["candidate"]["by_level"]
    assert set(lv) == {"A2", "B1", "C1"} and lv["C1"]["small_sample"] is True and lv["A2"]["small_sample"] is True
    ci = r["models"]["candidate"]["overall"]["agreement_with_pseudo_labels"]["total_mean_abs_error_ci95_bootstrap"]
    assert ci == [4.0, 4.0]
    assert any("n = 13" in c for c in r["caveats"])


def test_refuses_unfair_or_unidentifiable_comparisons():
    same = model("a", "d1", perfect())
    with pytest.raises(er.EvaluationError):
        run(items(), same, model("b", "d1", perfect()))
    with pytest.raises(er.EvaluationError):
        run(items(), same, model("b", "d2", perfect(), contract="x" * 64))
    with pytest.raises(er.EvaluationError):
        run(items(), same, model("b", "d2", perfect(), prompt="y" * 64))
    with pytest.raises(er.EvaluationError):
        run(items(), same, model("b", "", perfect()))
    with pytest.raises(er.EvaluationError):
        run([], same, model("b", "d2", perfect()))
    with pytest.raises(er.EvaluationError):
        run(items(2) + items(2), same, model("b", "d2", perfect()))
    with pytest.raises(er.EvaluationError):
        run([er.EvalItem("z", "t", "x", "B1", {"content": 1}, "silver")], same, model("b", "d2", perfect()))
    with pytest.raises(er.EvaluationError):
        run([er.EvalItem("z", "t", "x", "B1", dict(REF), "model_generated_gold")], same, model("b", "d2", perfect()))


def test_report_files_are_written_and_state_what_the_evidence_is(tmp_path):
    r = run(items(), model("qwen3:8b", "d1", perfect()), model("qwen3:1.7b", "d2", off_by(2)))
    j, m = er.write_report(r, tmp_path / "out")
    assert json.loads(j.read_text(encoding="utf-8"))["decision"] == "not_decided_owner_review_required"
    text = m.read_text(encoding="utf-8")
    assert "not_decided_owner_review_required" in text and "agreement_with_pseudo_labels" in text and "NOT human accuracy" in text and "Not present: agreement_with_human_gold" in text


def test_the_runner_contains_no_model_network_or_gpu_access():
    import inspect
    src = inspect.getsource(er)
    for banned in ("httpx", "requests", "ollama", "torch", "subprocess", "socket", "register", "activate("):
        assert banned not in src.replace("never approves, registers or activates", ""), banned


def test_a_replaying_scorer_may_report_its_own_measured_latency():
    async def replay(item):
        return {**REF, "_latency_ms": 4321}
    r = run(items(4), model("a", "d1", perfect()), model("b", "d2", replay))
    assert [row["latency_ms"] for row in r["models"]["candidate"]["rows"]] == [4321] * 4
    assert r["models"]["candidate"]["overall"]["latency_ms"]["p50"] == 4321
    assert r["models"]["candidate"]["overall"]["agreement_with_pseudo_labels"]["total_mean_abs_error"] == 0.0


# ---------------------------------------------------------------- Round 10: RMSE, correlation, exact agreement
def varied_items(n=12):
    out = []
    for k in range(n):
        ref = {"content": 20.0 + k, "grammar": 10.0 + k * 0.5, "vocabulary": 8.0 + k * 0.5, "fluency": 5.0 + k * 0.5}
        out.append(er.EvalItem(f"v{k}", "food", "I like rice", "B1", ref, "gold"))
    return out


def echo_with(delta_fn):
    lookup = {it.item_id: it.reference for it in varied_items()}

    async def f(item):
        return {d: max(0.0, min(er.MAX[d], v + delta_fn(d, item["item_id"]))) for d, v in lookup[item["item_id"]].items()}
    return f


def test_rmse_correlation_and_exact_agreement_have_known_values():
    its = varied_items()
    r = run(its, model("base", "d1", echo_with(lambda d, i: 0.0)), model("cand", "d2", echo_with(lambda d, i: -2.0)))
    base = r["models"]["baseline"]["overall"]["agreement_with_human_gold"]
    cand = r["models"]["candidate"]["overall"]["agreement_with_human_gold"]
    assert base["total_rmse"] == pytest.approx(0.0) and base["total_exact_agreement"] == 1.0 and base["total_pearson"] == pytest.approx(1.0) and base["total_spearman"] == pytest.approx(1.0)
    assert cand["total_rmse"] == pytest.approx(8.0) and cand["total_mean_abs_error"] == pytest.approx(8.0)       # every item is 2 points low on each of 4 criteria
    assert cand["per_dimension_rmse"]["content"] == pytest.approx(2.0) and cand["total_exact_agreement"] == 0.0
    assert cand["total_pearson"] == pytest.approx(1.0)                                                          # a constant offset keeps the ranking perfect
    assert cand["sample_size_note"] is None                                                                      # 12 items: not flagged as tiny


def test_a_noisy_model_gets_a_lower_correlation_than_a_constant_offset():
    noise = {f"v{k}": (3.0 if k % 2 else -3.0) for k in range(12)}
    r = run(varied_items(), model("base", "d1", echo_with(lambda d, i: 0.0)), model("cand", "d2", echo_with(lambda d, i: -noise[i] * 3)))
    c = r["models"]["candidate"]["overall"]["agreement_with_human_gold"]
    assert c["total_pearson"] < 0.9 and c["total_rmse"] > 0 and c["total_spearman"] is not None


def test_correlation_is_none_not_zero_when_it_is_undefined():
    one = [varied_items()[0]]
    lookup = {one[0].item_id: one[0].reference}

    async def f(item):
        return dict(lookup[item["item_id"]])
    r = run(one, model("base", "d1", f), model("cand", "d2", f))
    g = r["models"]["baseline"]["overall"]["agreement_with_human_gold"]
    assert g["total_pearson"] is None and g["total_spearman"] is None and all(v is None for v in g["per_dimension_pearson"].values())
    assert g["sample_size_note"] and "anecdotal" in g["sample_size_note"]                                         # one item is flagged, never presented as a result


def test_failed_and_malformed_outputs_are_counted_and_never_enter_the_correlation():
    async def bad(item):
        raise RuntimeError("boom")
    r = run(varied_items(), model("base", "d1", echo_with(lambda d, i: 0.0)), model("cand", "d2", bad))
    o = r["models"]["candidate"]["overall"]
    assert o["scored"] == 0 and o["missing_or_failed"] == 12 and o["agreement_with_human_gold"] is None


def test_comparison_view_keeps_human_gold_metrics_and_validity():
    from app.services.ai.center_service import _pick
    r = run(varied_items(), model("base", "d1", echo_with(lambda d, i: 0.0)), model("cand", "d2", echo_with(lambda d, i: -1.0)))
    picked = _pick({"overall": r["models"]["candidate"]["overall"]})
    assert picked["agreement_with_human_gold"]["total_rmse"] == pytest.approx(4.0) and picked["validator_compliance"]["rate"] == 1.0
    assert picked["agreement_with_pseudo_labels"] is None or "agreement_with_pseudo_labels" in picked
