"""Gold-label rules over in-memory cases. Every case here is a test fixture; no label is real."""
import pytest

from app.services import gold_labels as g

GOOD = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.0}


def sc(**delta):
    return {k: v + delta.get(k, 0) for k, v in GOOD.items()}


def case(**kw):
    base = dict(sample_id="s1", owner_student_id="stu", cefr_level="B1", topic="food", consented=True)
    base.update(kw)
    return g.Case(**base)


def ann(who, rnd, scores=None, version=1):
    return g.Annotation(who, rnd, scores or GOOD, version, "2026-11-14T00:00:00Z")


def test_rubric_is_the_live_one():
    assert dict(zip(g.DIMENSIONS, (40, 25, 20, 15), strict=True)) == {"content": 40, "grammar": 25, "vocabulary": 20, "fluency": 15}


@pytest.mark.parametrize("bad,code", [
    ({"content": 1}, "bad_dimensions"),
    ({**GOOD, "content": 41}, "score_out_of_range"),
    ({**GOOD, "grammar": -0.5}, "score_out_of_range"),
    ({**GOOD, "fluency": 10.3}, "bad_step"),
    ({**GOOD, "fluency": "10"}, "bad_score"),
    ({**GOOD, "fluency": True}, "bad_score"),
    ({**GOOD, "total": 75}, "bad_dimensions"),
])
def test_invalid_score_sets_are_refused(bad, code):
    with pytest.raises(g.GoldError) as e:
        g.validate_scores(bad)
    assert e.value.code == code


def test_valid_scores_pass_and_the_total_is_computed_not_supplied():
    assert g.validate_scores(GOOD) == GOOD and ann("a", g.Round.FIRST).total() == 75


def test_disagreement_thresholds_are_ten_percent_of_each_maximum_and_of_the_total():
    assert g.disagreement(GOOD, sc(content=4))["needs_adjudication"] is False                       # 4 == 10 % of 40: not more than
    assert g.disagreement(GOOD, sc(content=4.5))["dimensions"]["content"]["exceeds"] is True
    assert g.disagreement(GOOD, sc(fluency=1.5))["needs_adjudication"] is False                     # 1.5 == 10 % of 15
    assert g.disagreement(GOOD, sc(fluency=2))["dimensions"]["fluency"]["exceeds"] is True
    # every dimension within its own limit, but the total differs by 10.5 (> 10)
    spread = {"content": 4, "grammar": 2.5, "vocabulary": 2, "fluency": 1.5}
    d = g.disagreement(GOOD, {k: GOOD[k] + v for k, v in spread.items()})
    assert not any(v["exceeds"] for v in d["dimensions"].values()) and d["total"]["diff"] == 10 and d["needs_adjudication"] is False
    d = g.disagreement(GOOD, {"content": 34, "grammar": 22.5, "vocabulary": 17, "fluency": 11.5})
    assert d["total"]["diff"] == 10 and d["needs_adjudication"] is False
    d = g.disagreement(GOOD, {"content": 34, "grammar": 22.5, "vocabulary": 17, "fluency": 12})
    assert d["total"]["diff"] == 10.5 and d["total"]["exceeds"] is True and d["needs_adjudication"] is True


def test_status_machine_and_final_scores():
    c = case()
    assert g.status_of(c) is g.CaseStatus.AWAITING_FIRST
    c.annotations.append(ann("a", g.Round.FIRST))
    assert g.status_of(c) is g.CaseStatus.AWAITING_SECOND
    c.annotations.append(ann("b", g.Round.SECOND, sc(content=2, grammar=-1)))
    assert g.status_of(c) is g.CaseStatus.AGREED
    assert g.final_scores(c) == {"content": 31.0, "grammar": 19.5, "vocabulary": 15.0, "fluency": 10.0}      # means kept on the 0.5 grid
    d = case(annotations=[ann("a", g.Round.FIRST), ann("b", g.Round.SECOND, sc(content=-8))])
    assert g.status_of(d) is g.CaseStatus.NEEDS_ADJUDICATION
    with pytest.raises(g.GoldError):
        g.final_scores(d)
    d.annotations.append(ann("c", g.Round.ADJUDICATION, sc(content=-3)))
    assert g.status_of(d) is g.CaseStatus.ADJUDICATED and g.final_scores(d)["content"] == 27.0


def test_independence_rules():
    c = case(annotations=[ann("a", g.Round.FIRST)])
    for who, rnd, code in (("a", g.Round.SECOND, "same_annotator"), ("stu", g.Round.SECOND, "own_sample"), ("b", g.Round.FIRST, "round_taken"), ("b", g.Round.ADJUDICATION, "not_needed")):
        with pytest.raises(g.GoldError) as e:
            g.can_annotate(c, who, rnd)
        assert e.value.code == code
    g.can_annotate(c, "b", g.Round.SECOND)
    with pytest.raises(g.GoldError) as e:
        g.can_annotate(case(), "b", g.Round.SECOND)
    assert e.value.code == "out_of_order"
    c.annotations.append(ann("b", g.Round.SECOND, sc(content=-9)))
    for who in ("a", "b", "stu"):
        with pytest.raises(g.GoldError):
            g.can_annotate(c, who, g.Round.ADJUDICATION)
    g.can_annotate(c, "c", g.Round.ADJUDICATION)


def test_unconsented_synthetic_or_rejected_samples_cannot_be_annotated():
    for kw, code in (({"consented": False}, "not_eligible"), ({"real_speech": False}, "not_eligible"), ({"rejected_reason": "noise"}, "rejected")):
        with pytest.raises(g.GoldError) as e:
            g.can_annotate(case(**kw), "a", g.Round.FIRST)
        assert e.value.code == code


def test_blindness_until_the_viewer_has_submitted():
    c = case(annotations=[ann("a", g.Round.FIRST)])
    assert g.visible_to(c, "a", what="peer_scores") is True and g.visible_to(c, "a", what="ai_result") is True
    assert g.visible_to(c, "b", what="peer_scores") is False and g.visible_to(c, "b", what="ai_result") is False
    assert g.visible_to(c, "b", what="adjudication") is False
    with pytest.raises(g.GoldError):
        g.visible_to(c, "a", what="whatever")


def test_export_only_finalised_real_consented_levelled_cases_and_never_silver():
    done = case(annotations=[ann("a", g.Round.FIRST), ann("b", g.Round.SECOND)])
    rows = g.build_export([done], dataset_version="gold_v1")
    assert rows[0]["label_kind"] == "gold" and rows[0]["total"] == 75 and [p["annotator_id"] for p in rows[0]["provenance"]] == ["a", "b"]
    for bad in (case(), case(annotations=[ann("a", g.Round.FIRST)]), case(real_speech=False, annotations=done.annotations), case(consented=False, annotations=done.annotations),
                case(cefr_level=None, annotations=done.annotations), case(topic="", annotations=done.annotations), case(rejected_reason="x", annotations=done.annotations),
                case(annotations=[ann("a", g.Round.FIRST), ann("b", g.Round.SECOND, sc(content=-9))])):
        with pytest.raises(g.GoldError) as e:
            g.build_export([done, bad], dataset_version="gold_v1")
        assert e.value.code == "not_exportable"


def _accepted(i, level, topic):
    return case(sample_id=f"s{i}", cefr_level=level, topic=topic, annotations=[ann("a", g.Round.FIRST), ann("b", g.Round.SECOND)])


def test_coverage_never_claims_the_target_without_real_counts():
    assert g.coverage([])["targetMet"] is False
    cases = [_accepted(i, g.CEFR_LEVELS[i % 6], f"t{i % 25}") for i in range(90)]
    r = g.coverage(cases)
    assert r["accepted"] == 90 and all(n == 15 for n in r["acceptedPerLevel"].values()) and r["acceptedTopics"] == 25 and r["targetMet"] is True
    thin = cases[:89]
    assert g.coverage(thin)["checks"]["samples_in_range"] is False and g.coverage(thin)["targetMet"] is False
    few_topics = [_accepted(i, g.CEFR_LEVELS[i % 6], f"t{i % 10}") for i in range(90)]
    assert g.coverage(few_topics)["checks"]["topics_enough"] is False and g.coverage(few_topics)["targetMet"] is False
    pending = cases[:60] + [case(sample_id=f"p{i}", annotations=[ann("a", g.Round.FIRST)]) for i in range(30)]
    r = g.coverage(pending)
    assert r["accepted"] == 60 and r["targetMet"] is False and r["byStatus"]["awaiting_second"] == 30
    assert g.coverage(cases, levels=("A1", "A2", "B1", "B2", "C1", "C2"))["targetMet"] is True
    assert g.coverage(cases + [_accepted(200 + i, "A1", "t1") for i in range(31)])["checks"]["samples_in_range"] is False


def test_owner_targets_o11_are_ninety_accepted_over_six_levels_and_sixty_is_not_enough():
    assert g.TARGETS["min_accepted"] == 90 and g.TARGETS["min_per_level"] == 15 and g.CEFR_LEVELS == ("A1", "A2", "B1", "B2", "C1", "C2")
    sixty = [_accepted(i, g.CEFR_LEVELS[i % 6], f"t{i % 25}") for i in range(60)]
    r = g.coverage(sixty)
    assert r["checks"]["accepted_enough"] is False and r["checks"]["per_level_enough"] is False and r["targetMet"] is False
    lopsided = [_accepted(i, "B1" if i < 80 else "A1", f"t{i % 25}") for i in range(100)]
    assert g.coverage(lopsided)["checks"]["per_level_enough"] is False and g.coverage(lopsided)["targetMet"] is False
