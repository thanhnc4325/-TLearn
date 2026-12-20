"""Unit tests for grading_service (Writing grading) — the ChatProvider
is always mocked; no real AI call is made."""

import uuid
from unittest.mock import AsyncMock, patch

import pytest

from app.models.assignment import Assignment
from app.models.enums import AssignmentType
from app.services.ai.grading_service import WritingGrade, grade_writing


def _make_assignment(**overrides) -> Assignment:
    defaults = dict(
        id=uuid.uuid4(),
        lesson_id=uuid.uuid4(),
        type=AssignmentType.WRITING,
        title="Describe your weekend",
        instructions="Write 120-150 words about your last weekend.",
        max_score=100,
    )
    defaults.update(overrides)
    return Assignment(**defaults)


class _FakeChatProvider:
    def __init__(self, grade: WritingGrade) -> None:
        self.generate_structured = AsyncMock(return_value=grade)


async def test_grade_writing_returns_provider_result() -> None:
    assignment = _make_assignment()
    expected = WritingGrade(
        overall_score=82,
        summary_feedback="Bài viết tốt, cần chú ý thì quá khứ.",
        rubric_breakdown=[],
        error_annotations=[],
        strengths=["Từ vựng phong phú"],
        areas_for_improvement=["Thì động từ"],
    )
    provider = _FakeChatProvider(expected)

    with patch("app.services.ai.grading_service.check_and_increment_ai_quota", AsyncMock()):
        result = await grade_writing(
            assignment=assignment,
            content_text="Last weekend I go to the beach.",
            user_id=str(uuid.uuid4()),
            chat_provider=provider,
        )

    assert result is expected


async def test_grade_writing_checks_ai_quota() -> None:
    assignment = _make_assignment()
    provider = _FakeChatProvider(
        WritingGrade(
            overall_score=50,
            summary_feedback="ok",
            rubric_breakdown=[],
            error_annotations=[],
            strengths=[],
            areas_for_improvement=[],
        )
    )
    quota_check = AsyncMock()

    with patch("app.services.ai.grading_service.check_and_increment_ai_quota", quota_check):
        await grade_writing(
            assignment=assignment, content_text="text", user_id="user-1", chat_provider=provider
        )

    quota_check.assert_awaited_once_with("user-1")


async def test_grade_writing_prompt_includes_assignment_context() -> None:
    assignment = _make_assignment(
        title="My Hometown", instructions="Describe your hometown in 100 words."
    )
    provider = _FakeChatProvider(
        WritingGrade(
            overall_score=50,
            summary_feedback="ok",
            rubric_breakdown=[],
            error_annotations=[],
            strengths=[],
            areas_for_improvement=[],
        )
    )

    with patch("app.services.ai.grading_service.check_and_increment_ai_quota", AsyncMock()):
        await grade_writing(
            assignment=assignment,
            content_text="I live in a small town.",
            user_id="user-1",
            chat_provider=provider,
        )

    _, kwargs = provider.generate_structured.call_args
    assert kwargs["response_model"] is WritingGrade
    assert kwargs["user_prompt"] == "I live in a small town."
    assert "My Hometown" in kwargs["system_prompt"]
    assert "Describe your hometown in 100 words." in kwargs["system_prompt"]
    assert "pronunciation" in kwargs["system_prompt"]  # explicitly excluded, see §7 design note


# --- 2026-10-28 provider hardening: no silent Gemini default -------------------
# Writing grading used to default to Gemini (never Ollama) when
# `chat_provider` was omitted, via `chat_provider or get_chat_provider()`.
# The only production call site (assignment_service.py's submit_writing)
# already always overrides it with the local Ollama chat provider, so this
# never actually ran in production -- but a future caller that forgot to
# override it would have silently incurred real Gemini billing.
# `chat_provider` is now a required argument with no default at all; the
# Gemini factory (`get_chat_provider`) is no longer even imported by
# grading_service.py, so it cannot be reached from this function by any
# means, let alone silently.


async def test_grade_writing_requires_explicit_chat_provider_no_default() -> None:
    with pytest.raises(TypeError, match="chat_provider"):
        await grade_writing(
            assignment=_make_assignment(), content_text="text", user_id="user-1"
        )


def test_grading_service_module_has_no_reference_to_gemini_factory_at_all() -> None:
    """Strongest possible guard against a reintroduced silent default: the
    Gemini chat factory isn't just unused, it isn't imported."""
    import app.services.ai.grading_service as grading_service_module

    assert not hasattr(grading_service_module, "get_chat_provider")
