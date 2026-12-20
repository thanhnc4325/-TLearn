"""Speaking rubric v1 helpers for the evaluation framework (decisions E-4 / SMS-A #4).

Weights are NOT redefined here: they come from the production module so the benchmark can
never drift from what students are actually graded with. Teachers score in 0.5 steps.
"""

from app.services.speaking.speaking_evaluation_service import OVERALL_MAX_SCORE, RUBRIC_MAX_SCORES

RUBRIC_VERSION = "speaking_eval_v1"
DIMENSIONS: tuple[str, ...] = tuple(sorted(RUBRIC_MAX_SCORES))  # content, fluency, grammar, vocabulary
SCORE_STEP = 0.5


class RubricError(ValueError):
    pass


def validate_scores(scores: dict[str, float]) -> float:
    """Validates one annotator's per-dimension scores and returns the overall (the SUM of the
    four dimension scores -- same rule as production: overall is computed, never self-reported)."""
    if set(scores) != set(DIMENSIONS):
        raise RubricError(f"scores must contain exactly {list(DIMENSIONS)}; got {sorted(scores)}")
    for dim, value in scores.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RubricError(f"{dim}: score must be a number")
        if value != value:  # NaN
            raise RubricError(f"{dim}: score is NaN")
        if value < 0 or value > RUBRIC_MAX_SCORES[dim]:
            raise RubricError(f"{dim}: {value} outside 0..{RUBRIC_MAX_SCORES[dim]}")
        if abs(value / SCORE_STEP - round(value / SCORE_STEP)) > 1e-9:
            raise RubricError(f"{dim}: {value} is not a multiple of {SCORE_STEP}")
    total = float(sum(scores.values()))
    assert total <= OVERALL_MAX_SCORE
    return total


def with_overall(scores: dict[str, float]) -> dict[str, float]:
    return {**scores, "overall": validate_scores(scores)}
