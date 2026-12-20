"""Unit tests for speaking_evaluation_service — ChatProvider is always
mocked; no real Gemini call is made. Asserts the response schema never
contains a pronunciation/accent/intonation field and that low-confidence
words are surfaced only as a hedged textual hint."""

from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from app.services.speaking.speaking_evaluation_service import (
    OVERALL_MAX_SCORE,
    RUBRIC_MAX_SCORES,
    SpeakingEvaluation,
    SpeakingEvaluationModelOutput,
    SpeakingRubricItem,
    evaluate_speaking,
)


class _FakeChatProvider:
    def __init__(self, result) -> None:
        self.generate_structured = AsyncMock(return_value=result)


def _make_rubric_breakdown(**score_overrides) -> list[dict]:
    """Valid, full-marks-by-default rubric covering exactly the 4 approved
    categories -- individual scores can be overridden by category name."""
    scores = {"content": 40, "grammar": 25, "vocabulary": 20, "fluency": 15}
    scores.update(score_overrides)
    return [
        {
            "category": category,
            "score": scores[category],
            "max_score": RUBRIC_MAX_SCORES[category],
            "feedback": f"{category} feedback",
        }
        for category in RUBRIC_MAX_SCORES
    ]


_FEEDBACK_FIELD_DEFAULTS = dict(
    overall_feedback="Good effort overall.",
    grammar_notes=["Watch past tense"],
    vocabulary_notes=["Good range"],
    fluency_notes=["Clear structure"],
    corrected_version="Last weekend I went to the beach.",
    strengths=["Rich vocabulary"],
    suggestions=["Practice past tense"],
)


def _make_evaluation(**overrides) -> SpeakingEvaluation:
    rubric_breakdown = overrides.pop("rubric_breakdown", _make_rubric_breakdown())
    overall_score = overrides.pop(
        "overall_score", sum(item["score"] for item in rubric_breakdown)
    )
    defaults = dict(
        overall_score=overall_score,
        max_score=OVERALL_MAX_SCORE,
        rubric_breakdown=rubric_breakdown,
        **_FEEDBACK_FIELD_DEFAULTS,
    )
    defaults.update(overrides)
    return SpeakingEvaluation(**defaults)


def _make_model_output(**overrides) -> SpeakingEvaluationModelOutput:
    """LOCAL-AI-11C-9B: what the chat provider actually returns to
    evaluate_speaking() now -- no overall_score/max_score fields at all."""
    rubric_breakdown = overrides.pop("rubric_breakdown", _make_rubric_breakdown())
    defaults = dict(rubric_breakdown=rubric_breakdown, **_FEEDBACK_FIELD_DEFAULTS)
    defaults.update(overrides)
    return SpeakingEvaluationModelOutput(**defaults)


def test_speaking_evaluation_schema_has_no_pronunciation_field() -> None:
    fields = SpeakingEvaluation.model_fields
    for forbidden in ("pronunciation", "accent", "intonation", "phoneme"):
        assert not any(forbidden in name for name in fields), (
            f"SpeakingEvaluation must never expose a '{forbidden}' field"
        )


async def test_evaluate_speaking_returns_provider_result() -> None:
    """LOCAL-AI-11C-9B: evaluate_speaking() no longer returns the provider's
    result directly -- it reconstructs SpeakingEvaluation from the model's
    SpeakingEvaluationModelOutput, computing overall_score/max_score itself.
    This asserts: (1) the sum is computed correctly from the four rubric
    items, (2) max_score is always exactly 100, (3) every feedback/rubric
    field is preserved unchanged through that reconstruction."""
    model_output = _make_model_output()
    provider = _FakeChatProvider(model_output)

    with patch(
        "app.services.speaking.speaking_evaluation_service.check_and_increment_ai_quota",
        AsyncMock(),
    ):
        result = await evaluate_speaking(
            topic="My weekend",
            transcript_text="Last weekend I go to the beach.",
            low_confidence_words=[],
            user_id="user-1",
            chat_provider=provider,
        )

    assert result.overall_score == sum(item.score for item in model_output.rubric_breakdown)
    assert result.max_score == OVERALL_MAX_SCORE
    assert result.rubric_breakdown == model_output.rubric_breakdown
    assert result.overall_feedback == model_output.overall_feedback
    assert result.grammar_notes == model_output.grammar_notes
    assert result.vocabulary_notes == model_output.vocabulary_notes
    assert result.fluency_notes == model_output.fluency_notes
    assert result.corrected_version == model_output.corrected_version
    assert result.strengths == model_output.strengths
    assert result.suggestions == model_output.suggestions


async def test_evaluate_speaking_computes_overall_score_from_uneven_rubric_scores() -> None:
    """Regression guard: the computed sum must track whatever scores the
    model actually gave, not just the full-marks default used elsewhere."""
    model_output = _make_model_output(
        rubric_breakdown=_make_rubric_breakdown(
            content=35, grammar=15, vocabulary=14, fluency=11
        )
    )
    provider = _FakeChatProvider(model_output)

    with patch(
        "app.services.speaking.speaking_evaluation_service.check_and_increment_ai_quota",
        AsyncMock(),
    ):
        result = await evaluate_speaking(
            topic="My weekend",
            transcript_text="text",
            low_confidence_words=[],
            user_id="user-1",
            chat_provider=provider,
        )

    assert result.overall_score == 75.0
    assert result.max_score == OVERALL_MAX_SCORE


async def test_evaluate_speaking_checks_ai_quota() -> None:
    provider = _FakeChatProvider(_make_model_output())
    quota_check = AsyncMock()

    with patch(
        "app.services.speaking.speaking_evaluation_service.check_and_increment_ai_quota",
        quota_check,
    ):
        await evaluate_speaking(
            topic="My weekend",
            transcript_text="text",
            low_confidence_words=[],
            user_id="user-1",
            chat_provider=provider,
        )

    quota_check.assert_awaited_once_with("user-1")


async def test_evaluate_speaking_prompt_forbids_pronunciation_assessment() -> None:
    provider = _FakeChatProvider(_make_model_output())

    with patch(
        "app.services.speaking.speaking_evaluation_service.check_and_increment_ai_quota",
        AsyncMock(),
    ):
        await evaluate_speaking(
            topic="My hometown",
            transcript_text="I live in a small town.",
            low_confidence_words=[],
            user_id="user-1",
            chat_provider=provider,
        )

    _, kwargs = provider.generate_structured.call_args
    assert kwargs["response_model"] is SpeakingEvaluationModelOutput
    assert kwargs["user_prompt"] == "I live in a small town."
    assert "My hometown" in kwargs["system_prompt"]
    assert "pronunciation" in kwargs["system_prompt"]
    assert "accent" in kwargs["system_prompt"]
    assert "intonation" in kwargs["system_prompt"]


async def test_evaluate_speaking_includes_hedged_confidence_hint_for_low_confidence_words() -> None:
    provider = _FakeChatProvider(_make_model_output())

    with patch(
        "app.services.speaking.speaking_evaluation_service.check_and_increment_ai_quota",
        AsyncMock(),
    ):
        await evaluate_speaking(
            topic="My weekend",
            transcript_text="text",
            low_confidence_words=["beech", "wether"],
            user_id="user-1",
            chat_provider=provider,
        )

    _, kwargs = provider.generate_structured.call_args
    prompt = kwargs["system_prompt"]
    assert "beech" in prompt and "wether" in prompt
    assert "không phải điểm phát âm" in prompt  # explicitly hedged, never a pronunciation score


async def test_evaluate_speaking_omits_confidence_hint_when_no_low_confidence_words() -> None:
    provider = _FakeChatProvider(_make_model_output())

    with patch(
        "app.services.speaking.speaking_evaluation_service.check_and_increment_ai_quota",
        AsyncMock(),
    ):
        await evaluate_speaking(
            topic="My weekend",
            transcript_text="text",
            low_confidence_words=[],
            user_id="user-1",
            chat_provider=provider,
        )

    _, kwargs = provider.generate_structured.call_args
    assert "LƯU Ý THẬN TRỌNG" not in kwargs["system_prompt"]


# --- 2026-10-28 provider hardening: no silent Gemini default -------------------
# Speaking evaluation used to default to Gemini (never Ollama) when
# `chat_provider` was omitted, via `chat_provider or get_chat_provider()`.
# The only production call site (speaking/pipeline.py) already always
# overrides it with the local Ollama chat provider, so this never actually
# ran in production -- but a future caller that forgot to override it would
# have silently incurred real Gemini billing. `chat_provider` is now a
# required argument with no default at all; the Gemini factory
# (`get_chat_provider`) is no longer even imported by
# speaking_evaluation_service.py, so it cannot be reached from this
# function by any means, let alone silently.


async def test_evaluate_speaking_requires_explicit_chat_provider_no_default() -> None:
    with pytest.raises(TypeError, match="chat_provider"):
        await evaluate_speaking(
            topic="My weekend",
            transcript_text="text",
            low_confidence_words=[],
            user_id="user-1",
        )


def test_speaking_evaluation_service_module_has_no_reference_to_gemini_factory_at_all() -> None:
    """Strongest possible guard against a reintroduced silent default: the
    Gemini chat factory isn't just unused, it isn't imported."""
    import app.services.speaking.speaking_evaluation_service as speaking_eval_module

    assert not hasattr(speaking_eval_module, "get_chat_provider")


# --- LOCAL-RAG-11C-2: rubric score contract (overall 100, content 40 / -------
# grammar 25 / vocabulary 20 / fluency 15) -- validated by SpeakingEvaluation's
# own pydantic model_validator, never silently corrected or accepted.


def test_valid_rubric_constructs_successfully() -> None:
    evaluation = _make_evaluation()

    assert evaluation.max_score == OVERALL_MAX_SCORE
    assert evaluation.overall_score == 100
    assert {item.category for item in evaluation.rubric_breakdown} == set(RUBRIC_MAX_SCORES)


def test_rubric_rejects_missing_category() -> None:
    incomplete = [item for item in _make_rubric_breakdown() if item["category"] != "fluency"]
    with pytest.raises(ValidationError, match="categories once each"):
        _make_evaluation(rubric_breakdown=incomplete, overall_score=85)


def test_rubric_rejects_duplicate_category() -> None:
    duplicated = _make_rubric_breakdown()
    duplicated.append(dict(duplicated[0]))  # duplicate "content"
    with pytest.raises(ValidationError, match="categories once each"):
        _make_evaluation(rubric_breakdown=duplicated, overall_score=140)


def test_rubric_rejects_category_outside_the_four_allowed() -> None:
    with pytest.raises(ValidationError):
        SpeakingRubricItem(category="pronunciation", score=10, max_score=10, feedback="x")


def test_rubric_rejects_negative_score() -> None:
    with pytest.raises(ValidationError, match="out of bounds"):
        SpeakingRubricItem(category="grammar", score=-1, max_score=25, feedback="x")


def test_rubric_rejects_score_above_category_max() -> None:
    with pytest.raises(ValidationError, match="out of bounds"):
        SpeakingRubricItem(category="grammar", score=30, max_score=25, feedback="x")


def test_rubric_rejects_wrong_max_score_for_category() -> None:
    with pytest.raises(ValidationError, match="must have max_score"):
        SpeakingRubricItem(category="fluency", score=10, max_score=25, feedback="x")


def test_overall_score_must_equal_sum_of_rubric_scores() -> None:
    """The AI's overall_score is never silently corrected to match the sum —
    a mismatch is rejected outright."""
    with pytest.raises(ValidationError, match="does not match the sum"):
        _make_evaluation(overall_score=999)


def test_overall_max_score_must_be_the_fixed_constant() -> None:
    with pytest.raises(ValidationError, match="max_score must be"):
        _make_evaluation(max_score=50)


# --- LOCAL-AI-11C-9B: SpeakingEvaluationModelOutput -- the schema actually ---
# sent to the chat provider. No overall_score/max_score field at all, so the
# two model failure modes observed in LOCAL-AI-11C-8B (self-reported total
# not matching its own rubric sum, self-reported max_score != 100) are now
# structurally impossible rather than merely rejected after the fact.


def test_model_output_schema_has_no_overall_score_or_max_score_field() -> None:
    fields = SpeakingEvaluationModelOutput.model_fields
    assert "overall_score" not in fields
    assert "max_score" not in fields


def test_model_output_constructs_successfully_without_overall_score_or_max_score() -> None:
    model_output = _make_model_output()
    assert {item.category for item in model_output.rubric_breakdown} == set(RUBRIC_MAX_SCORES)


def test_model_output_rejects_missing_category() -> None:
    incomplete = [item for item in _make_rubric_breakdown() if item["category"] != "fluency"]
    with pytest.raises(ValidationError, match="categories once each"):
        _make_model_output(rubric_breakdown=incomplete)


def test_model_output_rejects_duplicate_category() -> None:
    duplicated = _make_rubric_breakdown()
    duplicated.append(dict(duplicated[0]))  # duplicate "content"
    with pytest.raises(ValidationError, match="categories once each"):
        _make_model_output(rubric_breakdown=duplicated)


async def test_evaluate_speaking_propagates_invalid_rubric_without_fallback() -> None:
    """If the chat provider returns something that fails
    SpeakingEvaluationModelOutput's validation, generate_structured itself
    would raise before ever handing back an instance -- simulated here via
    a provider that raises directly, matching how a real provider wraps a
    schema-validation failure."""
    provider = _FakeChatProvider(_make_model_output())
    provider.generate_structured = AsyncMock(
        side_effect=ValueError("did not match the expected schema (SpeakingEvaluationModelOutput)")
    )

    with patch(
        "app.services.speaking.speaking_evaluation_service.check_and_increment_ai_quota",
        AsyncMock(),
    ):
        with pytest.raises(ValueError, match="did not match the expected schema"):
            await evaluate_speaking(
                topic="My weekend",
                transcript_text="text",
                low_confidence_words=[],
                user_id="user-1",
                chat_provider=provider,
            )
