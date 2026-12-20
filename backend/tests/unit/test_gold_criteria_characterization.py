"""Characterization of the CURRENT gold agreement rules (Final Owner Gates, 2026-12-13).

These tests do not change any rule. They pin down, with concrete inputs, what `gold_review.judge` and its transcript normalisation do today, so the
owner can choose the two thresholds (`max_dimension_diff`, `max_total_diff`) and a transcript-editing convention with exact knowledge of the behaviour.
See docs/governance/FINAL_OWNER_DECISION_MATRIX.md (D-19 .. D-22). The threshold values used here are TEST INPUTS, not proposals or approved values.
"""
import pytest

from app.services.training_data import gold_review as g

RULES = {"transcript_rule": "normalized_equal", "consensus_rule": "mean_half_step_down"}
BASE = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.0}


def crit(dim: float, total: float) -> dict:
    return g.validate_criteria({"max_dimension_diff": dim, "max_total_diff": total, **RULES})


def lab(transcript: str = "hello there", **scores: float) -> dict:
    return {"transcript": transcript, "scores": {**BASE, **scores}}


# ---------------------------------------------------------------- transcript normalisation (rule `normalized_equal`)

@pytest.mark.parametrize("a,b", [
    ("Hello, World!", "hello world"),             # case and punctuation
    ("  hello\n\tworld  ", "hello world"),        # whitespace of any kind
    ("well-known", "well known"),                 # hyphen becomes a space
    ("Hello... world?!", "hello world"),
])
def test_normalisation_treats_these_as_equal(a: str, b: str) -> None:
    assert g._norm(a) == g._norm(b)


@pytest.mark.parametrize("a,b", [
    ("don't", "dont"),                            # the apostrophe is KEPT
    ("I have 5 cats", "I have five cats"),        # digits vs words are different
    ("colour", "color"),                          # spelling variants are different
    ("cafe", "café"),                             # accents are kept (Unicode word characters)
    ("uh I think so", "I think so"),              # fillers are not removed
    ("apple river yellow stone hello there", "hello there"),   # the four capture confirmation words are NOT stripped
])
def test_normalisation_keeps_these_different(a: str, b: str) -> None:
    assert g._norm(a) != g._norm(b)


def test_one_different_word_is_a_disagreement_even_with_identical_scores() -> None:
    ok, detail, consensus = g.judge(crit(100, 100), lab("i like my school"), lab("i liked my school"))
    assert ok is False and consensus is None and detail["reasons"] == ["transcript_differs"]


# ---------------------------------------------------------------- score thresholds

def test_dimension_threshold_is_absolute_points_for_every_dimension_whatever_its_maximum() -> None:
    # the same absolute limit applies to Content (max 40) and Fluency (max 15)
    c = crit(5, 100)
    assert g.judge(c, lab(content=30), lab(content=35))[0] is True          # 5 of 40
    assert g.judge(c, lab(fluency=10), lab(fluency=15))[0] is True          # 5 of 15
    ok, detail, _ = g.judge(c, lab(fluency=10), lab(fluency=4.5))           # 5.5 > 5
    assert ok is False and detail["reasons"] == ["fluency_diff"]


def test_total_threshold_catches_small_differences_in_the_same_direction() -> None:
    a = lab()
    b = lab(content=32, grammar=22, vocabulary=17, fluency=12)              # +2 on every dimension -> total 8
    ok, detail, _ = g.judge(crit(2, 5), a, b)
    assert ok is False and detail["reasons"] == ["total_diff"] and detail["total_diff"] == 8


def test_opposite_differences_cancel_in_the_total() -> None:
    ok, detail, _ = g.judge(crit(5, 0), lab(content=35, grammar=15), lab())  # +5 and -5
    assert ok is True and detail["total_diff"] == 0


def test_consensus_is_the_mean_rounded_down_to_a_half_point_and_uses_the_first_transcript() -> None:
    ok, _, consensus = g.judge(crit(5, 5), lab("Hello there.", content=30), lab("hello there", content=31.5))
    assert ok is True
    assert consensus["scores"]["content"] == 30.5                           # mean 30.75 -> 30.5
    assert consensus["transcript"] == "Hello there."                        # the first reviewer's text, as written


def test_a_dimension_scored_by_only_one_reviewer_is_a_disagreement() -> None:
    a = lab()
    b = {"transcript": "hello there", "scores": {k: v for k, v in BASE.items() if k != "fluency"}}
    ok, detail, _ = g.judge(crit(100, 100), a, b)
    assert ok is False and "fluency_scored_by_one_reviewer" in detail["reasons"]


def test_zero_thresholds_require_identical_scores() -> None:
    assert g.judge(crit(0, 0), lab(), lab())[0] is True
    assert g.judge(crit(0, 0), lab(), lab(grammar=20.5))[0] is False


@pytest.mark.parametrize("bad", [
    {"max_dimension_diff": 5, "max_total_diff": 5},                                   # missing rules
    {"max_dimension_diff": -1, "max_total_diff": 5, **RULES},
    {"max_dimension_diff": 5, "max_total_diff": 101, **RULES},
    {"max_dimension_diff": True, "max_total_diff": 5, **RULES},
    {"max_dimension_diff": 5, "max_total_diff": 5, "transcript_rule": "fuzzy", "consensus_rule": "mean_half_step_down"},
])
def test_no_default_and_no_other_shape_is_accepted(bad: dict) -> None:
    with pytest.raises(g.DomainError):
        g.validate_criteria(bad)
