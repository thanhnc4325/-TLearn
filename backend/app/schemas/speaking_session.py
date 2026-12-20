"""AI Speaking Partner — conversation session schemas
(SPEAKING_AI_IMPLEMENTATION_PLAN.md Phase 1). Deliberately a NEW file,
separate from `speaking.py` (the existing single-shot submission schemas,
untouched by this feature).

`GeneratedScenario`/`ScenarioStage` are the exact JSON schema requested
from Ollama via `ChatProvider.generate_structured()` when a session is
created (see `services/speaking/conversation_service.py`), and also the
shape persisted verbatim into `SpeakingSession.scenario` (JSONB) — the one
and only scenario snapshot for the whole session (never regenerated
mid-session, see that model's own docstring)."""

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.models.enums import ChatRole, CourseLevel, SpeakingSessionStatus, SpeakingSubmissionStatus
from app.schemas.common import CamelModel
from app.schemas.speaking_content import PageInfoOut


class ScenarioStage(BaseModel):
    """One stage of the AI-generated scenario. Plain `BaseModel`, not
    `CamelModel` — this is Ollama's structured-output schema (snake_case,
    matching every other `generate_structured()` response model in the
    codebase, e.g. `WritingGrade`/`SpeakingEvaluationModelOutput`), later
    re-serialized through `CamelModel` schemas below only when it crosses
    the API boundary."""

    name: str
    goal: str
    sample_prompts: list[str] = Field(default_factory=list)


class GeneratedScenario(BaseModel):
    """The full scenario Ollama generates once, at session creation, from
    (topic, level) — see `conversation_service.generate_scenario()`. Kept
    intentionally close to SPEAKING_AI_IMPLEMENTATION_PLAN.md §5's draft
    structure; `topic`/`level` themselves are NOT repeated here (already
    columns on `SpeakingSession`), avoiding two sources of truth for them."""

    ai_role: str
    learner_role: str
    scenario_description: str
    learning_objectives: list[str]
    stages: list[ScenarioStage]
    opening_utterance: str
    help_strategy: str
    completion_criteria: str


# --- API-facing (CamelModel) schemas ----------------------------------------


class ScenarioStageOut(CamelModel):
    name: str
    goal: str
    sample_prompts: list[str]


class ScenarioOut(CamelModel):
    ai_role: str
    learner_role: str
    scenario_description: str
    learning_objectives: list[str]
    stages: list[ScenarioStageOut]
    opening_utterance: str
    help_strategy: str
    completion_criteria: str


class CreateSpeakingSessionRequest(CamelModel):
    topic: str = Field(min_length=1, max_length=255)
    level: CourseLevel


class AiTurnReply(BaseModel):
    """The structured output requested from Ollama for one AI turn
    (Phase 2 `message`; Phase 4 `current_stage_goal_met`).

    `current_stage_goal_met` is the model's OWN assessment, from the real
    conversation content just exchanged, of whether the CURRENT stage's
    goal (see `build_turn_system_prompt()`, which states it explicitly) is
    now satisfied -- this is the mechanism that drives stage advancement
    in `process_turn()`. Deliberately NOT turn-count-based (the explicit
    Phase 4 requirement: "Không chuyển giai đoạn chỉ vì số lượt đã đạt một
    con số cố định nếu mục tiêu chưa hoàn thành") -- a stage can take 1
    turn or 10 depending on how the conversation actually goes.
    Defaults to False (the conservative value if the model's response
    doesn't include it at all, e.g. partial parse) -- never silently
    advance a stage without an explicit true."""

    message: str
    current_stage_goal_met: bool = False


class CreateSpeakingTurnResponse(CamelModel):
    turn_id: uuid.UUID
    status: SpeakingSubmissionStatus


class EndSpeakingSessionRequest(CamelModel):
    reason: str = "learner_ended"


class SpeakingSessionTurnOut(CamelModel):
    id: uuid.UUID
    turn_index: int
    role: ChatRole
    status: SpeakingSubmissionStatus
    content: str | None
    processing_error: str | None
    created_at: datetime
    # Phase 3 (TTS) — never the raw storage path, just whether
    # `GET .../turns/{id}/audio` will return something. False for every
    # learner turn (no TTS for the learner's own speech) and for any AI
    # turn where synthesis failed (non-fatal, see conversation_service.py).
    has_audio: bool = False


class SessionRubricItemOut(CamelModel):
    category: str
    score: float
    max_score: float
    feedback: str


class SpeakingSessionEvaluationOut(CamelModel):
    overall_score: float
    max_score: float
    rubric_breakdown: list[SessionRubricItemOut]
    objectives_met: list[str]
    objectives_not_met: list[str]
    suggestions: list[str]
    natural_phrasing_examples: list[str]
    overall_summary: str


class SpeakingSessionOut(CamelModel):
    id: uuid.UUID
    topic: str
    level: CourseLevel
    scenario: ScenarioOut
    current_stage_index: int
    status: SpeakingSessionStatus
    end_reason: str | None
    started_at: datetime
    ended_at: datetime | None
    turns: list[SpeakingSessionTurnOut]
    # Phase 5 — both None means "not evaluated yet" (active session, or
    # ended with zero completed learner turns); only evaluationError set
    # means "evaluation attempted and failed" (see conversation_service.py
    # ::_run_evaluation_and_update()'s own docstring for why this is 2
    # nullable fields, not a third status enum).
    evaluation: SpeakingSessionEvaluationOut | None = None
    evaluation_error: str | None = None


class SpeakingSessionHistoryItemOut(CamelModel):
    """Lean, list-view shape for a learner's own "my past AI Partner
    conversations" history — no nested scenario/turns (see
    GET /speaking/sessions/{id} for the full detail one item opens into,
    same split as SpeakingSubmissionHistoryItemOut/SpeakingSubmissionOut
    for the existing single-shot pronunciation flow)."""

    id: uuid.UUID
    topic: str
    level: CourseLevel
    status: SpeakingSessionStatus
    started_at: datetime
    ended_at: datetime | None
    turn_count: int
    overall_score: float | None = None
    max_score: float | None = None


class SpeakingSessionHistoryPageOut(CamelModel):
    items: list[SpeakingSessionHistoryItemOut]
    page_info: PageInfoOut
