"""Plausibility guard: schema-valid but wrong-scale grades are rejected, never rescaled. Recorded evidence: the 8 small-scale baseline outputs (totals 11.5-14.0)."""
import asyncio
import dataclasses

import pytest

from app.services.speaking.scoring_plausibility import ImplausibleEvaluation, assess, require_plausible
from app.services.speaking.scoring_execution import ExecutionFailed
from tests.unit.test_scoring_execution import build, make_eval, req

LONG = " ".join(["word"] * 40)
SHORT = "I like rice"


def test_a_normal_evaluation_is_plausible():
    assert assess(make_eval(), LONG).ok


@pytest.mark.parametrize("scores", [(3.5, 2.5, 3.5, 2.5), (3.5, 3.5, 3.5, 3.5), (3.5, 2.5, 2.0, 1.5), (0.0, 0.0, 0.0, 0.0)])
def test_small_scale_totals_on_a_clearly_recognised_real_transcript_are_rejected(scores):
    r = assess(make_eval(*scores), LONG, low_confidence_share=0.0)
    assert not r.ok and r.code == "suspect_small_scale"


@pytest.mark.parametrize("share", [None, 0.21, 0.6])
def test_the_same_signature_without_recognition_evidence_is_accepted_with_a_warning(share):
    """A garbled / non-English recording can legitimately earn a tiny total: no corroboration -> store the grade unchanged, record a warning."""
    r = assess(make_eval(3.5, 2.5, 3.5, 2.5), LONG, low_confidence_share=share)
    assert r.ok and r.warnings == ("low_total_unverified",)


def test_a_mid_length_transcript_with_the_signature_is_a_warning_not_a_rejection():
    r = assess(make_eval(3.5, 2.5, 3.5, 2.5), " ".join(["word"] * 18), low_confidence_share=0.0)
    assert r.ok and r.warnings == ("low_total_unverified",)


def test_a_legitimately_low_grade_with_one_score_above_the_cap_is_plain_ok():
    r = assess(make_eval(6, 3, 2, 2), LONG, low_confidence_share=0.0)   # 13/100 but content 6 > 4: not the invented-scale signature
    assert r.ok and r.warnings == ()


def test_the_same_low_total_on_a_tiny_transcript_is_not_flagged_as_scale_error():
    assert assess(make_eval(3.5, 2.5, 3.5, 2.5), SHORT).ok   # a 3-word answer can legitimately score near zero


def test_a_low_but_not_small_scale_total_is_accepted():
    assert assess(make_eval(10, 5, 4, 3), LONG).ok      # 22/100 is weak, not a scale mistake


def test_missing_feedback_is_rejected():
    ev = make_eval()
    ev.rubric_breakdown[0].feedback = "  "
    assert assess(ev, LONG).code == "incomplete_feedback"


def test_scores_are_never_modified_by_the_check():
    ev = make_eval(3.5, 2.5, 3.5, 2.5)
    with pytest.raises(ImplausibleEvaluation):
        require_plausible(ev, LONG, low_confidence_words=[])
    assert [i.score for i in ev.rubric_breakdown] == [3.5, 2.5, 3.5, 2.5] and ev.overall_score == 12.0


def test_execution_service_fails_the_run_refunds_once_and_stores_no_grade():
    async def small_scale_scorer(**kw):
        return make_eval(3.5, 2.5, 3.5, 2.5)

    svc, q, s, _ = build(small_scale_scorer)
    request = dataclasses.replace(req(), transcript_text=LONG, low_confidence_words=[])
    with pytest.raises(ExecutionFailed):
        asyncio.run(svc.execute(request))
    assert not s.completed, "no grade may be persisted"
    assert len(s.failed) == 1 and "implausible_evaluation:suspect_small_scale" in s.failed[0][1]
