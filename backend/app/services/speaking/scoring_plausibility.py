"""Score plausibility guard (independent of JSON-schema / Pydantic validity).

A rubric output can be schema-valid and still wrong: the evidence is the 2026-11 baseline recovery, where a strict schema forced the right ``max_score``
yet the model kept grading on a small invented scale (totals of 11.5-14 of 100 for transcripts whose reference totals were 85-96).

This module only DETECTS. It never rescales, multiplies or "repairs" a score. A rejected evaluation takes the normal failure path of the execution service
(run recorded as failed, quota refunded once, user-safe message). Thresholds are conservative and explicit; they are not tuned on the 30 validation items.
Master 3 review of the thresholds (evidence: docs/TLEARN_MASTER3_PLAUSIBILITY_QUOTA_REPORT.md). Three tiers, so a legitimately low grade is never rejected on a guess:
  * HARD  (reject): structural invariants of the rubric (categories, maxima, ranges, feedback present, total == sum). Deterministic, no judgement involved.
  * STRONG (reject): the "invented small scale" signature (total < 20 with every score <= 4) ONLY when the transcript is long (>= 25 words) AND demonstrably intelligible
    (low-confidence share <= 20 %). A garbled / non-English / off-topic recording can legitimately earn a tiny total, so without that corroboration the grade is accepted.
  * WARNING (accept + evidence): the same signature on 15-24 words, or with unknown / poor recognition confidence. The grade is stored unchanged; callers log the warning code.
Applies to the option-based execution path and to the legacy Student path.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# A transcript this long that earns less than SMALL_SCALE_TOTAL_MAX of 100 in total (all four categories <= SMALL_SCALE_CATEGORY_CAP) is treated as a scale mistake.
MIN_WORDS_FOR_SCALE_CHECK = 15          # below this the signature is not even a warning (a very short answer legitimately scores low)
MIN_WORDS_FOR_SCALE_REJECT = 25         # reject (not just warn) only from here on ...
MAX_LOW_CONFIDENCE_SHARE = 0.20         # ... and only when recognition was clearly good
SMALL_SCALE_TOTAL_MAX = 20.0
SMALL_SCALE_CATEGORY_CAP = 4.0
EXPECTED_MAX = {"content": 40.0, "grammar": 25.0, "vocabulary": 20.0, "fluency": 15.0}


class ImplausibleEvaluation(Exception):
    """Raised for a schema-valid evaluation that fails a plausibility rule. `code` is stable and safe to store; the message never contains model text."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"implausible_evaluation:{code}:{detail}")
        self.code = code


@dataclass(frozen=True)
class Plausibility:
    ok: bool
    code: str | None = None
    detail: str = ""
    warnings: tuple[str, ...] = ()


def assess(evaluation: Any, transcript_text: str, *, low_confidence_share: float | None = None) -> Plausibility:
    """`low_confidence_share` = share of recognised words flagged low-confidence (0..1); None = unknown (never enough to reject on the scale signature)."""
    items = list(getattr(evaluation, "rubric_breakdown", []) or [])
    by_cat = {i.category: i for i in items}
    if set(by_cat) != set(EXPECTED_MAX) or len(items) != len(EXPECTED_MAX):
        return Plausibility(False, "incomplete_rubric", "categories")
    for cat, it in by_cat.items():
        if float(it.max_score) != EXPECTED_MAX[cat]:
            return Plausibility(False, "wrong_max_score", cat)
        if not 0 <= float(it.score) <= EXPECTED_MAX[cat]:
            return Plausibility(False, "score_out_of_range", cat)
        if not str(getattr(it, "feedback", "") or "").strip():
            return Plausibility(False, "incomplete_feedback", cat)
    if not str(getattr(evaluation, "overall_feedback", "") or "").strip():
        return Plausibility(False, "incomplete_feedback", "overall")
    total = sum(float(i.score) for i in items)
    if abs(total - float(getattr(evaluation, "overall_score", total))) > 1e-6:
        return Plausibility(False, "total_mismatch", f"{total}")
    words = len(transcript_text.split())
    if words >= MIN_WORDS_FOR_SCALE_CHECK and total < SMALL_SCALE_TOTAL_MAX and all(float(i.score) <= SMALL_SCALE_CATEGORY_CAP for i in items):
        intelligible = low_confidence_share is not None and low_confidence_share <= MAX_LOW_CONFIDENCE_SHARE
        if words >= MIN_WORDS_FOR_SCALE_REJECT and intelligible:
            return Plausibility(False, "suspect_small_scale", f"total={total};words={words}")
        return Plausibility(True, warnings=("low_total_unverified",))
    return Plausibility(True)


def low_confidence_share_of(transcript_text: str, low_confidence_words: list[str] | None) -> float | None:
    """Share of the transcript's words that the recogniser flagged as low-confidence; None when the information is missing."""
    if low_confidence_words is None:
        return None
    words = len(transcript_text.split())
    return None if words == 0 else min(1.0, len(low_confidence_words) / words)


def require_plausible(evaluation: Any, transcript_text: str, *, low_confidence_words: list[str] | None = None) -> Plausibility:
    """Raises ImplausibleEvaluation for a HARD / STRONG finding; returns the Plausibility (possibly with warnings) otherwise. Never modifies the evaluation."""
    r = assess(evaluation, transcript_text, low_confidence_share=low_confidence_share_of(transcript_text, low_confidence_words))
    if not r.ok:
        raise ImplausibleEvaluation(r.code or "unknown", r.detail)
    return r
