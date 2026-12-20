"""Unit tests for OllamaChatProvider — httpx.AsyncClient is always mocked
here; no real Ollama API call is ever made."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from app.services.ai.ollama_chat_provider import (
    OllamaChatError,
    OllamaChatProvider,
)
from app.services.speaking.speaking_evaluation_service import SpeakingEvaluationModelOutput


class _Answer(BaseModel):
    answer: str
    suggested_questions: list[str]


class _FakeResponse:
    def __init__(self, *, status_code: int = 200, json_data=None, json_error: Exception | None = None):
        self.status_code = status_code
        self._json_data = json_data
        self._json_error = json_error

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"status {self.status_code}", request=MagicMock(), response=self
            )

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._json_data


def _make_client(*, post_return=None, post_side_effect=None) -> MagicMock:
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    if post_side_effect is not None:
        client.post = AsyncMock(side_effect=post_side_effect)
    else:
        client.post = AsyncMock(return_value=post_return)
    return client


def _patched(client: MagicMock):
    return patch("app.services.ai.ollama_chat_provider.httpx.AsyncClient", return_value=client)


def _provider() -> OllamaChatProvider:
    return OllamaChatProvider(base_url="http://host.docker.internal:11434", model="qwen3:8b", timeout=5.0)


def _ollama_body(content: str, **extra) -> dict:
    return {"message": {"role": "assistant", "content": content}, **extra}


# --- successful structured generation -------------------------------------------


async def test_generate_structured_returns_parsed_model() -> None:
    expected_json = '{"answer": "Blocker means...", "suggested_questions": ["Q1?", "Q2?"]}'
    client = _make_client(post_return=_FakeResponse(json_data=_ollama_body(expected_json)))
    with _patched(client):
        result = await _provider().generate_structured(
            system_prompt="system rules", user_prompt="what is a blocker?", response_model=_Answer
        )

    assert result == _Answer(answer="Blocker means...", suggested_questions=["Q1?", "Q2?"])


async def test_request_payload_has_format_schema_think_false_and_messages() -> None:
    client = _make_client(
        post_return=_FakeResponse(json_data=_ollama_body('{"answer": "ok", "suggested_questions": []}'))
    )
    with _patched(client):
        await _provider().generate_structured(
            system_prompt="my system prompt", user_prompt="my question", response_model=_Answer
        )

    url, kwargs = client.post.call_args.args[0], client.post.call_args.kwargs
    assert url == "http://host.docker.internal:11434/api/chat"
    payload = kwargs["json"]
    assert payload["model"] == "qwen3:8b"
    assert payload["think"] is False
    assert payload["stream"] is False
    assert payload["messages"] == [
        {"role": "system", "content": "my system prompt"},
        {"role": "user", "content": "my question"},
    ]
    assert payload["format"] == _Answer.model_json_schema()


# --- schema mismatch -------------------------------------------------------------


async def test_response_not_matching_schema_raises_ollama_chat_error() -> None:
    client = _make_client(
        post_return=_FakeResponse(json_data=_ollama_body('{"wrong_field": "oops"}'))
    )
    with _patched(client):
        with pytest.raises(OllamaChatError, match="did not match the expected schema"):
            await _provider().generate_structured(
                system_prompt="s", user_prompt="u", response_model=_Answer
            )


async def test_missing_message_field_raises() -> None:
    client = _make_client(post_return=_FakeResponse(json_data={}))
    with _patched(client):
        with pytest.raises(OllamaChatError, match="missing the 'message' field"):
            await _provider().generate_structured(
                system_prompt="s", user_prompt="u", response_model=_Answer
            )


async def test_empty_content_raises() -> None:
    client = _make_client(post_return=_FakeResponse(json_data=_ollama_body("")))
    with _patched(client):
        with pytest.raises(OllamaChatError, match="empty or not a string"):
            await _provider().generate_structured(
                system_prompt="s", user_prompt="u", response_model=_Answer
            )


async def test_invalid_json_body_raises() -> None:
    client = _make_client(
        post_return=_FakeResponse(json_error=ValueError("Expecting value: line 1 column 1"))
    )
    with _patched(client):
        with pytest.raises(OllamaChatError, match="not valid JSON"):
            await _provider().generate_structured(
                system_prompt="s", user_prompt="u", response_model=_Answer
            )


# --- HTTP / connection / timeout errors ------------------------------------------


async def test_http_status_error_is_wrapped() -> None:
    client = _make_client(post_return=_FakeResponse(status_code=500))
    with _patched(client):
        with pytest.raises(OllamaChatError, match="HTTP 500"):
            await _provider().generate_structured(
                system_prompt="s", user_prompt="u", response_model=_Answer
            )


async def test_connect_error_is_wrapped() -> None:
    client = _make_client(post_side_effect=httpx.ConnectError("refused"))
    with _patched(client):
        with pytest.raises(OllamaChatError, match="Could not connect to Ollama"):
            await _provider().generate_structured(
                system_prompt="s", user_prompt="u", response_model=_Answer
            )


async def test_timeout_is_wrapped() -> None:
    client = _make_client(post_side_effect=httpx.TimeoutException("timed out"))
    with _patched(client):
        with pytest.raises(OllamaChatError, match="timed out"):
            await _provider().generate_structured(
                system_prompt="s", user_prompt="u", response_model=_Answer
            )


async def test_generic_http_error_is_wrapped() -> None:
    client = _make_client(post_side_effect=httpx.HTTPError("boom"))
    with _patched(client):
        with pytest.raises(OllamaChatError, match="request failed"):
            await _provider().generate_structured(
                system_prompt="s", user_prompt="u", response_model=_Answer
            )


# --- no fallback ------------------------------------------------------------------


async def test_failure_never_falls_back_to_gemini_provider() -> None:
    with patch(
        "app.services.ai.gemini_chat_provider.get_chat_provider",
        side_effect=AssertionError("must never be called by the Ollama chat provider"),
    ):
        client = _make_client(post_side_effect=httpx.ConnectError("refused"))
        with _patched(client):
            with pytest.raises(OllamaChatError):
                await _provider().generate_structured(
                    system_prompt="s", user_prompt="u", response_model=_Answer
                )
    # reaching here (no AssertionError) proves Gemini's factory was never touched.


# --- LOCAL-RAG-15C-8C: latency instrumentation ----------------------------------
# `time.monotonic` is safe to patch directly here: `httpx.AsyncClient` itself is
# replaced by a plain MagicMock (see `_patched`), so no real asyncio timer/event
# loop machinery is exercised during these calls -- the fake clock's side_effect
# list is consumed only by this module's own instrumentation calls.


async def test_chat_timing_logged_on_success_via_ai_usage_line(caplog) -> None:
    # LOCAL-AI-12E Phase 4I-B: _log_usage()'s args tuple grew from 6 to 8
    # fields (done_reason, done appended) -- this test's unpacking was
    # updated to match that new, intentional log format, not to force a
    # pass; the assertions on the original 6 fields are unchanged.
    client = _make_client(
        post_return=_FakeResponse(
            json_data=_ollama_body(
                '{"answer": "ok", "suggested_questions": []}',
                prompt_eval_count=10,
                eval_count=5,
                done_reason="stop",
                done=True,
            )
        )
    )
    # Call order in the success path: total_start, http_start, http_wait_seconds,
    # total_seconds -- exactly 4 calls to time.monotonic().
    fake_times = iter([200.0, 200.2, 200.9, 201.1])
    with _patched(client), patch(
        "app.services.ai.ollama_chat_provider.time.monotonic",
        side_effect=lambda: next(fake_times),
    ), caplog.at_level("INFO", logger="tlearn.ai_usage"):
        await _provider().generate_structured(
            system_prompt="s", user_prompt="u", response_model=_Answer
        )

    usage_records = [r for r in caplog.records if r.getMessage().startswith("ai_usage")]
    assert len(usage_records) == 1
    (
        model,
        user_id,
        prompt_tokens,
        output_tokens,
        http_wait_seconds,
        total_seconds,
        done_reason,
        done,
    ) = usage_records[0].args
    assert model == "qwen3:8b"
    assert user_id is None
    assert prompt_tokens == 10
    assert output_tokens == 5
    assert http_wait_seconds == pytest.approx(0.7)
    assert total_seconds == pytest.approx(1.1)
    assert done_reason == "stop"
    assert done is True


async def test_chat_timing_logged_on_success_without_done_fields(caplog) -> None:
    """Response missing done_reason/done (e.g. an older Ollama version, or a
    provider that never sends them) must still log successfully, with both
    new fields as None -- never raises just because this telemetry is
    absent."""
    client = _make_client(
        post_return=_FakeResponse(
            json_data=_ollama_body(
                '{"answer": "ok", "suggested_questions": []}',
                prompt_eval_count=10,
                eval_count=5,
            )
        )
    )
    with _patched(client), caplog.at_level("INFO", logger="tlearn.ai_usage"):
        result = await _provider().generate_structured(
            system_prompt="s", user_prompt="u", response_model=_Answer
        )

    assert result == _Answer(answer="ok", suggested_questions=[])
    usage_records = [r for r in caplog.records if r.getMessage().startswith("ai_usage")]
    assert len(usage_records) == 1
    *_, done_reason, done = usage_records[0].args
    assert done_reason is None
    assert done is None


async def test_chat_timing_logged_on_timeout_and_exception_type_unchanged(caplog) -> None:
    # LOCAL-AI-12E Phase 4I-B: the timeout warning's args tuple grew from 4
    # to 8 fields (exception_type, think_sent, options_sent,
    # message_chars_total appended) -- updated to match that new,
    # intentional log format. The pre-existing elapsed_seconds assertion is
    # unchanged; `test_chat_timeout_still_raises_same_exception_type_after_
    # instrumentation` below separately covers that the raised exception
    # type/chaining is unaffected by this logging change.
    client = _make_client(post_side_effect=httpx.ReadTimeout("timed out"))
    # Call order in the timeout path: total_start, http_start, elapsed -- exactly
    # 3 calls to time.monotonic().
    fake_times = iter([200.0, 200.2, 200.5])
    with _patched(client), patch(
        "app.services.ai.ollama_chat_provider.time.monotonic",
        side_effect=lambda: next(fake_times),
    ), caplog.at_level("WARNING", logger="tlearn.ai_usage"):
        with pytest.raises(OllamaChatError, match="timed out"):
            await _provider().generate_structured(
                system_prompt="s", user_prompt="u", response_model=_Answer
            )

    warning_records = [
        r for r in caplog.records if r.getMessage().startswith("ollama_chat timeout")
    ]
    assert len(warning_records) == 1
    (
        _model,
        _base_url,
        _timeout,
        elapsed_seconds,
        exception_type,
        think_sent,
        options_sent,
        message_chars_total,
    ) = warning_records[0].args
    assert elapsed_seconds == pytest.approx(0.5)
    assert exception_type == "ReadTimeout"
    assert think_sent is False
    assert options_sent is None
    assert message_chars_total == len("s") + len("u")


async def test_chat_timing_logged_on_timeout_includes_options_when_sent() -> None:
    """Full-lesson-summary mode's num_ctx must appear in the timeout log as
    exactly what was sent -- never an inferred/guessed effective num_ctx."""
    client = _make_client(post_side_effect=httpx.ReadTimeout("timed out"))
    caplog_records: list = []
    import logging as _logging

    class _Capture(_logging.Handler):
        def emit(self, record: _logging.LogRecord) -> None:
            caplog_records.append(record)

    handler = _Capture()
    logger = _logging.getLogger("tlearn.ai_usage")
    logger.addHandler(handler)
    logger.setLevel("WARNING")
    try:
        with _patched(client):
            with pytest.raises(OllamaChatError):
                await _provider().generate_structured(
                    system_prompt="s",
                    user_prompt="u",
                    response_model=_Answer,
                    options={"num_ctx": 8192},
                )
    finally:
        logger.removeHandler(handler)

    warning_records = [
        r for r in caplog_records if r.getMessage().startswith("ollama_chat timeout")
    ]
    assert len(warning_records) == 1
    *_, options_sent, _message_chars_total = warning_records[0].args
    assert options_sent == {"num_ctx": 8192}


async def test_chat_timing_logs_on_timeout_never_contain_prompt_content(caplog) -> None:
    secret_system_prompt = "UNIQUE_TIMEOUT_SYSTEM_PROMPT_SHOULD_NEVER_APPEAR_IN_LOGS"
    secret_user_prompt = "UNIQUE_TIMEOUT_USER_PROMPT_SHOULD_NEVER_APPEAR_IN_LOGS"
    client = _make_client(post_side_effect=httpx.ReadTimeout("timed out"))
    with _patched(client), caplog.at_level("WARNING", logger="tlearn.ai_usage"):
        with pytest.raises(OllamaChatError):
            await _provider().generate_structured(
                system_prompt=secret_system_prompt,
                user_prompt=secret_user_prompt,
                response_model=_Answer,
            )

    assert secret_system_prompt not in caplog.text
    assert secret_user_prompt not in caplog.text


async def test_chat_timing_logs_never_contain_prompt_or_answer_content(caplog) -> None:
    secret_system_prompt = "UNIQUE_SYSTEM_PROMPT_SHOULD_NEVER_APPEAR_IN_LOGS"
    secret_user_prompt = "UNIQUE_USER_PROMPT_SHOULD_NEVER_APPEAR_IN_LOGS"
    secret_answer = "UNIQUE_ANSWER_TEXT_SHOULD_NEVER_APPEAR_IN_LOGS"
    client = _make_client(
        post_return=_FakeResponse(
            json_data=_ollama_body(f'{{"answer": "{secret_answer}", "suggested_questions": []}}')
        )
    )
    with _patched(client), caplog.at_level("INFO", logger="tlearn.ai_usage"):
        await _provider().generate_structured(
            system_prompt=secret_system_prompt,
            user_prompt=secret_user_prompt,
            response_model=_Answer,
        )

    assert secret_system_prompt not in caplog.text
    assert secret_user_prompt not in caplog.text
    assert secret_answer not in caplog.text


async def test_chat_timeout_still_raises_same_exception_type_after_instrumentation() -> None:
    """Regression: instrumentation must not change exception type, chaining,
    or message content of the pre-existing error path."""
    client = _make_client(post_side_effect=httpx.TimeoutException("timed out"))
    with _patched(client):
        with pytest.raises(OllamaChatError, match="timed out") as exc_info:
            await _provider().generate_structured(
                system_prompt="s", user_prompt="u", response_model=_Answer
            )

    assert isinstance(exc_info.value.__cause__, httpx.TimeoutException)


# --- LOCAL-AI-11C-7B / LOCAL-AI-11C-9B: integration between the real ---
# Speaking schema/rubric and generate_structured()'s json-parsing + Pydantic
# validation path. Reuses the mock helpers above (_make_client/_FakeResponse/
# _patched/_provider/_ollama_body); no real Ollama call. Confirms
# OllamaChatError's __cause__ keeps the original pydantic.ValidationError so
# a caller CAN inspect .errors() for diagnostics, even though
# generate_structured()'s own string message does not include that detail
# (see LOCAL-AI-11C-7 audit). Since LOCAL-AI-11C-9B, the response_model used
# in production is SpeakingEvaluationModelOutput (no overall_score/max_score
# field at all -- evaluate_speaking() computes those itself), not the public
# SpeakingEvaluation.

_VALID_RUBRIC_BREAKDOWN = [
    {"category": "content", "score": 40, "max_score": 40, "feedback": "Good topic coverage."},
    {"category": "grammar", "score": 25, "max_score": 25, "feedback": "No errors."},
    {"category": "vocabulary", "score": 20, "max_score": 20, "feedback": "Rich vocabulary."},
    {"category": "fluency", "score": 15, "max_score": 15, "feedback": "Coherent structure."},
]


def _valid_model_output_dict(**overrides) -> dict:
    base = {
        "rubric_breakdown": _VALID_RUBRIC_BREAKDOWN,
        "overall_feedback": "Overall solid attempt.",
        "grammar_notes": [],
        "vocabulary_notes": [],
        "fluency_notes": [],
        "corrected_version": "Corrected text.",
        "strengths": [],
        "suggestions": [],
    }
    base.update(overrides)
    return base


async def _assert_speaking_schema_violation(content: str) -> ValidationError:
    client = _make_client(post_return=_FakeResponse(json_data=_ollama_body(content)))
    with _patched(client):
        with pytest.raises(
            OllamaChatError, match="did not match the expected schema"
        ) as exc_info:
            await _provider().generate_structured(
                system_prompt="s",
                user_prompt="u",
                response_model=SpeakingEvaluationModelOutput,
            )
    cause = exc_info.value.__cause__
    assert isinstance(cause, ValidationError)
    return cause


async def test_speaking_malformed_json_syntax_raises_with_validation_error_cause() -> None:
    malformed = '{"rubric_breakdown": ['  # truncated, invalid JSON syntax
    cause = await _assert_speaking_schema_violation(malformed)
    errors = cause.errors()
    assert len(errors) == 1
    assert errors[0]["type"] == "json_invalid"


async def test_speaking_missing_required_field_raises_with_validation_error_cause() -> None:
    payload = _valid_model_output_dict()
    del payload["rubric_breakdown"]
    cause = await _assert_speaking_schema_violation(json.dumps(payload))
    errors = cause.errors()
    assert any(e["type"] == "missing" and "rubric_breakdown" in e["loc"] for e in errors)


async def test_speaking_invalid_category_raises_with_validation_error_cause() -> None:
    breakdown = [dict(item) for item in _VALID_RUBRIC_BREAKDOWN]
    breakdown[0]["category"] = "pronunciation"
    payload = _valid_model_output_dict(rubric_breakdown=breakdown)
    cause = await _assert_speaking_schema_violation(json.dumps(payload))
    errors = cause.errors()
    assert any(e["type"] == "literal_error" for e in errors)


async def test_speaking_wrong_max_score_for_category_raises_with_validation_error_cause() -> None:
    breakdown = [dict(item) for item in _VALID_RUBRIC_BREAKDOWN]
    breakdown[1]["max_score"] = 30  # grammar must be 25 (RUBRIC_MAX_SCORES)
    payload = _valid_model_output_dict(rubric_breakdown=breakdown)
    cause = await _assert_speaking_schema_violation(json.dumps(payload))
    errors = cause.errors()
    assert any(
        e["type"] == "value_error" and "max_score=25" in str(e["msg"]) for e in errors
    )


async def test_speaking_missing_category_raises_with_validation_error_cause() -> None:
    breakdown = [item for item in _VALID_RUBRIC_BREAKDOWN if item["category"] != "fluency"]
    payload = _valid_model_output_dict(rubric_breakdown=breakdown)
    cause = await _assert_speaking_schema_violation(json.dumps(payload))
    errors = cause.errors()
    assert any(
        e["type"] == "value_error" and "categories once each" in str(e["msg"])
        for e in errors
    )


async def test_speaking_model_output_succeeds_without_overall_score_or_max_score() -> None:
    """LOCAL-AI-11C-9B: the model-facing schema never requires overall_score
    or max_score -- a JSON body with exactly the required fields (no total
    at all) must parse and validate successfully."""
    payload = _valid_model_output_dict()
    client = _make_client(
        post_return=_FakeResponse(json_data=_ollama_body(json.dumps(payload)))
    )
    with _patched(client):
        result = await _provider().generate_structured(
            system_prompt="s", user_prompt="u", response_model=SpeakingEvaluationModelOutput
        )
    assert {item.category for item in result.rubric_breakdown} == {
        "content", "grammar", "vocabulary", "fluency",
    }


async def test_speaking_model_output_ignores_extraneous_overall_score_and_max_score() -> None:
    """LOCAL-AI-11C-9B: if the model still emits overall_score/max_score
    despite the prompt no longer requiring them (the prompt text itself is
    unchanged in this phase), those extra fields must be silently dropped by
    Pydantic's default extra="ignore" -- not an error, and not surfaced
    anywhere on the parsed result."""
    payload = _valid_model_output_dict(overall_score=12345, max_score=999)
    client = _make_client(
        post_return=_FakeResponse(json_data=_ollama_body(json.dumps(payload)))
    )
    with _patched(client):
        result = await _provider().generate_structured(
            system_prompt="s", user_prompt="u", response_model=SpeakingEvaluationModelOutput
        )
    assert not hasattr(result, "overall_score")
    assert not hasattr(result, "max_score")


async def test_speaking_validation_error_path_never_logs_anything(caplog) -> None:
    """Source-code finding from LOCAL-AI-11C-7: the `except ValidationError`
    branch in generate_structured() has no `logger` call at all (unlike the
    HTTP-error branches above it). This empirically confirms that absence —
    not just that secret content is absent, but that zero log records are
    emitted on this path — rather than relying on reading the source alone."""
    secret_system_prompt = "UNIQUE_SPEAKING_SYSTEM_PROMPT_SHOULD_NEVER_APPEAR_IN_LOGS"
    secret_user_prompt = "UNIQUE_SPEAKING_TRANSCRIPT_SHOULD_NEVER_APPEAR_IN_LOGS"
    secret_feedback = "UNIQUE_SPEAKING_FEEDBACK_TEXT_SHOULD_NEVER_APPEAR_IN_LOGS"
    breakdown = [item for item in _VALID_RUBRIC_BREAKDOWN if item["category"] != "fluency"]
    payload = _valid_model_output_dict(overall_feedback=secret_feedback, rubric_breakdown=breakdown)
    client = _make_client(
        post_return=_FakeResponse(json_data=_ollama_body(json.dumps(payload)))
    )
    with _patched(client), caplog.at_level("DEBUG", logger="tlearn.ai_usage"):
        with pytest.raises(OllamaChatError):
            await _provider().generate_structured(
                system_prompt=secret_system_prompt,
                user_prompt=secret_user_prompt,
                response_model=SpeakingEvaluationModelOutput,
            )

    assert secret_system_prompt not in caplog.text
    assert secret_user_prompt not in caplog.text
    assert secret_feedback not in caplog.text
    assert len(caplog.records) == 0


# --- §13: get_ollama_chat_provider() wires the Redis-backed limiter in production -------


async def test_direct_construction_without_limiter_kwarg_uses_in_memory_limiter() -> None:
    """Backward-compat guard: every pre-§13 test in this file constructs
    OllamaChatProvider via `_provider()` (no `limiter=`) and must keep
    getting the original, no-Redis-dependency in-memory limiter -- this
    makes that guarantee an explicit, named assertion rather than only an
    implicit side effect of the other tests still passing."""
    from app.services.ai.concurrency_limiter import ConcurrencyLimiter

    assert isinstance(_provider()._limiter, ConcurrencyLimiter)  # noqa: SLF001


async def test_get_ollama_chat_provider_factory_wires_real_redis_limiter() -> None:
    """The actual production singleton factory must construct a
    RedisConcurrencyLimiter (not the old in-memory one) -- verified against
    a real Redis connection, not a mock, since this is exactly the wiring
    that fixes the §12.1 combined-load defect."""
    import app.services.ai.ollama_chat_provider as mod
    from app.services.ai.redis_concurrency_limiter import RedisConcurrencyLimiter

    original_provider = mod._provider
    mod._provider = None  # force a fresh construction through the real factory path
    try:
        provider = mod.get_ollama_chat_provider()
        assert isinstance(provider._limiter, RedisConcurrencyLimiter)  # noqa: SLF001
        # Singleton: a second call must return the SAME provider/limiter,
        # not construct a second independent Redis limiter instance.
        assert mod.get_ollama_chat_provider() is provider
    finally:
        mod._provider = original_provider
