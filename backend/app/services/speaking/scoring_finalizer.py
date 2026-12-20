"""Glue between the AI rubric result and the authoritative final score (`exact_match_v2`). Pure helpers + one small DB read; no model, no quota, no HTTP.

Order of events (both the legacy Student path and the model-selected path):
  Vosk transcript -> AI rubric (original 40/25/20/15 scores, UNCHANGED contract) -> plausibility guard on the rubric as returned (UNCHANGED) -> `finalize_evaluation`
  (exact word matching 50 + rubric contribution 50, computed here) -> persisted evaluation (`overall_score` = final score, `scoring` = the transparent breakdown).

The feature is OFF unless `settings.speaking_exact_match_scoring_enabled`; it also applies only to a submission that HAS a reference sentence (no reference = nothing to match = the previous scoring is
kept as it is, never a 0 for the word-match part). A result that was stored before this existed has no `scoring` and is never recomputed.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.config import get_settings
from app.models.speaking import SpeakingSubmission
from app.models.speaking_content import SpeakingReferenceSentence
from app.services.speaking.exact_scoring import ScoringInputError, build_breakdown, tokenize
from app.services.speaking.speaking_evaluation_service import PROMPT_PROFILE_V2, SpeakingEvaluation

logger = logging.getLogger("tlearn.speaking_scoring")


def scoring_enabled() -> bool:
    return bool(get_settings().speaking_exact_match_scoring_enabled)


async def reference_text_for(db: Any, submission: SpeakingSubmission) -> str | None:
    """The reference sentence text when v2 scoring applies to this submission, else None (flag off, free topic, or the sentence no longer exists / has no word)."""
    if not scoring_enabled() or submission.reference_sentence_id is None:
        return None
    ref = await db.get(SpeakingReferenceSentence, submission.reference_sentence_id)
    text = (ref.sentence_text if ref is not None else None) or ""
    return text if tokenize(text) else None


def profile_for(reference_text: str | None) -> str:
    return PROMPT_PROFILE_V2 if reference_text else "production"


def finalize_evaluation(evaluation: SpeakingEvaluation, *, reference_text: str | None, transcript_text: str) -> SpeakingEvaluation:
    """Returns a NEW SpeakingEvaluation whose `overall_score` is the backend-computed final score and whose `scoring` holds both parts. Returns the evaluation unchanged when there is no
    reference (nothing to match). Never trusts a total from the model: the model output has no total, and the raw rubric scores were validated by the schema and the plausibility guard."""
    if not reference_text:
        return evaluation
    try:
        breakdown = build_breakdown(reference_text=reference_text, transcript_text=transcript_text, raw_rubric_scores={i.category: i.score for i in evaluation.rubric_breakdown})
    except ScoringInputError as exc:   # not applicable (e.g. too long) or an invalid rubric value: keep the previous scoring, say so in the log
        logger.warning("exact word matching not applied: %s", exc)
        return evaluation
    data = evaluation.model_dump()
    data["overall_score"] = breakdown.final_score
    data["scoring"] = breakdown.model_dump()
    return SpeakingEvaluation(**data)


def evaluation_payload(evaluation: Any) -> dict:
    """The JSON that is persisted. An evaluation without `scoring` is byte-for-byte what it was before this feature existed (no `scoring: null` key is added)."""
    payload = evaluation.model_dump(mode="json")
    if payload.get("scoring") is None:
        payload.pop("scoring", None)
    return payload
