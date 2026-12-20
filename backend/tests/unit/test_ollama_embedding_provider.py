"""Unit tests for OllamaEmbeddingProvider — httpx.AsyncClient is always
mocked here; no real Ollama API call is ever made."""

import httpx
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.ai.embedding_provider import EmbeddingProvider
from app.services.ai.ollama_embedding_provider import (
    EXPECTED_DIMENSIONS,
    QUERY_PREFIX,
    OllamaEmbeddingError,
    OllamaEmbeddingProvider,
)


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


def _vector(dim: int = EXPECTED_DIMENSIONS, fill: float = 0.1) -> list[float]:
    return [fill] * dim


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
    return patch("app.services.ai.ollama_embedding_provider.httpx.AsyncClient", return_value=client)


def _provider() -> OllamaEmbeddingProvider:
    return OllamaEmbeddingProvider(base_url="http://host.docker.internal:11434", model="mxbai-embed-large", timeout=5.0)


# --- contract -------------------------------------------------------------------


def test_is_a_real_embedding_provider_subclass() -> None:
    assert isinstance(_provider(), EmbeddingProvider)


# --- query/document prefix (points 1, 2, 3) -------------------------------------


async def test_embed_query_adds_official_prefix_exactly_once() -> None:
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": _vector()}))
    with _patched(client):
        await _provider().embed_query("how do you spell your name?")

    sent_json = client.post.call_args.kwargs["json"]
    assert sent_json["prompt"] == QUERY_PREFIX + "how do you spell your name?"
    assert sent_json["prompt"].count(QUERY_PREFIX) == 1


async def test_embed_documents_do_not_get_any_prefix() -> None:
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": _vector()}))
    with _patched(client):
        await _provider().embed_documents(["grammar point: have / has"])

    sent_json = client.post.call_args.kwargs["json"]
    assert sent_json["prompt"] == "grammar point: have / has"
    assert QUERY_PREFIX not in sent_json["prompt"]


async def test_embed_documents_processes_multiple_texts_in_order() -> None:
    v1, v2, v3 = _vector(fill=0.1), _vector(fill=0.2), _vector(fill=0.3)
    client = _make_client(
        post_side_effect=[
            _FakeResponse(json_data={"embedding": v1}),
            _FakeResponse(json_data={"embedding": v2}),
            _FakeResponse(json_data={"embedding": v3}),
        ]
    )
    with _patched(client):
        result = await _provider().embed_documents(["first", "second", "third"])

    assert result == [v1, v2, v3]
    assert client.post.await_count == 3
    sent_prompts = [call.kwargs["json"]["prompt"] for call in client.post.call_args_list]
    assert sent_prompts == ["first", "second", "third"]


# --- dimension (points 4, 5, 6) -------------------------------------------------


async def test_embed_query_returns_1024_dimensions() -> None:
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": _vector()}))
    with _patched(client):
        result = await _provider().embed_query("a question")

    assert len(result) == 1024


async def test_embed_documents_returns_1024_dimensions_for_each() -> None:
    client = _make_client(
        post_side_effect=[
            _FakeResponse(json_data={"embedding": _vector()}),
            _FakeResponse(json_data={"embedding": _vector()}),
        ]
    )
    with _patched(client):
        result = await _provider().embed_documents(["doc one", "doc two"])

    assert all(len(v) == 1024 for v in result)


async def test_wrong_dimension_vector_is_rejected_not_padded_or_truncated() -> None:
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": _vector(dim=768)}))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="768-dim"):
            await _provider().embed_query("a question")


# --- EMBEDDING-09: finite-value validation (NaN / inf / non-numeric) -----------


async def test_vector_containing_nan_is_rejected() -> None:
    bad = _vector()
    bad[5] = float("nan")
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": bad}))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="non-finite or non-numeric"):
            await _provider().embed_query("a question")


async def test_vector_containing_positive_infinity_is_rejected() -> None:
    bad = _vector()
    bad[0] = float("inf")
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": bad}))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="non-finite or non-numeric"):
            await _provider().embed_query("a question")


async def test_vector_containing_negative_infinity_is_rejected() -> None:
    bad = _vector()
    bad[-1] = float("-inf")
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": bad}))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="non-finite or non-numeric"):
            await _provider().embed_query("a question")


async def test_vector_containing_non_numeric_element_is_rejected() -> None:
    bad = _vector()
    bad[3] = "not-a-number"
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": bad}))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="non-finite or non-numeric"):
            await _provider().embed_query("a question")


async def test_vector_containing_boolean_element_is_rejected() -> None:
    """bool is a subclass of int in Python — must still be rejected as not a
    legitimate embedding value."""
    bad = _vector()
    bad[0] = True
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": bad}))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="non-finite or non-numeric"):
            await _provider().embed_query("a question")


async def test_fully_valid_1024_dim_vector_with_finite_values_is_accepted() -> None:
    good = [float(i) / 1000 for i in range(EXPECTED_DIMENSIONS)]
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": good}))
    with _patched(client):
        result = await _provider().embed_query("a question")
    assert result == good
    assert len(result) == EXPECTED_DIMENSIONS


# --- empty/missing response (point 7) -------------------------------------------


async def test_missing_embedding_field_is_rejected() -> None:
    client = _make_client(post_return=_FakeResponse(json_data={}))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="missing the 'embedding' field"):
            await _provider().embed_query("a question")


async def test_empty_embedding_list_is_rejected() -> None:
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": []}))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="empty or not a list"):
            await _provider().embed_query("a question")


async def test_non_list_embedding_field_is_rejected() -> None:
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": "not-a-list"}))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="empty or not a list"):
            await _provider().embed_query("a question")


# --- HTTP / connection / timeout errors (points 8, 9, 10) -----------------------


async def test_http_status_error_is_wrapped() -> None:
    client = _make_client(post_return=_FakeResponse(status_code=500))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="HTTP 500"):
            await _provider().embed_query("a question")


async def test_connect_error_is_wrapped() -> None:
    client = _make_client(post_side_effect=httpx.ConnectError("refused"))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="Could not connect to Ollama"):
            await _provider().embed_query("a question")


async def test_timeout_is_wrapped() -> None:
    client = _make_client(post_side_effect=httpx.TimeoutException("timed out"))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="timed out"):
            await _provider().embed_query("a question")


async def test_generic_http_error_is_wrapped() -> None:
    client = _make_client(post_side_effect=httpx.HTTPError("boom"))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="request failed"):
            await _provider().embed_query("a question")


# --- malformed JSON / structure (point 11) --------------------------------------


async def test_invalid_json_response_is_rejected() -> None:
    client = _make_client(
        post_return=_FakeResponse(json_error=ValueError("Expecting value: line 1 column 1"))
    )
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="not valid JSON"):
            await _provider().embed_query("a question")


async def test_non_dict_json_response_is_rejected() -> None:
    client = _make_client(post_return=_FakeResponse(json_data=["unexpected", "list"]))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="not a JSON object"):
            await _provider().embed_query("a question")


# --- no fallback to OpenAI/Gemini (point 12) ------------------------------------


async def test_failure_propagates_and_never_falls_back_to_another_provider() -> None:
    with patch(
        "app.services.ai.openai_embedding_provider.get_embedding_provider",
        side_effect=AssertionError("must never be called by the Ollama provider"),
    ), patch(
        "app.services.ai.gemini_chat_provider.get_chat_provider",
        side_effect=AssertionError("must never be called by the Ollama provider"),
    ):
        client = _make_client(post_side_effect=httpx.ConnectError("refused"))
        with _patched(client):
            with pytest.raises(OllamaEmbeddingError):
                await _provider().embed_query("a question")
    # reaching here (no AssertionError raised) proves neither sibling
    # provider's factory was ever touched during the failure.


# --- empty input contract (point 13) --------------------------------------------


async def test_embed_documents_empty_list_short_circuits_without_http_call() -> None:
    client = _make_client()
    with _patched(client):
        result = await _provider().embed_documents([])

    assert result == []
    client.post.assert_not_called()


async def test_embed_query_empty_string_still_issues_a_request() -> None:
    """Decision (kept consistent with OpenAIEmbeddingProvider.embed_query,
    which only short-circuits on an empty LIST for embed_documents, never on
    an empty STRING for embed_query): an empty query string is not
    special-cased here either — it is sent to Ollama like any other string,
    and whatever Ollama does with it is surfaced as-is."""
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": _vector()}))
    with _patched(client):
        result = await _provider().embed_query("")

    client.post.assert_awaited_once()
    assert client.post.call_args.kwargs["json"]["prompt"] == QUERY_PREFIX
    assert len(result) == 1024


# --- payload shape sanity (verifies request, not just output) ------------------


async def test_request_targets_embeddings_endpoint_with_configured_model() -> None:
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": _vector()}))
    with _patched(client):
        await _provider().embed_query("a question")

    url = client.post.call_args.args[0]
    sent_json = client.post.call_args.kwargs["json"]
    assert url == "http://host.docker.internal:11434/api/embeddings"
    assert sent_json["model"] == "mxbai-embed-large"


# --- LOCAL-RAG-15C-8C: latency instrumentation ----------------------------------
# `time.monotonic` is safe to patch directly here: `httpx.AsyncClient` itself is
# replaced by a plain MagicMock (see `_patched`), so no real asyncio timer/event
# loop machinery is exercised during these calls -- the fake clock's side_effect
# list is consumed only by this module's own instrumentation calls.


async def test_embedding_timing_logged_on_success(caplog) -> None:
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": _vector()}))
    # Call order in the success path: total_start, http_start, http_wait_seconds,
    # total_seconds -- exactly 4 calls to time.monotonic().
    fake_times = iter([100.0, 100.1, 100.6, 100.7])
    with _patched(client), patch(
        "app.services.ai.ollama_embedding_provider.time.monotonic",
        side_effect=lambda: next(fake_times),
    ), caplog.at_level("INFO", logger="tlearn.ai_usage"):
        await _provider().embed_query("a question")

    timing_records = [
        r for r in caplog.records if r.getMessage().startswith("ollama_embedding_timing")
    ]
    assert len(timing_records) == 1
    model, base_url, http_wait_seconds, total_seconds = timing_records[0].args
    assert model == "mxbai-embed-large"
    assert base_url == "http://host.docker.internal:11434"
    assert http_wait_seconds == pytest.approx(0.5)
    assert total_seconds == pytest.approx(0.7)


async def test_embedding_timing_logged_on_timeout_and_exception_type_unchanged(caplog) -> None:
    client = _make_client(post_side_effect=httpx.TimeoutException("timed out"))
    # Call order in the timeout path: total_start, http_start, elapsed -- exactly
    # 3 calls to time.monotonic().
    fake_times = iter([100.0, 100.1, 100.3])
    with _patched(client), patch(
        "app.services.ai.ollama_embedding_provider.time.monotonic",
        side_effect=lambda: next(fake_times),
    ), caplog.at_level("WARNING", logger="tlearn.ai_usage"):
        with pytest.raises(OllamaEmbeddingError, match="timed out"):
            # one attempt on purpose: this test scripts the monotonic clock of ONE attempt (the retry policy has its own tests below)
            await OllamaEmbeddingProvider(base_url="http://host.docker.internal:11434", model="mxbai-embed-large", timeout=5.0, max_attempts=1).embed_query("a question")

    warning_records = [
        r for r in caplog.records if r.getMessage().startswith("ollama_embedding timeout")
    ]
    assert len(warning_records) == 1
    _model, _base_url, _timeout, elapsed_seconds = warning_records[0].args
    assert elapsed_seconds == pytest.approx(0.3)


async def test_embedding_timing_logs_never_contain_prompt_content(caplog) -> None:
    secret_prompt = "UNIQUE_TEST_PROMPT_SHOULD_NEVER_APPEAR_IN_LOGS"
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": _vector()}))
    with _patched(client), caplog.at_level("INFO", logger="tlearn.ai_usage"):
        await _provider().embed_query(secret_prompt)

    assert secret_prompt not in caplog.text
    assert QUERY_PREFIX not in caplog.text


async def test_embedding_timeout_still_raises_same_exception_type_after_instrumentation() -> None:
    """Regression: instrumentation must not change exception type, chaining,
    or message content of the pre-existing error path."""
    client = _make_client(post_side_effect=httpx.TimeoutException("timed out"))
    with _patched(client):
        with pytest.raises(OllamaEmbeddingError, match="timed out") as exc_info:
            await _provider().embed_query("a question")

    assert isinstance(exc_info.value.__cause__, httpx.TimeoutException)


# --- Master 4.1.1 (cold start): bounded retry after a TIMEOUT only --------------------------------------------------------------------


def _ok_response() -> _FakeResponse:
    return _FakeResponse(json_data={"embedding": _vector()})


async def test_timeout_then_success_makes_exactly_two_calls_and_returns_the_real_vector() -> None:
    client = _make_client(post_side_effect=[httpx.ReadTimeout("model still loading"), _ok_response()])
    with _patched(client):
        vec = await _provider().embed_query("a question")
    assert client.post.await_count == 2 and len(vec) == EXPECTED_DIMENSIONS


async def test_success_on_the_first_attempt_makes_exactly_one_call() -> None:
    client = _make_client(post_return=_ok_response())
    with _patched(client):
        await _provider().embed_query("a question")
    assert client.post.await_count == 1                     # a warm model is never asked twice


async def test_two_timeouts_raise_the_original_error_type_after_exactly_two_calls() -> None:
    client = _make_client(post_side_effect=httpx.ReadTimeout("still loading"))
    with _patched(client), pytest.raises(OllamaEmbeddingError, match="timed out"):
        await _provider().embed_query("a question")
    assert client.post.await_count == 2                     # bounded: never a third call


async def test_retry_is_logged_with_its_reason(caplog) -> None:
    client = _make_client(post_side_effect=[httpx.ReadTimeout("x"), _ok_response()])
    with _patched(client), caplog.at_level("WARNING", logger="tlearn.ai_usage"):
        await _provider().embed_query("a question")
    assert any(r.getMessage().startswith("ollama_embedding retry") and "reason=timeout" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("failure", [httpx.ConnectError("refused"), httpx.RemoteProtocolError("bad")])
async def test_connection_and_protocol_errors_are_never_retried(failure) -> None:
    client = _make_client(post_side_effect=failure)
    with _patched(client), pytest.raises(OllamaEmbeddingError):
        await _provider().embed_query("a question")
    assert client.post.await_count == 1                     # Ollama down is not a cold-start symptom: fail fast, no duplicate call


async def test_http_error_status_is_never_retried() -> None:
    client = _make_client(post_return=_FakeResponse(status_code=500))
    with _patched(client), pytest.raises(OllamaEmbeddingError):
        await _provider().embed_query("a question")
    assert client.post.await_count == 1


async def test_malformed_answer_is_never_retried_and_never_fabricated() -> None:
    client = _make_client(post_return=_FakeResponse(json_data={"embedding": [0.1, 0.2]}))   # wrong dimension
    with _patched(client), pytest.raises(OllamaEmbeddingError):
        await _provider().embed_query("a question")
    assert client.post.await_count == 1


async def test_max_attempts_is_configurable_and_never_below_one() -> None:
    client = _make_client(post_side_effect=httpx.ReadTimeout("x"))
    with _patched(client), pytest.raises(OllamaEmbeddingError):
        await OllamaEmbeddingProvider(base_url="http://x", model="m", timeout=1.0, max_attempts=0).embed_query("q")
    assert client.post.await_count == 1


def test_per_attempt_timeout_covers_a_measured_cold_model_load() -> None:
    from app.services.ai.ollama_embedding_provider import DEFAULT_MAX_ATTEMPTS, DEFAULT_TIMEOUT_SECONDS
    assert DEFAULT_TIMEOUT_SECONDS >= 40.0 and DEFAULT_MAX_ATTEMPTS == 2     # measured cold load: 15-19 s; the failing run needed more than 30 s
