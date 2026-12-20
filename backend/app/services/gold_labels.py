"""Gold-label collection rules (production program, Phase 7) - PURE domain logic, no database, no I/O. Nothing here creates, simulates or converts a label.

Targets (owner-approved, O-11): 90-120 real speech samples, >= 90 accepted, >= 15 accepted in EACH of the six CEFR levels (A1-C2), >= 20 distinct topics, two independent BLIND teacher annotations
per sample, and a third adjudicating annotation when the two disagree by more than 10 % of the maximum score.

Rubric: the live `speaking_eval_v1` rubric (content 40 / grammar 25 / vocabulary 20 / fluency 15, total 100, 0.5 steps) taken from the scoring service itself,
so human labels and model output are on the same scale.

Rules implemented and tested (tests/unit/test_gold_labels.py):
  * a score set must contain exactly the four dimensions, each within [0, max] in 0.5 steps; the total is COMPUTED, never supplied;
  * disagreement: ANY dimension differing by more than 10 % of that dimension's maximum, OR the totals differing by more than 10 % of the total maximum;
  * round 1 and round 2 annotators must be two different people; the adjudicator must be a third person; nobody annotates their own student's sample when independence is required;
  * blind: a round-1/2 annotator may not see the peer's scores, the AI result or the adjudication until THEY have submitted; the adjudicator sees both annotations;
  * agreed -> final = per-dimension mean of the two (kept on the 0.5 grid by rounding half up); adjudicated -> the adjudicator's scores (an audit trail keeps all three);
  * only FINALISED, ACCEPTED, human-labelled, consented, real (non-synthetic) cases are exportable, always as label_kind='gold' for a NEW dataset version - silver data is never promoted;
  * the coverage report never says a target is met unless the real counts meet it.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum

from app.services.speaking.speaking_evaluation_service import OVERALL_MAX_SCORE, RUBRIC_MAX_SCORES

DIMENSIONS = tuple(RUBRIC_MAX_SCORES)           # content, grammar, vocabulary, fluency (the live rubric)
STEP = 0.5
DISAGREEMENT_FRACTION = 0.10
CEFR_LEVELS = ("A1", "A2", "B1", "B2", "C1", "C2")
# O-11 (owner, 2026-11-14): all six CEFR levels, >= 15 accepted per level, hence >= 90 accepted in total, >= 20 topics
TARGETS = {"min_samples": 90, "max_samples": 120, "min_accepted": 90, "min_per_level": 15, "min_topics": 20}


class GoldError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Round(StrEnum):
    FIRST = "first"
    SECOND = "second"
    ADJUDICATION = "adjudication"


class CaseStatus(StrEnum):
    AWAITING_FIRST = "awaiting_first"
    AWAITING_SECOND = "awaiting_second"
    AGREED = "agreed"
    NEEDS_ADJUDICATION = "needs_adjudication"
    ADJUDICATED = "adjudicated"
    REJECTED = "rejected"


@dataclass(frozen=True)
class Annotation:
    annotator_id: str
    round: Round
    scores: dict[str, float]
    version: int = 1
    submitted_at: str = ""

    def total(self) -> float:
        return sum(self.scores.values())


def validate_scores(scores: dict[str, float]) -> dict[str, float]:
    if set(scores) != set(DIMENSIONS):
        raise GoldError("bad_dimensions", f"scores must contain exactly {list(DIMENSIONS)}")
    for dim, value in scores.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise GoldError("bad_score", f"{dim}: score must be a number")
        if not 0 <= value <= RUBRIC_MAX_SCORES[dim]:
            raise GoldError("score_out_of_range", f"{dim}: score must be between 0 and {RUBRIC_MAX_SCORES[dim]}")
        if (value / STEP) != int(value / STEP):
            raise GoldError("bad_step", f"{dim}: score must be a multiple of {STEP}")
    return {d: float(v) for d, v in scores.items()}


def disagreement(a: dict[str, float], b: dict[str, float]) -> dict:
    """Per-dimension and total differences against the 10 % thresholds."""
    dims = {d: {"diff": abs(a[d] - b[d]), "limit": DISAGREEMENT_FRACTION * RUBRIC_MAX_SCORES[d], "exceeds": abs(a[d] - b[d]) > DISAGREEMENT_FRACTION * RUBRIC_MAX_SCORES[d]} for d in DIMENSIONS}
    total_diff = abs(sum(a.values()) - sum(b.values()))
    total_limit = DISAGREEMENT_FRACTION * OVERALL_MAX_SCORE
    return {"dimensions": dims, "total": {"diff": total_diff, "limit": total_limit, "exceeds": total_diff > total_limit},
            "needs_adjudication": any(v["exceeds"] for v in dims.values()) or total_diff > total_limit}


def _half_up_to_step(x: float) -> float:
    return int(x / STEP + 0.5) * STEP


def mean_scores(a: dict[str, float], b: dict[str, float]) -> dict[str, float]:
    return {d: _half_up_to_step((a[d] + b[d]) / 2) for d in DIMENSIONS}


@dataclass
class Case:
    sample_id: str
    owner_student_id: str
    cefr_level: str | None
    topic: str | None
    consented: bool
    real_speech: bool = True                    # False = synthetic / TTS / model generated: never gold
    rejected_reason: str | None = None
    annotations: list[Annotation] = field(default_factory=list)


def _by_round(case: Case, r: Round) -> Annotation | None:
    found = [a for a in case.annotations if a.round == r]
    return max(found, key=lambda a: a.version) if found else None


def status_of(case: Case) -> CaseStatus:
    if case.rejected_reason:
        return CaseStatus.REJECTED
    first, second, adj = _by_round(case, Round.FIRST), _by_round(case, Round.SECOND), _by_round(case, Round.ADJUDICATION)
    if first is None or second is None:
        return CaseStatus.AWAITING_FIRST if first is None else CaseStatus.AWAITING_SECOND
    if disagreement(first.scores, second.scores)["needs_adjudication"]:
        return CaseStatus.ADJUDICATED if adj is not None else CaseStatus.NEEDS_ADJUDICATION
    return CaseStatus.AGREED


def can_annotate(case: Case, annotator_id: str, r: Round, *, require_independence: bool = True) -> None:
    """Raises GoldError when this person may not add this round now."""
    if not case.consented or not case.real_speech:
        raise GoldError("not_eligible", "the sample has no valid consent or is not real speech")
    if case.rejected_reason:
        raise GoldError("rejected", "the sample was rejected")
    if require_independence and annotator_id == case.owner_student_id:
        raise GoldError("own_sample", "an annotator cannot label their own recording")
    first, second = _by_round(case, Round.FIRST), _by_round(case, Round.SECOND)
    others = {a.annotator_id for a in case.annotations}
    if r is Round.FIRST:
        if first is not None:
            raise GoldError("round_taken", "the first annotation already exists (corrections are new versions by the same annotator)")
    elif r is Round.SECOND:
        if first is None:
            raise GoldError("out_of_order", "the second annotation needs the first to exist")
        if second is not None:
            raise GoldError("round_taken", "the second annotation already exists")
        if annotator_id == first.annotator_id:
            raise GoldError("same_annotator", "the second annotator must be a different person")
    else:
        if status_of(case) is not CaseStatus.NEEDS_ADJUDICATION:
            raise GoldError("not_needed", "adjudication is only for samples whose annotations disagree")
        if annotator_id in others:
            raise GoldError("adjudicator_not_independent", "the adjudicator must be a third person")


def visible_to(case: Case, viewer_id: str, *, what: str) -> bool:
    """Blindness. `what` is 'peer_scores', 'ai_result' or 'adjudication'. A viewer who has not submitted their own annotation sees none of them."""
    mine = any(a.annotator_id == viewer_id for a in case.annotations)
    if what in ("peer_scores", "ai_result"):
        return mine
    if what == "adjudication":
        return mine or any(a.round is Round.ADJUDICATION and a.annotator_id == viewer_id for a in case.annotations)
    raise GoldError("unknown_view", what)


def final_scores(case: Case) -> dict[str, float]:
    st = status_of(case)
    first, second, adj = _by_round(case, Round.FIRST), _by_round(case, Round.SECOND), _by_round(case, Round.ADJUDICATION)
    if st is CaseStatus.AGREED:
        return mean_scores(first.scores, second.scores)
    if st is CaseStatus.ADJUDICATED:
        return dict(adj.scores)
    raise GoldError("not_final", f"case is {st.value}")


def is_exportable(case: Case) -> bool:
    return case.consented and case.real_speech and case.cefr_level in CEFR_LEVELS and bool(case.topic) and status_of(case) in (CaseStatus.AGREED, CaseStatus.ADJUDICATED)


def build_export(cases: Iterable[Case], *, dataset_version: str) -> list[dict]:
    """Rows for a NEW gold dataset version. Refuses outright if any case is not exportable (no partial, no silent skipping of a bad case)."""
    rows = []
    for c in cases:
        if not is_exportable(c):
            raise GoldError("not_exportable", f"sample {c.sample_id} is not a finalised, consented, real, levelled, topical case")
        rows.append({"label_kind": "gold", "dataset_version": dataset_version, "sample_id": c.sample_id, "cefr_level": c.cefr_level, "topic": c.topic,
                     "scores": final_scores(c), "total": sum(final_scores(c).values()), "status": status_of(c).value,
                     "provenance": [{"annotator_id": a.annotator_id, "round": a.round.value, "version": a.version, "submitted_at": a.submitted_at} for a in c.annotations]})
    return rows


def coverage(cases: Iterable[Case], *, levels: tuple[str, ...] = CEFR_LEVELS) -> dict:
    """Real counts and honest target flags. Accepted = finalised (agreed or adjudicated) and exportable.
    `levels` defaults to all six CEFR levels (O-11 decided)."""
    cases = list(cases)
    accepted = [c for c in cases if is_exportable(c)]
    per_level = Counter(c.cefr_level for c in accepted)
    topics = {c.topic for c in accepted}
    levels = {lv: per_level.get(lv, 0) for lv in levels}
    t = TARGETS
    checks = {
        "samples_in_range": t["min_samples"] <= len(cases) <= t["max_samples"],
        "accepted_enough": len(accepted) >= t["min_accepted"],
        "per_level_enough": all(n >= t["min_per_level"] for n in levels.values()),
        "topics_enough": len(topics) >= t["min_topics"],
    }
    return {"samples": len(cases), "accepted": len(accepted), "acceptedPerLevel": levels, "acceptedTopics": len(topics),
            "byStatus": dict(Counter(status_of(c).value for c in cases)), "targets": dict(t), "checks": checks, "targetMet": all(checks.values())}
