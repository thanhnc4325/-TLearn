"""Evaluation configuration fingerprint (SMS-PRE Evaluation spec §6).

Hashes the ACTUAL production prompt templates, output schema and rubric weights, so any change
to how Speaking is graded yields a different `eval_config_sha256` and old benchmark results
are never silently compared with new ones. Generation parameters are part of the config:
production defaults are unchanged (`think=False`, Ollama sampling defaults); decision D-2
allows temperature/seed to be set PER EVALUATION RUN only, via `generation_params`.
"""

from typing import Any

from app.services.evaluation.rubric import DIMENSIONS, RUBRIC_VERSION
from app.services.ai.model_registry.lifecycle import canonical_sha256
from app.services.speaking import speaking_evaluation_service as ses

SCORING_CODE_VERSION = "speaking_overall_sum_v1"  # overall = sum of the 4 validated dimension scores
PRODUCTION_GENERATION_PARAMS: dict[str, Any] = {"think": False}
_ALLOWED_RUN_PARAMS = {"think", "temperature", "seed", "top_p", "num_ctx", "num_predict"}


def build_eval_config(
    *, generation_params: dict[str, Any] | None = None, repeats: int = 1, rubric_guide_version: str | None = None
) -> dict[str, Any]:
    params = dict(PRODUCTION_GENERATION_PARAMS)
    if generation_params:
        unknown = set(generation_params) - _ALLOWED_RUN_PARAMS
        if unknown:
            raise ValueError(f"unsupported generation params: {sorted(unknown)}")
        params.update(generation_params)
    if repeats < 1:
        raise ValueError("repeats must be >= 1")
    return {
        "task": "speaking_submission_eval",
        "rubric_version": RUBRIC_VERSION,
        "rubric_guide_version": rubric_guide_version,
        "rubric_max_scores": {d: ses.RUBRIC_MAX_SCORES[d] for d in DIMENSIONS},
        "overall_max_score": ses.OVERALL_MAX_SCORE,
        "scoring_code_version": SCORING_CODE_VERSION,
        "prompt_template_sha256": canonical_sha256(ses.SYSTEM_PROMPT_TEMPLATE),
        "confidence_hint_sha256": canonical_sha256(ses._CONFIDENCE_HINT_TEMPLATE),
        "output_schema_sha256": canonical_sha256(ses.SpeakingEvaluationModelOutput.model_json_schema()),
        "generation_params": params,
        "repeats": repeats,
    }


def eval_config_sha256(config: dict[str, Any]) -> str:
    return canonical_sha256(config)
