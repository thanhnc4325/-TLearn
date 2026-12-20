"""WER / CER (ASR library) and RMSE (scoring library). Expected values are hand-computed."""

import math

import pytest

from app.services.evaluation import asr_metrics as am
from app.services.evaluation import metrics


def test_wer_known_cases() -> None:
    assert am.wer("the cat sat", "the cat sat") == 0.0
    assert am.wer("the cat sat", "the cat") == pytest.approx(1 / 3)  # 1 deletion
    assert am.wer("the cat sat", "the big cat sat") == pytest.approx(1 / 3)  # 1 insertion
    assert am.wer("the cat sat", "the dog sat") == pytest.approx(1 / 3)  # 1 substitution
    assert am.wer("a b c d", "x y z") == pytest.approx(1.0)  # 3 subs + 1 deletion = 4/4
    assert am.wer("a", "a b c d") == pytest.approx(3.0)  # WER may exceed 1


def test_counts_split_into_s_d_i() -> None:
    c = am.utterance_error("the quick brown fox", "the slow brown fox jumps")
    assert (c.substitutions, c.deletions, c.insertions, c.ref_len, c.hits) == (1, 0, 1, 4, 3)
    c2 = am.utterance_error("one two three four", "one three")
    assert (c2.substitutions, c2.deletions, c2.insertions) == (0, 2, 0)


def test_cer_known_cases() -> None:
    assert am.cer("abc", "abc") == 0.0
    assert am.cer("abc", "abd") == pytest.approx(1 / 3)
    assert am.cer("hello world", "helo world") == pytest.approx(1 / 11)  # spaces count as characters


def test_empty_reference_is_undefined_not_zero() -> None:
    assert am.wer("", "something") is None
    assert am.cer("", "") is None
    assert am.utterance_error("", "a b").insertions == 2


def test_normalisation_is_explicit_and_applied_to_both_sides() -> None:
    assert am.wer("Hello, World!", "hello world") == 0.0
    strict = am.Normalization(lowercase=False, strip_punctuation=False)
    assert am.wer("Hello, World!", "hello world", norm=strict) == pytest.approx(1.0)
    assert am.normalize("It's  FINE.") == "it's fine"


def test_corpus_report_is_micro_averaged() -> None:
    pairs = [("a b c d e f g h i j", "a b c d e f g h i j"), ("x", "y")]  # 0/10 errors, 1/1 error
    r = am.corpus_report(pairs)
    assert r["wer"] == pytest.approx(1 / 11)  # micro: 1 error / 11 reference words (not mean(0, 1)=0.5)
    assert r["wer_counts"] == {"substitutions": 1, "deletions": 0, "insertions": 0, "ref_units": 11,
                               "empty_reference_utterances": 0}
    assert r["normalization"]["lowercase"] is True and r["n_utterances"] == 2


def test_corpus_report_edge_cases() -> None:
    with pytest.raises(am.AsrMetricError):
        am.corpus_report([])
    r = am.corpus_report([("", "oops"), ("a b", "a b")])
    assert r["wer_counts"]["empty_reference_utterances"] == 1 and r["wer_counts"]["insertions"] == 1
    assert r["wer"] == pytest.approx(1 / 2)
    assert am.corpus_report([("", "x")])["wer"] is None


def test_edit_distance_is_symmetric_in_total_errors_and_deterministic() -> None:
    a, b = "the cat sat on the mat".split(), "a cat on mat the".split()
    assert am.edit_counts(a, b).errors == am.edit_counts(b, a).errors
    assert am.edit_counts(a, b) == am.edit_counts(a, b)


def test_per_utterance_listing() -> None:
    out = am.per_utterance([("a b", "a b"), ("a b", "a")])
    assert out["0"]["wer"] == 0.0 and out["1"]["wer"] == pytest.approx(0.5)


# ---- RMSE ---------------------------------------------------------------------------------------


def test_rmse_known_values_and_relation_to_mae() -> None:
    model, ref = {"a": 1.0, "b": 2.0, "c": 3.0}, {"a": 1.0, "b": 2.0, "c": 5.0}
    assert metrics.rmse(model, ref)["rmse"] == pytest.approx(math.sqrt(4 / 3))
    assert metrics.rmse(model, ref)["rmse"] >= metrics.mae(model, ref)["mae"]
    assert metrics.rmse({"a": 3.0}, {"a": 3.0})["rmse"] == 0.0
    with pytest.raises(metrics.MetricError):
        metrics.rmse({"x": 1}, {"y": 1})


def test_rmse_appears_in_per_dimension_comparison() -> None:
    rep = metrics.compare_dimension({"s1": 10, "s2": 20}, {"s1": 12, "s2": 20})
    assert rep["rmse"] == pytest.approx(math.sqrt(2.0)) and rep["mae"] == pytest.approx(1.0)
