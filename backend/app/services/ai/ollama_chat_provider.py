"""Ollama implementation of ChatProvider — originally wired in to route only
AI Tutor's answer generation to a local model (LOCAL-CHAT-01). Since then,
two more call sites were migrated the same way, each passing this
provider explicitly rather than through any shared default:
Writing grading (`assignment_service.submit_writing`, LOCAL-AI-05A) and
Speaking evaluation's production pipeline (`speaking/pipeline.py`,
LOCAL-AI-11C-3). `evaluate_speaking()`, `grade_writing()`, and
`chat_service.send_chat_message()` all previously defaulted to
`GeminiChatProvider`/this module's sibling when their own chat-provider
argument was omitted; the 2026-10-28 provider-hardening round removed
those defaults (all three arguments are now required, raising `TypeError`
if omitted) since every production call site already passed this
`OllamaChatProvider` explicitly.

Config note: base URL/model ARE configurable via
`OLLAMA_CHAT_BASE_URL`/`OLLAMA_CHAT_MODEL` (see `app/core/config.py`) —
unlike `ollama_embedding_provider.py`'s deliberately hardcoded defaults.
This is an intentional difference for this phase, per the explicit
requirement that chat routing be environment-configurable the same way
the project's other provider settings already are.

Structured output: uses Ollama's `/api/chat` with `format=<json schema>`
and `think=False`. `think=False` is hardcoded (not configurable) because
disabling it was the result of a direct real-latency comparison done
earlier against this exact model (qwen3:8b): ~0.66-5s with `think=False`
vs ~12-17s with the default "thinking" mode for the same prompt, both
still producing valid, schema-conformant JSON — not a guess.

Timeout: local LLM generation is slower than embedding, so this provider
defaults to a longer timeout than `ollama_embedding_provider.py`.

Concurrency limiter (AI_PROVIDER_DEPENDENCY_AUDIT.md §10-§13): every call
to `generate_structured()` acquires a slot from `self._limiter` before the
real Ollama HTTP call, and releases it unconditionally (success,
exception, or cancellation). As of §13, `get_ollama_chat_provider()`
(the production singleton factory, below) injects a Redis-backed
`RedisConcurrencyLimiter` (`redis_concurrency_limiter.py`) — a single
TOTAL budget shared across every process that calls it (AI Tutor chat +
Writing grading in `api`, Speaking evaluation in `worker`). This replaced
a per-process in-memory limiter after a real combined-load test proved
the per-process version insufficient: 2/3 real Speaking submissions still
hit the raw 60s Ollama timeout when `api` and `worker` were both loaded
at once, because neither process's own limiter could see the other's
load. Direct construction of this class (every existing test, and any
future direct caller that omits `limiter=`) still gets the OLD in-memory
`concurrency_limiter.ConcurrencyLimiter` — per-process, no Redis
dependency — so no existing test needed to change; only
`get_ollama_chat_provider()` was updated to pass the new one explicitly.
Both limiter implementations raise `ConcurrencyLimitExceededError` (or,
for the Redis one, its `RedisSemaphoreUnavailableError` subclass when
Redis itself is unreachable — fail closed, never a silent fallback to the
in-memory limiter) on overload, re-raised here as `OllamaChatError` — the
exact exception type every existing call site (`chat.py`'s
`except OllamaChatError`, `speaking/pipeline.py`'s broad
`except Exception`, `assignment_service.submit_writing`'s unhandled-
exception path) already handles, so no route/task needed to change to
get a real, honest overload response instead of an unbounded pile-up.
"""

import logging
import time
from collections.abc import AsyncIterator
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.core.config import get_settings
from app.services.ai.chat_provider import ChatProvider
from app.services.ai import gpu_guard
from app.services.ai.concurrency_limiter import ConcurrencyLimitExceededError, ConcurrencyLimiter
from app.services.ai.redis_concurrency_limiter import RedisConcurrencyLimiter

logger = logging.getLogger("tlearn.ai_usage")

T = TypeVar("T", bound=BaseModel)

DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_CONCURRENT = 5
DEFAULT_MAX_QUEUED = 10
DEFAULT_QUEUE_WAIT_SECONDS = 20.0


class OllamaChatError(RuntimeError):
    """Raised for any Ollama chat failure: HTTP error, connection error,
    timeout, invalid JSON, missing/empty content, a response that doesn't
    validate against the requested response_model, OR the concurrency
    limiter rejecting the request (queue full / queue wait exceeded —
    see module docstring). Never caught internally to fabricate an
    answer, and never triggers a fallback to another provider."""


class OllamaSchemaError(OllamaChatError):
    """The model answered, but its output is not a valid `response_model` object (Round 9). Subclass of OllamaChatError, so every existing handler keeps working.

    `kind` is one of: "invalid_json" (not parseable JSON: prose, broken syntax, truncated text), "truncated" (Ollama reported done_reason=length), "schema" (valid JSON that violates the
    schema or its validators, e.g. a duplicate rubric category). `problems` are short, content-free descriptions (field path + rule), safe to log. `raw_length` is only a size.
    The raw model text is deliberately NOT stored on the exception: it may contain learner text and nothing downstream needs it."""

    def __init__(self, message: str, *, kind: str, problems: list[str], raw_length: int) -> None:
        super().__init__(message)
        self.kind = kind
        self.problems = problems
        self.raw_length = raw_length


def _schema_problems(exc: ValidationError) -> list[str]:
    out = []
    for e in exc.errors()[:6]:
        loc = ".".join(str(x) for x in e.get("loc", ()))
        out.append(f"{loc or 'root'}: {e.get('type', 'error')}")
    return out


class OllamaChatProvider(ChatProvider):
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        max_queued: int = DEFAULT_MAX_QUEUED,
        max_queue_wait_seconds: float = DEFAULT_QUEUE_WAIT_SECONDS,
        limiter: ConcurrencyLimiter | RedisConcurrencyLimiter | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout
        # `limiter=None` (every existing caller/test) keeps the original,
        # per-process, no-Redis-dependency in-memory limiter exactly as
        # before -- only `get_ollama_chat_provider()` below passes an
        # explicit Redis-backed one. See module docstring.
        self._limiter = limiter or ConcurrencyLimiter(
            name=f"ollama_chat[{model}]",
            max_concurrent=max_concurrent,
            max_queued=max_queued,
            max_queue_wait_seconds=max_queue_wait_seconds,
        )

    def stream_structured(self, **kwargs):
        """Round 17: real token streaming (see `_stream_structured`). An async generator of str pieces, then one StreamDone."""
        return _stream_structured(self, **kwargs)

    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        user_id: str | None = None,
        options: dict[str, object] | None = None,
    ) -> T:
        # LOCAL-AI-12E: `options` is an Ollama-specific extension, not part
        # of the shared `ChatProvider` ABC (Gemini has no equivalent
        # concept) -- deliberately additive and optional. Every existing
        # call site (AI Tutor default mode, Writing grading, Speaking
        # evaluation) omits it, so `payload` is byte-for-byte identical to
        # before for all of them. No call site in this phase actually
        # passes a value yet (e.g. `num_ctx` for full-lesson summarization)
        # -- the real Ollama runtime default for `num_ctx`/`num_predict`
        # when omitted has not been verified without a real inference call,
        # which is out of scope here (see LOCAL-AI-12E Phase 2 report); this
        # parameter only provides the interface for a future, evidence-based
        # value once that's measured.
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        payload: dict[str, object] = {
            "model": self._model,
            "messages": messages,
            "format": response_model.model_json_schema(),
            "think": False,
            "stream": False,
        }
        if get_settings().ollama_chat_keep_alive:
            payload["keep_alive"] = get_settings().ollama_chat_keep_alive
        if options:
            payload["options"] = options

        # Concurrency limiter: acquired BEFORE the network call below, so a
        # queued/rejected request never touches httpx or Ollama at all.
        # ConcurrencyLimitExceededError (queue full, or queue-wait exceeded)
        # is translated to OllamaChatError here -- the one exception type
        # every existing call site already handles (chat.py's 503 mapping,
        # speaking/pipeline.py's broad except, submit_writing's unhandled-
        # exception path) -- so no caller needed to change.
        try:
            async with self._limiter.acquire():
                # LOCAL-RAG-15C-8C: `total_start` brackets this whole method;
                # `http_wait_seconds` (below) brackets only the
                # `client.post()` call itself -- deliberately NOT called
                # "inference time", since it still includes network transit
                # and whatever Ollama does before replying (which may
                # include model loading), none of which this process can
                # separate out from actual generation time.
                await gpu_guard.check_before_request()
                total_start = time.monotonic()
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    http_start = time.monotonic()
                    try:
                        response = await gpu_guard.guarded(client.post(f"{self._base_url}/api/chat", json=payload))
                    except httpx.TimeoutException as exc:
                        elapsed = time.monotonic() - total_start
                        # LOCAL-AI-12E Phase 4I-B: diagnostic metadata only --
                        # never the prompt/context/answer text itself.
                        # `message_chars_total` is a character COUNT (sum of
                        # len() over each message's `content`), not the
                        # content. `options_sent` is logged exactly as it was
                        # placed into `payload` (None if the caller passed no
                        # `options` at all) -- this is the value SENT, never a
                        # guess at Ollama's effective runtime num_ctx (that
                        # can only be measured via a separate /api/ps call,
                        # out of scope for this log line). `exception_type`
                        # captures the concrete subclass (e.g.
                        # ReadTimeout/ConnectTimeout), since the `except`
                        # clause above only names the shared parent
                        # `httpx.TimeoutException`.
                        message_chars_total = sum(len(m["content"]) for m in messages)
                        logger.warning(
                            "ollama_chat timeout model=%s base_url=%s timeout_seconds=%s "
                            "elapsed_seconds=%.3f exception_type=%s think_sent=%s "
                            "options_sent=%s message_chars_total=%d",
                            self._model,
                            self._base_url,
                            self._timeout,
                            elapsed,
                            type(exc).__name__,
                            payload["think"],
                            payload.get("options"),
                            message_chars_total,
                        )
                        raise OllamaChatError(
                            f"Ollama chat request timed out after {self._timeout}s"
                        ) from exc
                    except httpx.ConnectError as exc:
                        elapsed = time.monotonic() - total_start
                        logger.warning(
                            "ollama_chat connect_error model=%s base_url=%s elapsed_seconds=%.3f",
                            self._model, self._base_url, elapsed,
                        )
                        raise OllamaChatError(
                            f"Could not connect to Ollama at {self._base_url}"
                        ) from exc
                    except httpx.HTTPError as exc:
                        elapsed = time.monotonic() - total_start
                        logger.warning(
                            "ollama_chat http_error model=%s base_url=%s error=%s elapsed_seconds=%.3f",
                            self._model, self._base_url, type(exc).__name__, elapsed,
                        )
                        raise OllamaChatError(f"Ollama chat request failed: {exc}") from exc
                    http_wait_seconds = time.monotonic() - http_start

                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    logger.warning(
                        "ollama_chat bad_status model=%s status=%s", self._model, response.status_code
                    )
                    raise OllamaChatError(
                        f"Ollama returned HTTP {response.status_code} for model {self._model!r}"
                    ) from exc

                try:
                    body = response.json()
                except ValueError as exc:
                    raise OllamaChatError("Ollama response was not valid JSON") from exc

                if not isinstance(body, dict) or not isinstance(body.get("message"), dict):
                    raise OllamaChatError("Ollama response is missing the 'message' field")

                content = body["message"].get("content")
                if not isinstance(content, str) or not content:
                    raise OllamaChatError(
                        "Ollama response 'message.content' is empty or not a string"
                    )

                try:
                    parsed = response_model.model_validate_json(content)
                except ValidationError as exc:
                    problems = _schema_problems(exc)
                    if body.get("done_reason") == "length":
                        kind = "truncated"
                    elif any(p.endswith(("json_invalid", "json_type")) for p in problems):
                        kind = "invalid_json"
                    else:
                        kind = "schema"
                    # For a "schema" failure the model's own validator message (e.g. which rubric category was duplicated) is part of the content-free description.
                    detail = "; ".join(str(e.get("msg", ""))[:160] for e in exc.errors()[:2]) if kind == "schema" else ""
                    raise OllamaSchemaError(
                        f"Ollama returned output that did not match the expected schema ({response_model.__name__}; {kind}).",
                        kind=kind, problems=problems + ([detail] if detail else []), raw_length=len(content),
                    ) from exc

                total_seconds = time.monotonic() - total_start
                _log_usage(
                    model=self._model,
                    user_id=user_id,
                    body=body,
                    http_wait_seconds=http_wait_seconds,
                    total_seconds=total_seconds,
                )
                return parsed
        except gpu_guard.GpuPaused as exc:
            raise OllamaChatError("AI paused to protect the GPU") from exc
        except ConcurrencyLimitExceededError as exc:
            # `max_concurrent`/`max_queued` are plain sync attributes on
            # both limiter implementations (in-memory and Redis-backed) --
            # live in-flight/waiting counts are NOT read here, since the
            # Redis-backed limiter only exposes those via async methods
            # (`get_in_flight_count`/`get_waiting_count`, test/benchmark-only)
            # and a log line must stay synchronous; `exc`'s own message
            # already carries the real-time detail that mattered at the
            # moment it was raised (see both limiter modules).
            logger.warning(
                "ollama_chat overloaded model=%s base_url=%s max_concurrent=%d max_queued=%d "
                "reason=%s",
                self._model,
                self._base_url,
                self._limiter.max_concurrent,
                self._limiter.max_queued,
                exc,
            )
            raise OllamaChatError(str(exc)) from exc


class StreamDone:
    """Last item of `OllamaChatProvider.stream_structured`: the complete, validated object plus usage metadata (no content)."""

    def __init__(self, parsed: BaseModel, *, first_token_seconds: float | None, total_seconds: float, model: str, eval_count: object, done_reason: object) -> None:
        self.parsed = parsed
        self.first_token_seconds = first_token_seconds
        self.total_seconds = total_seconds
        self.model = model
        self.eval_count = eval_count
        self.done_reason = done_reason


async def _next_line(lines: AsyncIterator[str]) -> str | None:
    return await anext(lines, None)


async def _stream_structured(
    provider: "OllamaChatProvider",
    *,
    system_prompt: str,
    user_prompt: str,
    response_model: type[T],
    user_id: str | None = None,
    options: dict[str, object] | None = None,
):
    """Round 17: REAL streaming from Ollama's /api/chat (`stream: true`), same model, same JSON schema, same `think=False`, same Redis concurrency
    limiter as `generate_structured`. Yields raw content pieces (str) exactly as Ollama produces them, then ONE `StreamDone` with the parsed object.

    * Deadline: the whole generation must finish within the provider timeout (60 s, the same budget the non-streaming tutor has); additionally
      httpx's read timeout aborts a stream that goes silent.
    * Cancellation: if the consumer stops (client disconnected, user pressed Stop), leaving the `async with` blocks closes the HTTP connection to
      Ollama, which aborts the generation, and releases the concurrency slot. Nothing keeps running in the background.
    * Errors are OllamaChatError / OllamaSchemaError, exactly like the non-streaming call; nothing is fabricated or retried silently."""
    import json as _json

    payload: dict[str, object] = {
        "model": provider._model,
        "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
        "format": response_model.model_json_schema(),
        "think": False,
        "stream": True,
    }
    if options:
        payload["options"] = options
    try:
        async with provider._limiter.acquire():
            await gpu_guard.check_before_request()
            start = last_check = last_reading = time.monotonic()
            deadline = start + provider._timeout
            first_token: float | None = None
            content_parts: list[str] = []
            final: dict = {}
            try:
                async with httpx.AsyncClient(timeout=provider._timeout) as client:
                    request = client.stream("POST", f"{provider._base_url}/api/chat", json=payload)
                    response = await gpu_guard.guarded(request.__aenter__())      # Ollama answers only after it has read the whole prompt: the GPU already works, so this wait is watched too
                    try:
                        if response.status_code != 200:
                            await response.aread()
                            logger.warning("ollama_chat_stream bad_status model=%s status=%s", provider._model, response.status_code)
                            raise OllamaChatError(f"Ollama returned HTTP {response.status_code} for model {provider._model!r}")
                        lines = response.aiter_lines()
                        while (line := await gpu_guard.guarded(_next_line(lines), last_reading)) is not None:
                            if time.monotonic() > deadline:
                                logger.warning("ollama_chat_stream deadline model=%s timeout_seconds=%s", provider._model, provider._timeout)
                                raise OllamaChatError(f"Ollama chat stream exceeded {provider._timeout}s")
                            if time.monotonic() - last_check > gpu_guard.POLL_SECONDS:
                                last_check = time.monotonic()
                                last_reading = await gpu_guard.check_running(last_reading)      # leaving the stream closes the connection, which stops the generation
                            if not line.strip():
                                continue
                            try:
                                obj = _json.loads(line)
                            except ValueError as exc:
                                raise OllamaChatError("Ollama stream line was not valid JSON") from exc
                            if obj.get("error"):
                                raise OllamaChatError("Ollama reported an error while streaming")
                            piece = (obj.get("message") or {}).get("content") or ""
                            if piece:
                                if first_token is None:
                                    first_token = time.monotonic() - start
                                content_parts.append(piece)
                                yield piece
                            if obj.get("done"):
                                final = obj
                                break
                    finally:
                        await request.__aexit__(None, None, None)
            except httpx.TimeoutException as exc:
                logger.warning("ollama_chat_stream timeout model=%s exception_type=%s", provider._model, type(exc).__name__)
                raise OllamaChatError(f"Ollama chat stream timed out after {provider._timeout}s") from exc
            except httpx.ConnectError as exc:
                raise OllamaChatError(f"Could not connect to Ollama at {provider._base_url}") from exc
            except httpx.HTTPError as exc:
                raise OllamaChatError(f"Ollama chat stream failed: {type(exc).__name__}") from exc
            if not final:
                raise OllamaChatError("Ollama stream ended before it was complete")
            content = "".join(content_parts)
            if not content:
                raise OllamaChatError("Ollama stream produced no content")
            try:
                parsed = response_model.model_validate_json(content)
            except ValidationError as exc:
                problems = _schema_problems(exc)
                kind = "truncated" if final.get("done_reason") == "length" else (
                    "invalid_json" if any(p.endswith(("json_invalid", "json_type")) for p in problems) else "schema")
                raise OllamaSchemaError(
                    f"Ollama returned output that did not match the expected schema ({response_model.__name__}; {kind}).",
                    kind=kind, problems=problems, raw_length=len(content),
                ) from exc
            total = time.monotonic() - start
            logger.info(
                "ai_usage endpoint=chat_stream provider=ollama model=%s user_id=%s prompt_tokens=%s output_tokens=%s "
                "first_token_seconds=%s total_seconds=%.3f done_reason=%s",
                provider._model, user_id, final.get("prompt_eval_count"), final.get("eval_count"),
                f"{first_token:.3f}" if first_token is not None else None, total, final.get("done_reason"),
            )
            yield StreamDone(parsed, first_token_seconds=first_token, total_seconds=total, model=provider._model,
                             eval_count=final.get("eval_count"), done_reason=final.get("done_reason"))
    except gpu_guard.GpuPaused as exc:
        raise OllamaChatError("AI paused to protect the GPU") from exc
    except ConcurrencyLimitExceededError as exc:
        logger.warning("ollama_chat_stream overloaded model=%s reason=%s", provider._model, exc)
        raise OllamaChatError(str(exc)) from exc


async def require_gpu_for_scoring() -> None:
    """For scorings that start outside the worker's queue: refuses before the daily quota is charged."""
    try:
        await gpu_guard.check_before_request()
    except gpu_guard.GpuPaused as exc:
        raise OllamaChatError("AI paused to protect the GPU") from exc


def _log_usage(
    *,
    model: str,
    user_id: str | None,
    body: dict,
    http_wait_seconds: float,
    total_seconds: float,
) -> None:
    # LOCAL-AI-12E Phase 4I-B: done_reason/done are read via body.get(...)
    # exactly like prompt_eval_count/eval_count above -- None (logged as the
    # literal string "None") if Ollama's response doesn't include them, same
    # as the two pre-existing fields. Never raises if either is absent.
    logger.info(
        "ai_usage endpoint=chat provider=ollama model=%s user_id=%s "
        "prompt_tokens=%s output_tokens=%s http_wait_seconds=%.3f total_seconds=%.3f "
        "done_reason=%s done=%s",
        model,
        user_id,
        body.get("prompt_eval_count"),
        body.get("eval_count"),
        http_wait_seconds,
        total_seconds,
        body.get("done_reason"),
        body.get("done"),
    )


_provider: ChatProvider | None = None


def get_ollama_chat_provider() -> ChatProvider:
    global _provider
    if _provider is None:
        settings = get_settings()
        # Local import: keeps a plain `redis` dependency out of every other
        # importer of this module (e.g. any test that only needs the
        # in-memory-limiter construction path never needs a real/fake redis
        # client in scope).
        from app.core.rate_limit import get_redis

        redis_limiter = RedisConcurrencyLimiter(
            redis=get_redis(),
            name=settings.ollama_redis_semaphore_name,
            max_concurrent=settings.ollama_chat_max_concurrent,
            max_queued=settings.ollama_chat_max_queued,
            max_queue_wait_seconds=settings.ollama_chat_queue_wait_seconds,
            lease_seconds=settings.ollama_semaphore_lease_seconds,
            renew_interval_seconds=settings.ollama_semaphore_renew_interval_seconds,
            poll_interval_seconds=settings.ollama_semaphore_poll_interval_seconds,
        )
        _provider = OllamaChatProvider(
            base_url=settings.ollama_chat_base_url,
            model=settings.ollama_chat_model,
            limiter=redis_limiter,
        )
    return _provider
