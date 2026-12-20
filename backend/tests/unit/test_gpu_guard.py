"""Temperature limits of the single GPU: warning 80 C, hard stop 83 C. A simulated sensor; the same limits against the real worker and Ollama are exercised by the scratch thermal drill."""
import asyncio
import time
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.services.ai import gpu_guard as g
from app.services.ai.concurrency_limiter import ConcurrencyLimiter
from app.services.ai.ollama_chat_provider import OllamaChatError, OllamaChatProvider
from app.services.speaking.speaking_evaluation_service import SpeakingEvaluationModelOutput
from app.services.speaking.user_errors import AI_PAUSED_ERROR, AI_UNMONITORED_ERROR, user_safe_processing_error
from app.services.speaking_review.domain import failure_code_for


@pytest.fixture
def sensor(monkeypatch):
    """sensor(80, 79, 75): the readings, one after another; the last one repeats."""
    monkeypatch.setattr(g, "_active", True)
    monkeypatch.setattr(g, "_warned", False)
    monkeypatch.setattr(g, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(g, "_queue", asyncio.Lock())
    lim: dict = {}
    monkeypatch.setattr(g, "_scoring_limiter", lambda budget: lim.setdefault("l", ConcurrencyLimiter(name="t", max_concurrent=1, max_queued=10, max_queue_wait_seconds=budget)))

    def _set(*values):
        it = list(values)
        monkeypatch.setattr(g, "temperature", AsyncMock(side_effect=lambda: it.pop(0) if len(it) > 1 else it[0]))

    return _set


def test_the_limits_are_the_owners_and_are_not_settings():
    from app.core.config import Settings

    assert (g.WARN_C, g.STOP_C) == (80, 83) and g.RESUME_C < g.WARN_C
    assert [k for k in Settings.model_fields if "gpu" in k] == ["gpu_monitor_url"]
    assert [g.state_of(t) for t in (None, 79, 80, 82, 83)] == ["unmonitored", "ok", "warning", "warning", "stopped"]


async def test_below_the_warning_scoring_starts_at_once(sensor):
    sensor(79)
    t = time.monotonic()
    async with g.scoring_slot():
        pass
    assert time.monotonic() - t < 0.5


async def test_at_the_warning_scoring_waits_until_the_card_has_cooled(sensor, caplog):
    sensor(80, 79, 78, 70, 65)
    with caplog.at_level("WARNING"):
        async with g.scoring_slot():
            assert g.temperature.await_count >= 5
    assert "temperature warning: 80 C" in caplog.text


async def test_a_warning_reached_during_one_scoring_delays_the_next_although_the_sensor_has_dropped(sensor):
    """Measured on the real card: 82 C while generating, below 80 C the second it ends."""
    async def ollama():
        await asyncio.sleep(0.05)

    sensor(70, 82, 82, 79, 78, 70, 65)
    async with g.scoring_slot():
        await g.guarded(ollama())
    async with g.scoring_slot():
        assert g._warned is False and (await g.temperature()) == 65
    sensor(79)
    before = g.temperature.await_count
    async with g.scoring_slot():                             # 79 C without a warning: no wait
        pass
    assert g.temperature.await_count - before == 1


async def test_a_card_that_stays_hot_is_a_retryable_failure_not_an_endless_wait(sensor):
    sensor(81)
    with pytest.raises(g.ScoringBusy) as e:
        async with g.scoring_slot(budget=0.05):
            raise AssertionError("must not start")
    assert user_safe_processing_error(e.value) == AI_PAUSED_ERROR and failure_code_for(AI_PAUSED_ERROR) == "ai_unavailable"
    sensor(60)
    async with g.scoring_slot(budget=0.5):                   # the slot was given back
        pass


async def test_only_one_scoring_runs_at_a_time(sensor):
    sensor(60)
    running, peak = 0, 0

    async def one():
        nonlocal running, peak
        async with g.scoring_slot():
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.02)
            running -= 1

    await asyncio.gather(*(one() for _ in range(5)))
    assert peak == 1


async def test_losing_the_sensor_on_a_hot_card_is_not_cooling_down(sensor):
    """Found by the thermal drill: one missed reading ended the cooling wait and a scoring started on a hot card."""
    sensor(81, None, None, 78, 65)
    async with g.scoring_slot():
        assert g.temperature.await_count == 5                # went on only after the reading of 65 C


@pytest.mark.parametrize("readings", [(None,), (82, None)], ids=["cool or unknown card", "hot card"])
async def test_without_a_reading_no_scoring_starts_and_the_submission_can_be_retried(sensor, monkeypatch, caplog, readings):
    """Owner decision 2026-12-17: no reliable temperature, no new scoring."""
    monkeypatch.setattr(g, "LOST_SIGNAL_SECONDS", 0.1)
    sensor(*readings)
    for _ in range(2):                                       # every scoring, not only the first
        t = time.monotonic()
        with pytest.raises(g.GpuUnmonitored) as e:
            async with g.scoring_slot():
                raise AssertionError("must not start")
        assert time.monotonic() - t >= 0.1
    assert "the scoring is refused" in caplog.text
    assert user_safe_processing_error(e.value) == AI_UNMONITORED_ERROR and failure_code_for(AI_UNMONITORED_ERROR) == "ai_unavailable"
    sensor(60)
    async with g.scoring_slot(budget=0.5):                   # the monitor is back: the slot was given back and scoring goes on
        pass


async def test_a_monitor_that_comes_back_in_time_lets_the_scoring_start(sensor):
    sensor(None, None, 70)
    async with g.scoring_slot():
        assert g.temperature.await_count == 3


async def test_a_request_that_loses_the_sensor_is_cancelled_but_a_short_gap_is_not(sensor, monkeypatch):
    monkeypatch.setattr(g, "RUNNING_LOST_SIGNAL_SECONDS", 0.1)

    async def ollama(seconds):
        await asyncio.sleep(seconds)
        return "answer"

    sensor(60, None, None, 61)
    assert await g.guarded(ollama(0.05)) == "answer"
    sensor(60, None)
    t = time.monotonic()
    with pytest.raises(g.GpuUnmonitored):
        await g.guarded(ollama(30))
    assert time.monotonic() - t < 5


async def test_every_kind_of_scoring_is_refused_without_a_temperature_and_charges_nothing(sensor, monkeypatch):
    from types import SimpleNamespace

    from app.services.ai import grading_service
    from app.services.speaking import session_evaluation_service as ses
    from app.services.speaking.speaking_evaluation_service import _generate_with_bounded_retry

    sensor(None)
    quota = AsyncMock(side_effect=AssertionError("charged"))
    monkeypatch.setattr(grading_service, "check_and_increment_ai_quota", quota)
    monkeypatch.setattr(ses, "check_and_increment_ai_quota", quota)
    monkeypatch.setattr(ses, "_has_any_completed_learner_turn", lambda turns: True)
    provider = OllamaChatProvider(base_url="http://x", model="m")
    with patch("httpx.AsyncClient") as client:
        with pytest.raises(OllamaChatError):
            await grading_service.grade_writing(assignment=SimpleNamespace(), content_text="t", user_id="u", chat_provider=provider)
        with pytest.raises(OllamaChatError):
            await ses.evaluate_session(session=SimpleNamespace(user_id="u"), turns=[], chat_provider=provider)
        with pytest.raises(OllamaChatError) as e:            # also a Teacher's re-score, which does not go through the worker's slot
            await _generate_with_bounded_retry(provider, system_prompt="s", transcript_text="t", user_id="u")
    client.assert_not_called()
    assert isinstance(g.pause_of(e.value), g.GpuUnmonitored)


@pytest.mark.parametrize("body", [{"temperatureC": None}, {"temperatureC": 0}, {"temperatureC": 255}, {"temperatureC": "61"}, {"temperatureC": True}, {"other": 1}, [61]])
async def test_an_implausible_reading_is_no_reading(body):
    answer = httpx.Response(200, json=body, request=httpx.Request("GET", "http://x"))
    with patch("httpx.AsyncClient.get", AsyncMock(return_value=answer)):
        assert await g.temperature() is None


async def test_one_missed_answer_of_the_monitor_is_asked_again(monkeypatch):
    answers = [httpx.ReadTimeout("slow"), httpx.Response(200, json={"temperatureC": 71}, request=httpx.Request("GET", "http://x"))]
    with patch("httpx.AsyncClient.get", AsyncMock(side_effect=answers)):
        assert await g.temperature() == 71


async def test_submissions_are_scored_in_the_order_they_came(sensor):
    sensor(60)
    order = []

    async def one(i):
        async with g.scoring_slot():
            order.append(i)
            await asyncio.sleep(0.01)

    tasks = []
    for i in range(6):
        tasks.append(asyncio.create_task(one(i)))
        await asyncio.sleep(0)
    await asyncio.gather(*tasks)
    assert order == list(range(6))


async def test_a_queue_that_does_not_move_is_a_retryable_failure(sensor):
    sensor(60)
    async with g.scoring_slot():
        with pytest.raises(g.ScoringBusy):
            async with g.scoring_slot(budget=0.05):
                raise AssertionError("must not start")
    async with g.scoring_slot(budget=0.05):                  # nothing stays locked
        pass


async def test_the_format_retry_waits_for_a_hot_card(sensor):
    from app.services.ai.ollama_chat_provider import OllamaSchemaError
    from app.services.speaking.speaking_evaluation_service import _generate_with_bounded_retry

    seen = []

    class Provider:
        async def generate_structured(self, **_):
            seen.append(await g.temperature())
            if len(seen) == 1:
                g._observe(82)                               # the first answer heated the card and is malformed
                raise OllamaSchemaError("x", kind="schema", problems=[], raw_length=1)
            return "ok"

    sensor(79, 79, 72, 66, 65)
    assert await _generate_with_bounded_retry(Provider(), system_prompt="s", transcript_text="t", user_id="u") == "ok"
    assert seen == [79, 65]


async def test_no_request_is_sent_at_the_hard_stop(sensor):
    sensor(83)
    with patch("httpx.AsyncClient") as client, pytest.raises(OllamaChatError) as e:
        await OllamaChatProvider(base_url="http://x", model="m").generate_structured(system_prompt="s", user_prompt="u", response_model=SpeakingEvaluationModelOutput)
    client.assert_not_called()
    assert isinstance(g.pause_of(e.value), g.GpuTooHot) and user_safe_processing_error(e.value) == AI_PAUSED_ERROR


async def test_a_running_request_is_cancelled_at_the_hard_stop_but_not_at_82(sensor):
    cancelled = asyncio.Event()

    async def ollama():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    sensor(79, 81, 82, 83)
    with pytest.raises(g.GpuTooHot):
        await g.guarded(ollama())
    assert cancelled.is_set()

    async def quick():
        await asyncio.sleep(0.05)
        return "answer"

    sensor(82)
    assert await g.guarded(quick()) == "answer"


async def test_cancelling_the_job_cancels_the_request(sensor):
    sensor(60)
    seen = asyncio.Event()

    async def ollama():
        try:
            await asyncio.sleep(30)
        finally:
            seen.set()

    t = asyncio.create_task(g.guarded(ollama()))
    await asyncio.sleep(0.03)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert seen.is_set()


async def test_an_unreachable_monitor_is_unknown_never_safe_and_stops_every_request(monkeypatch, caplog):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "gpu_monitor_url", "http://127.0.0.1:9/")
    monkeypatch.setattr(g, "_active", True)
    monkeypatch.setattr(g, "_last_unknown_log", 0.0)
    with caplog.at_level("WARNING"):
        assert await g.temperature() is None
        with pytest.raises(g.GpuUnmonitored):
            await g.check_before_request()
    assert "temperature unknown" in caplog.text and g.state_of(None) == "unmonitored"


async def test_inactive_by_default_nothing_is_contacted(monkeypatch):
    monkeypatch.setattr(g, "_active", False)
    monkeypatch.setattr(g, "temperature", AsyncMock(side_effect=AssertionError("contacted")))

    async def call():
        return 1

    await g.check_before_request()
    async with g.scoring_slot():
        assert await g.guarded(call()) == 1


def test_at_most_one_ai_request_is_on_the_gpu_by_default():
    from app.core.config import Settings

    assert Settings.model_fields["ollama_chat_max_concurrent"].default == 1


# ------------------------------------------------------------------ the tutor, conversation replies, embeddings and the warm-up use the same card
class _Reply(SpeakingEvaluationModelOutput.__base__):
    answer: str


def _ollama(monkeypatch, *, lines=(), headers_after=0.0, line_after=0.0):
    """A streaming Ollama; returns what happened to the connection."""
    seen = {"requests": 0, "closed": 0}

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            for line in lines:
                await asyncio.sleep(line_after)
                yield (line + "\n").encode()

        async def aclose(self):
            seen["closed"] += 1

    async def handler(request):
        seen["requests"] += 1
        await asyncio.sleep(headers_after)
        return httpx.Response(200, stream=Body())

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return seen


async def _tutor():
    provider = OllamaChatProvider(base_url="http://x", model="m", limiter=ConcurrencyLimiter(name="s", max_concurrent=1, max_queued=1, max_queue_wait_seconds=1))
    return [x async for x in provider.stream_structured(system_prompt="s", user_prompt="u", response_model=_Reply)]


LINES = ['{"message": {"content": "{\\"answer\\": "}}', '{"message": {"content": "\\"hi\\"}"}, "done": true, "done_reason": "stop"}']


async def test_the_tutor_streams_normally_on_a_monitored_card(sensor, monkeypatch):
    sensor(60)
    seen = _ollama(monkeypatch, lines=LINES, headers_after=0.05, line_after=0.05)
    out = await _tutor()
    assert "".join(out[:-1]) == '{"answer": "hi"}' and out[-1].parsed.answer == "hi" and seen == {"requests": 1, "closed": 1}


@pytest.mark.parametrize(("readings", "cause"), [((None,), g.GpuUnmonitored), ((83,), g.GpuTooHot)])
async def test_tutor_conversation_embedding_and_warm_up_are_refused_without_a_safe_temperature(sensor, monkeypatch, readings, cause):
    from app.services.ai import model_warmup
    from app.services.ai.ollama_embedding_provider import OllamaEmbeddingError, OllamaEmbeddingProvider

    sensor(*readings)
    seen = _ollama(monkeypatch)
    monkeypatch.setattr(model_warmup, "_active", True)
    monkeypatch.setattr(model_warmup, "loaded_models", AsyncMock(return_value=[]))
    with pytest.raises(OllamaChatError) as e:
        await _tutor()
    assert isinstance(g.pause_of(e.value), cause)
    with pytest.raises(OllamaChatError) as e:                # conversation replies: no scoring marker exists any more
        await OllamaChatProvider(base_url="http://x", model="m").generate_structured(system_prompt="s", user_prompt="u", response_model=_Reply)
    assert isinstance(g.pause_of(e.value), cause)
    for call in (OllamaEmbeddingProvider().embed_query("q"), OllamaEmbeddingProvider().embed_documents(["a", "b"])):
        with pytest.raises(OllamaEmbeddingError) as e:
            await call
        assert isinstance(g.pause_of(e.value), cause)
    assert await model_warmup.ensure_model_ready() is False
    assert seen["requests"] == 0


@pytest.mark.parametrize("wait", ["the prompt is being read", "between two pieces", "a steady stream"])
@pytest.mark.parametrize(("then", "cause"), [(83, g.GpuTooHot), (None, g.GpuUnmonitored)])
async def test_a_running_tutor_answer_is_cut_off_and_its_connection_closed(sensor, monkeypatch, wait, then, cause):
    monkeypatch.setattr(g, "RUNNING_LOST_SIGNAL_SECONDS", 0.1)
    sensor(60, then)
    piece = '{"message": {"content": "x"}}'
    seen = _ollama(monkeypatch, **{"the prompt is being read": {"headers_after": 30}, "between two pieces": {"lines": [piece] * 2, "line_after": 30},
                                   "a steady stream": {"lines": [piece] * 5000, "line_after": 0.002}}[wait])
    t = time.monotonic()
    with pytest.raises(OllamaChatError) as e:
        await _tutor()
    assert isinstance(g.pause_of(e.value), cause) and time.monotonic() - t < 3
    assert seen["closed"] == (0 if wait == "the prompt is being read" else 1)      # no response existed yet in the first case: the request itself was cancelled


async def test_a_running_embedding_is_cancelled_at_the_hard_stop(sensor, monkeypatch):
    from app.services.ai.ollama_embedding_provider import OllamaEmbeddingError, OllamaEmbeddingProvider

    sensor(60, 83)
    _ollama(monkeypatch, headers_after=30)
    t = time.monotonic()
    with pytest.raises(OllamaEmbeddingError) as e:
        await OllamaEmbeddingProvider().embed_query("q")
    assert isinstance(g.pause_of(e.value), g.GpuTooHot) and time.monotonic() - t < 3


def test_no_module_reaches_ollamas_gpu_endpoints_without_the_guard():
    """A new client of /api/chat, /api/generate or /api/embed* must go through the guard."""
    import pathlib
    import re

    app = pathlib.Path(g.__file__).parents[2]
    clients = {p.relative_to(app).as_posix(): p.read_text(encoding="utf-8") for p in app.rglob("*.py")}
    clients = {f: s for f, s in clients.items() if re.search(r'\}/api/(chat|generate|embed)', s)}
    assert set(clients) == {"services/ai/ollama_chat_provider.py", "services/ai/ollama_embedding_provider.py", "services/ai/model_warmup.py"}
    for f, s in clients.items():
        assert "check_before_request()" in s and len(re.findall(r'\}/api/(?:chat|generate|embed)', s)) <= len(re.findall(r"gpu_guard\.guarded\(", s)), f
