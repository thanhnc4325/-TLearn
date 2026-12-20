"""Feature flags for the model-selectable AI scoring workflows (production program). EVERY flag is OFF unless the environment explicitly says "true".

Kept out of core/config.py on purpose (that file carries uncommitted owner work) and read at call time, so a test or an operator change takes effect without
a reload and nothing is cached at import. Activation of any flag in any environment needs separate owner approval; each flag also requires the previous layer:

  AI_RUN_PERSISTENCE_ENABLED     the migration l3h8d0f2a4c6 is applied in this environment and SqlRunStore may write speaking_evaluation_runs
  AI_MODEL_SELECTION_ENABLED     the model list endpoint and the optional model option on submissions (needs AI_RUN_PERSISTENCE_ENABLED)
  TEACHER_SELF_SCORING_ENABLED   Teacher submits own audio for AI scoring (needs AI_MODEL_SELECTION_ENABLED)
  TEACHER_RESCORE_ENABLED        Teacher re-scores an authorised student's submission (needs AI_MODEL_SELECTION_ENABLED)
  FREE_TOPIC_SHARING_ENABLED     Student sharing records + teacher re-score of free-topic audio (needs migration m4i9e1g3b5d7 and TEACHER_RESCORE_ENABLED)
"""

import os
from dataclasses import dataclass


def _on(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() == "true"


@dataclass(frozen=True)
class AiScoringFlags:
    run_persistence: bool
    model_selection: bool
    teacher_self_scoring: bool
    teacher_rescore: bool
    free_topic_sharing: bool

    @property
    def can_select_model(self) -> bool:
        return self.run_persistence and self.model_selection

    @property
    def can_teacher_self_score(self) -> bool:
        return self.can_select_model and self.teacher_self_scoring

    @property
    def can_teacher_rescore(self) -> bool:
        return self.can_select_model and self.teacher_rescore

    @property
    def can_share_free_topic(self) -> bool:
        return self.can_teacher_rescore and self.free_topic_sharing


def get_flags() -> AiScoringFlags:
    return AiScoringFlags(
        run_persistence=_on("AI_RUN_PERSISTENCE_ENABLED"),
        model_selection=_on("AI_MODEL_SELECTION_ENABLED"),
        teacher_self_scoring=_on("TEACHER_SELF_SCORING_ENABLED"),
        teacher_rescore=_on("TEACHER_RESCORE_ENABLED"),
        free_topic_sharing=_on("FREE_TOPIC_SHARING_ENABLED"),
    )
