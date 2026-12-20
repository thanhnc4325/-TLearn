"""Unit tests for session_evaluation_service (AI Speaking Partner Phase 5)
— ChatProvider is always mocked; no real Ollama call is made. Mirrors
test_speaking_evaluation_service.py's conventions (fixed-rubric
validation, confidence-hint hedging) for the whole-conversation case."""

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from app.models.enums import ChatRole, CourseLevel, SpeakingSessionStatus, SpeakingSubmissionStatus
from app.models.speaking import SpeakingSession, SpeakingSessionTurn
from app.services.speaking.session_evaluation_service import (
    SESSION_OVERALL_MAX_SCORE,
    SESSION_RUBRIC_MAX_SCORES,
    NoTurnsToEvaluateError,
    SessionRubricItem,
    SpeakingSessionEvaluation,
    SpeakingSessionEvaluationModelOutput,
    evaluate_session,
)


class _FakeChatProvider:
    def __init__(self, result) -> None:
        self.generate_structured = AsyncMock(return_value=result)


def _make_rubric_breakdown(**score_overrides) -> list[dict]:
    scores = {
        "topic_relevance": 25,
        "clarity_coherence": 25,
        "grammar_vocabulary": 25,
        "contextual_responsiveness": 25,
    }
    scores.update(score_overrides)
    return [
        {"category": cat, "score": score, "max_score": SESSION_RUBRIC_MAX_SCORES[cat], "feedback": "f"}
        for cat, score in scores.items()
    ]


def _make_model_output(**score_overrides) -> SpeakingSessionEvaluationModelOutput:
    return SpeakingSessionEvaluationModelOutput(
        rubric_breakdown=_make_rubric_breakdown(**score_overrides),
        objectives_met=["greet the receptionist"],
        objectives_not_met=[],
        suggestions=["Try using more varied vocabulary."],
        natural_phrasing_examples=["Instead of 'I want room', say 'I would like a room'."],
        overall_summary="Good effort overall.",
    )


def _make_session(**overrides) -> SpeakingSession:
    defaults = dict(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        topic="Checking in at a hotel",
        level=CourseLevel.BEGINNER,
        scenario={
            "ai_role": "Receptionist",
            "learner_role": "Guest",
            "scenario_description": "d",
            "learning_objectives": ["greet the receptionist", "provide a name"],
            "stages": [{"name": "Greeting", "goal": "g", "sample_prompts": []}],
            "opening_utterance": "Hello!",
            "help_strategy": "h",
            "completion_criteria": "c",
        },
        current_stage_index=0,
        status=SpeakingSessionStatus.ACTIVE,
        started_at=datetime.now(UTC),
    )
    defaults.update(overrides)
    return SpeakingSession(**defaults)


def _turn(*, index: int, role: ChatRole, status: SpeakingSubmissionStatus, content: str | None,
          transcript_words: list[dict] | None = None) -> SpeakingSessionTurn:
    return SpeakingSessionTurn(
        id=uuid.uuid4(), session_id=uuid.uuid4(), turn_index=index, role=role,
        status=status, content=content, transcript_words=transcript_words,
    )


# --- evaluate_session ---------------------------------------------------------------


async def test_evaluate_session_raises_when_no_completed_learner_turn() -> None:
    session = _make_session()
    turns = [
        _turn(index=0, role=ChatRole.ASSISTANT, status=SpeakingSubmissionStatus.COMPLETED, content="Hello!"),
        _turn(index=1, role=ChatRole.USER, status=SpeakingSubmissionStatus.FAILED, content=None),
    ]
    provider = _FakeChatProvider(None)

    with pytest.raises(NoTurnsToEvaluateError):
        await evaluate_session(session=session, turns=turns, chat_provider=provider)

    provider.generate_structured.assert_not_awaited()


async def test_evaluate_session_calls_quota_and_returns_computed_overall_score() -> None:
    session = _make_session()
    turns = [
        _turn(index=0, role=ChatRole.ASSISTANT, status=SpeakingSubmissionStatus.COMPLETED, content="Hello!"),
        _turn(index=1, role=ChatRole.USER, status=SpeakingSubmissionStatus.COMPLETED, content="Hi, I have a reservation."),
    ]
    model_output = _make_model_output(topic_relevance=20, clarity_coherence=15, grammar_vocabulary=20, contextual_responsiveness=10)
    provider = _FakeChatProvider(model_output)

    with patch(
        "app.services.speaking.session_evaluation_service.check_and_increment_ai_quota", AsyncMock()
    ) as quota:
        result = await evaluate_session(session=session, turns=turns, chat_provider=provider)

    quota.assert_awaited_once_with(str(session.user_id))
    assert result.overall_score == 65  # 20+15+20+10
    assert result.max_score == SESSION_OVERALL_MAX_SCORE
    assert result.objectives_met == ["greet the receptionist"]

    _, kwargs = provider.generate_structured.call_args
    assert kwargs["response_model"] is SpeakingSessionEvaluationModelOutput
    assert "Hello!" in kwargs["system_prompt"]
    assert "Hi, I have a reservation." in kwargs["system_prompt"]


async def test_evaluate_session_only_includes_completed_turns_in_transcript() -> None:
    session = _make_session()
    turns = [
        _turn(index=0, role=ChatRole.ASSISTANT, status=SpeakingSubmissionStatus.COMPLETED, content="Hello!"),
        _turn(index=1, role=ChatRole.USER, status=SpeakingSubmissionStatus.FAILED, content=None),
        _turn(index=1, role=ChatRole.USER, status=SpeakingSubmissionStatus.COMPLETED, content="Hi there."),
    ]
    provider = _FakeChatProvider(_make_model_output())

    with patch(
        "app.services.speaking.session_evaluation_service.check_and_increment_ai_quota", AsyncMock()
    ):
        await evaluate_session(session=session, turns=turns, chat_provider=provider)

    _, kwargs = provider.generate_structured.call_args
    assert "Hi there." in kwargs["system_prompt"]
    assert "Receptionist: Hello!" in kwargs["system_prompt"]
    assert "Học viên: Hi there." in kwargs["system_prompt"]


async def test_evaluate_session_surfaces_low_confidence_words_as_hedged_hint() -> None:
    session = _make_session()
    turns = [
        _turn(index=0, role=ChatRole.ASSISTANT, status=SpeakingSubmissionStatus.COMPLETED, content="Hello!"),
        _turn(
            index=1, role=ChatRole.USER, status=SpeakingSubmissionStatus.COMPLETED,
            content="I have a reservation",
            transcript_words=[
                {"word": "reservation", "start": 0.0, "end": 0.5, "confidence": 0.3},
                {"word": "have", "start": 0.5, "end": 0.7, "confidence": 0.95},
            ],
        ),
    ]
    provider = _FakeChatProvider(_make_model_output())

    with patch(
        "app.services.speaking.session_evaluation_service.check_and_increment_ai_quota", AsyncMock()
    ):
        await evaluate_session(session=session, turns=turns, chat_provider=provider)

    _, kwargs = provider.generate_structured.call_args
    prompt = kwargs["system_prompt"]
    assert "reservation" in prompt
    assert "LƯU Ý THẬN TRỌNG" in prompt
    assert "không phải điểm phát âm" in prompt


async def test_evaluate_session_omits_confidence_hint_when_no_low_confidence_words() -> None:
    session = _make_session()
    turns = [
        _turn(index=0, role=ChatRole.ASSISTANT, status=SpeakingSubmissionStatus.COMPLETED, content="Hello!"),
        _turn(
            index=1, role=ChatRole.USER, status=SpeakingSubmissionStatus.COMPLETED,
            content="Hi there",
            transcript_words=[{"word": "hi", "start": 0.0, "end": 0.2, "confidence": 0.99}],
        ),
    ]
    provider = _FakeChatProvider(_make_model_output())

    with patch(
        "app.services.speaking.session_evaluation_service.check_and_increment_ai_quota", AsyncMock()
    ):
        await evaluate_session(session=session, turns=turns, chat_provider=provider)

    _, kwargs = provider.generate_structured.call_args
    assert "LƯU Ý THẬN TRỌNG" not in kwargs["system_prompt"]


# --- rubric validation (mirrors the single-shot evaluator's own tests) --------------


def test_rubric_item_rejects_wrong_max_score_for_category() -> None:
    with pytest.raises(ValidationError, match="must have max_score"):
        SessionRubricItem(category="topic_relevance", score=10, max_score=10, feedback="x")


def test_rubric_item_rejects_score_out_of_bounds() -> None:
    with pytest.raises(ValidationError, match="out of bounds"):
        SessionRubricItem(category="topic_relevance", score=30, max_score=25, feedback="x")


def test_model_output_rejects_missing_category() -> None:
    incomplete = [item for item in _make_rubric_breakdown() if item["category"] != "clarity_coherence"]
    with pytest.raises(ValidationError, match="categories once each"):
        SpeakingSessionEvaluationModelOutput(
            rubric_breakdown=incomplete, objectives_met=[], objectives_not_met=[],
            suggestions=[], natural_phrasing_examples=[], overall_summary="s",
        )


def test_final_evaluation_rejects_overall_score_mismatch() -> None:
    with pytest.raises(ValidationError, match="does not match the sum"):
        SpeakingSessionEvaluation(
            overall_score=999, max_score=SESSION_OVERALL_MAX_SCORE,
            rubric_breakdown=_make_rubric_breakdown(), objectives_met=[], objectives_not_met=[],
            suggestions=[], natural_phrasing_examples=[], overall_summary="s",
        )


def test_final_evaluation_rejects_wrong_max_score() -> None:
    with pytest.raises(ValidationError, match="max_score must be"):
        SpeakingSessionEvaluation(
            overall_score=100, max_score=50,
            rubric_breakdown=_make_rubric_breakdown(), objectives_met=[], objectives_not_met=[],
            suggestions=[], natural_phrasing_examples=[], overall_summary="s",
        )
