"""Exact Word Matching + rubric conversion + final score (scoring version exact_match_v2). Pure functions: no model, no database, no network."""
import math

import pytest

from app.services.speaking.exact_scoring import (
    CONTRIBUTION_MAX,
    SCORING_VERSION,
    ScoringInputError,
    aggregate_final_score,
    build_breakdown,
    exact_word_match,
    rubric_contributions,
    tokenize,
)

MAX_RUBRIC = {"content": 40, "grammar": 25, "vocabulary": 20, "fluency": 15}
ZERO_RUBRIC = {k: 0 for k in MAX_RUBRIC}


def m(ref, hyp):
    return exact_word_match(ref, hyp)


# =============================================================== Exact Word Matching (15 required cases + the owner's example)
def test_01_identical_transcript_is_full_score() -> None:
    r = m("You may call me by my first name.", "you may call me by my first name")
    assert (r.matched_words, r.reference_word_count, r.score) == (8, 8, 50.0)


def test_02_half_of_the_words() -> None:
    r = m("one two three four five six", "one two three xx yy zz")
    assert (r.matched_words, r.reference_word_count, r.score) == (3, 6, 25.0)


def test_03_all_words_wrong() -> None:
    r = m("one two three", "xx yy zz")
    assert (r.matched_words, r.score) == (0, 0.0)


def test_04_empty_transcript_is_zero_and_never_divides_by_zero() -> None:
    for t in ("", "   ", None, "?!... ,"):                       # empty, blank, missing, punctuation only
        r = m("one two three", t)
        assert (r.matched_words, r.score, r.applicable) == (0, 0.0, True)


def test_05_empty_reference_is_not_applicable_never_a_division_by_zero() -> None:
    for ref in ("", "   ", None, "!!!"):
        r = m(ref, "some words here")
        assert (r.applicable, r.reason, r.matched_words, r.score, r.reference_word_count) == (False, "no_reference", 0, 0.0, 0)
        with pytest.raises(ScoringInputError):
            build_breakdown(reference_text=ref, transcript_text="some words here", raw_rubric_scores=MAX_RUBRIC)


def test_06_case_does_not_matter() -> None:
    assert m("Hello WORLD", "hELLo world").score == 50.0


def test_07_punctuation_does_not_matter() -> None:
    assert m("Hello, world! How are you?", "hello world how are you").score == 50.0
    assert m("hello world", "hello... world??").score == 50.0


def test_08_a_missing_word_costs_one_word() -> None:
    r = m("one two three four", "one two four")
    assert (r.matched_words, r.score) == (3, 37.5)


def test_09_an_extra_word_is_never_counted_and_costs_nothing() -> None:
    r = m("one two three", "one extra two three")
    assert (r.matched_words, r.score) == (3, 50.0)
    assert [t.matched for t in r.transcript_tokens] == [True, False, True, True]      # the extra word is flagged, not scored


def test_10_a_substituted_word_does_not_match() -> None:
    r = m("you may call me", "you make call me")
    assert r.matched_words == 3 and r.score == 37.5


def test_11_a_repeated_word_is_counted_once_per_reference_token() -> None:
    r = m("the cat sat", "the the the cat cat sat sat")
    assert r.matched_words == 3 and r.score == 50.0                      # not 7: each reference token at most once
    r2 = m("go go home", "go home")
    assert r2.matched_words == 2 and math.isclose(r2.score, 2 / 3 * 50, abs_tol=1e-6)
    assert m("one two three", "one one one one").matched_words == 1


def test_12_right_words_in_the_wrong_order_only_count_as_a_common_subsequence() -> None:
    r = m("one two three four", "four three two one")
    assert r.matched_words == 1 and r.score == 12.5                      # LCS, not a bag of words
    assert m("a b c d", "b a d c").matched_words == 2


def test_13_extra_whitespace_and_newlines() -> None:
    assert m("one two three", "  one \t two\n\n three   ").score == 50.0


def test_14_apostrophes_and_contractions_are_exact() -> None:
    assert m("I don't know", "i don't know").score == 50.0
    assert m("I don’t know", "I don't know").score == 50.0           # typographic apostrophe == straight one
    r = m("I don't know", "I do not know")
    assert r.matched_words == 2 and r.score == pytest.approx(2 / 3 * 50)  # `don't` is NOT corrected to `do not`
    assert tokenize("it's the dogs' bone") == ["it's", "the", "dogs", "bone"]


def test_15_unicode_and_special_characters() -> None:
    assert m("Café Ñandú über", "café ñandú über").score == 50.0
    assert m("Café", "Cafe").score == 0.0                                 # no accent stripping = no silent correction
    assert m("école", "école").score == 50.0                   # NFC normalisation: the same letter in two encodings
    assert m("price 3.50 € now", "price 3 50 now").matched_words == 4     # numbers are words; symbols and emoji are not
    assert tokenize("hello 😀 world — #1 @user") == ["hello", "world", "1", "user"]
    assert m("你好 世界", "你好 世界").score == 50.0


def test_the_owners_example_is_5_of_8_31_25() -> None:
    r = m("You may call me by my first name.", "you make call me by my foot lame")
    assert r.reference_word_count == 8 and r.matched_words == 5
    assert r.score == 31.25
    marks = {t.text: t.matched for t in r.reference_tokens}
    assert [w for w, ok in marks.items() if ok] == ["you", "call", "me", "by", "my"]
    assert not marks["may"] and not marks["first"] and not marks["name"]          # make != may, foot != first, lame != name
    assert [t.matched for t in r.transcript_tokens] == [True, False, True, True, True, True, False, False]


def test_no_semantic_or_near_sound_substitution_and_no_synonyms() -> None:
    assert m("big house", "large home").score == 0.0
    assert m("their", "there").score == 0.0
    assert m("two", "2").score == 0.0


def test_the_score_never_exceeds_50_and_is_never_negative() -> None:
    for ref, hyp in (("a", "a a a a a"), ("a b", "a b a b a b"), ("x y z", "")):
        s = m(ref, hyp).score
        assert 0.0 <= s <= 50.0


def test_very_long_inputs_are_handled_safely() -> None:
    r = m(" ".join(["w"] * 600), "w w w")
    assert r.applicable is False and r.reason == "too_long" and r.score == 0.0
    big = " ".join(f"t{i}" for i in range(3001))
    assert m("t1 t2", big).applicable is False
    r2 = m(" ".join(f"t{i}" for i in range(200)), " ".join(f"t{i}" for i in range(200)))
    assert r2.score == 50.0


# =============================================================== rubric conversion (original weights kept, only the contribution is converted)
@pytest.mark.parametrize("cat,raw_max", [("content", 40), ("grammar", 25), ("vocabulary", 20), ("fluency", 15)])
def test_each_criterion_at_its_maximum_contributes_12_5(cat, raw_max) -> None:
    part = rubric_contributions({**ZERO_RUBRIC, cat: raw_max})
    item = next(i for i in part.items if i.category == cat)
    assert item.contribution == CONTRIBUTION_MAX == 12.5 and item.raw_score == raw_max and item.raw_max == raw_max
    assert part.score == 12.5


def test_all_four_at_maximum_is_50_and_all_zero_is_0() -> None:
    assert rubric_contributions(MAX_RUBRIC).score == 50.0
    assert rubric_contributions(ZERO_RUBRIC).score == 0.0


def test_middle_scores_use_the_original_weights() -> None:
    part = rubric_contributions({"content": 20, "grammar": 12.5, "vocabulary": 10, "fluency": 7.5})      # every criterion at exactly half
    assert [i.contribution for i in part.items] == [6.25, 6.25, 6.25, 6.25] and part.score == 25.0
    part2 = rubric_contributions({"content": 30, "grammar": 20, "vocabulary": 16, "fluency": 12})
    assert part2.score == pytest.approx(30 / 40 * 12.5 + 20 / 25 * 12.5 + 16 / 20 * 12.5 + 12 / 15 * 12.5)


@pytest.mark.parametrize("bad", [
    {"content": 41, "grammar": 25, "vocabulary": 20, "fluency": 15},          # above the criterion maximum
    {"content": -0.5, "grammar": 25, "vocabulary": 20, "fluency": 15},        # negative
    {"content": float("nan"), "grammar": 25, "vocabulary": 20, "fluency": 15},
    {"content": float("inf"), "grammar": 25, "vocabulary": 20, "fluency": 15},
    {"content": "40", "grammar": 25, "vocabulary": 20, "fluency": 15},        # wrong type
    {"content": True, "grammar": 25, "vocabulary": 20, "fluency": 15},        # bool is not a score
    {"content": None, "grammar": 25, "vocabulary": 20, "fluency": 15},
    {"content": 40, "grammar": 25, "vocabulary": 20},                         # missing category
    {"content": 40, "grammar": 25, "vocabulary": 20, "fluency": 15, "pronunciation": 10},   # extra category
])
def test_invalid_rubric_values_are_rejected_before_any_total_exists(bad) -> None:
    with pytest.raises(ScoringInputError):
        rubric_contributions(bad)


# =============================================================== final score
def test_5_of_10_words_and_one_criterion_at_maximum_is_37_5() -> None:
    ref = " ".join(f"w{i}" for i in range(10))
    hyp = " ".join(f"w{i}" for i in range(5))
    b = build_breakdown(reference_text=ref, transcript_text=hyp, raw_rubric_scores={**ZERO_RUBRIC, "grammar": 25})
    assert b.word_match.score == 25.0 and b.rubric.score == 12.5 and b.final_score == 37.5


def test_full_words_and_full_rubric_is_100() -> None:
    assert build_breakdown(reference_text="a b c", transcript_text="a b c", raw_rubric_scores=MAX_RUBRIC).final_score == 100.0


def test_no_word_matches_with_a_full_rubric_is_50() -> None:
    assert build_breakdown(reference_text="a b c", transcript_text="x y z", raw_rubric_scores=MAX_RUBRIC).final_score == 50.0


def test_all_words_with_a_zero_rubric_is_50() -> None:
    assert build_breakdown(reference_text="a b c", transcript_text="a b c", raw_rubric_scores=ZERO_RUBRIC).final_score == 50.0


def test_the_owners_example_with_a_full_rubric_is_81_25_and_is_the_sum_of_the_two_parts() -> None:
    b = build_breakdown(reference_text="You may call me by my first name.", transcript_text="you make call me by my foot lame", raw_rubric_scores=MAX_RUBRIC)
    assert b.word_match.score == 31.25 and b.rubric.score == 50.0 and b.final_score == 81.25
    assert b.version == SCORING_VERSION and b.basis == "recognised_text" and b.max_score == 100.0


def test_final_score_is_clamped_and_inputs_are_validated() -> None:
    assert aggregate_final_score(50, 50) == 100.0 and aggregate_final_score(0, 0) == 0.0
    for w, r in ((51, 0), (0, 50.0001), (-1, 10), (float("nan"), 1), (10, float("inf")), ("3", 4), (True, 1)):
        with pytest.raises(ScoringInputError):
            aggregate_final_score(w, r)


def test_components_are_not_rounded_before_they_are_added() -> None:
    # 1 of 3 words = 16.666... ; criteria 1/3 of the maximum each -> the final must be the exact sum, cleaned only of float noise
    b = build_breakdown(reference_text="a b c", transcript_text="a", raw_rubric_scores={"content": 40 / 3, "grammar": 25 / 3, "vocabulary": 20 / 3, "fluency": 5})
    assert b.final_score == pytest.approx(50 / 3 + 50 / 3, abs=1e-5)
    assert abs(b.final_score - (b.word_match.score + b.rubric.score)) < 1e-5
    assert 0.0 <= b.final_score <= 100.0
