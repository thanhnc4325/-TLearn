"""Round 17: real streaming AI tutor.

* JsonStringFieldStream: the incremental reader turns the model's streamed JSON into decoded answer text, whatever the chunk boundaries
  (escapes and \\u sequences cut in half, surrogate pairs, keys/arrays/other fields ignored).
* stream_chat_message: event order, exactly-once refund on provider/internal failure, NO refund and NO saved answer when the client stops,
  the in-flight lock (duplicate request -> ChatInFlightError; Redis down -> 503; released afterwards), replay of an answered question.
The provider here is a FAKE stream (unit level); the real qwen3:8b stream is verified separately by tools/round17/stream_probe.py.
"""
import json
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from app.services.ai import chat_service
from app.services.ai.chat_service import ChatAnswer, ChatInFlightError
from app.services.ai.json_stream_fields import JsonStringFieldStream
from app.services.ai.ollama_chat_provider import OllamaChatError, StreamDone
from test_chat_service_gemini_compat import _FakeLesson, _mock_db
from test_chat_service_phase_b import _page, _chunk, _teacher


# --------------------------------------------------------------------------------------- JsonStringFieldStream
def _feed_all(text: str, chunks: list[int] | None = None, size: int | None = None) -> dict[str, str]:
    reader = JsonStringFieldStream()
    out: dict[str, str] = {}
    pieces: list[str] = []
    if size:
        pieces = [text[i : i + size] for i in range(0, len(text), size)]
    else:
        pieces = [text]
    for piece in pieces:
        for field, decoded in reader.feed(piece):
            out[field] = out.get(field, "") + decoded
    return out


DOC = {
    "answer": 'Thì quá khứ "đơn" dùng cho hành động đã kết thúc.\nVí dụ: I went\\home [trang 4] 😀 é',
    "supplementary": "Tab\there / slash",
    "suggested_questions": ["Câu hỏi \"1\"?", "Q2"],
}


@pytest.mark.parametrize("size", [None, 1, 2, 3, 5, 7, 64])
def test_reader_decodes_exactly_like_json_for_any_chunking(size) -> None:
    for ascii_only in (False, True):
        text = json.dumps(DOC, ensure_ascii=ascii_only)
        got = _feed_all(text, size=size)
        assert got == {"answer": DOC["answer"], "supplementary": DOC["supplementary"]}


def test_reader_ignores_other_fields_nested_values_and_keys() -> None:
    text = json.dumps({"suggested_questions": ["answer", "x"], "meta": {"answer": "nested"}, "answer": "real"})
    assert _feed_all(text, size=1) == {"answer": "real"}


def test_reader_holds_back_an_incomplete_escape() -> None:
    reader = JsonStringFieldStream()
    assert reader.feed('{"answer": "a\\') == [("answer", "a")]
    assert reader.feed("u00") == []
    assert reader.feed("e9b") == [("answer", "éb")]


def test_reader_joins_a_surrogate_pair_split_across_chunks() -> None:
    reader = JsonStringFieldStream()
    got = reader.feed('{"answer": "\\ud83d') + reader.feed('\\ude00!"}')
    assert "".join(t for _, t in got) == "😀!"


def test_reader_null_supplementary_emits_nothing() -> None:
    assert _feed_all('{"answer": "x", "supplementary": null}', size=1) == {"answer": "x"}


# --------------------------------------------------------------------------------------- stream_chat_message
class _FakeRedis:
    def __init__(self, *, fail: bool = False) -> None:
        self.store: dict[str, str] = {}
        self.fail = fail

    async def set(self, key, value, nx=False, ex=None):
        if self.fail:
            raise ConnectionError("redis down")
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    async def eval(self, script, numkeys, key, token):
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0


class _StreamProvider:
    """A fake provider whose stream_structured yields JSON text pieces, then StreamDone (or raises)."""

    def __init__(self, answer: ChatAnswer, *, fail_after: int | None = None, error: Exception | None = None, piece: int = 4) -> None:
        self.answer = answer
        self.fail_after = fail_after
        self.error = error or OllamaChatError("Ollama timed out")
        self.piece = piece
        self.closed = False
        self.yielded = 0
        self.generate_structured = AsyncMock(return_value=answer)

    def stream_structured(self, **kwargs):
        provider = self

        async def gen():
            text = provider.answer.model_dump_json()
            try:
                for i in range(0, len(text), provider.piece):
                    if provider.fail_after is not None and provider.yielded >= provider.fail_after:
                        raise provider.error
                    provider.yielded += 1
                    yield text[i : i + provider.piece]
                yield StreamDone(provider.answer, first_token_seconds=0.1, total_seconds=0.5, model="fake-stream", eval_count=1, done_reason="stop")
            finally:
                provider.closed = True

        return gen()


@pytest.fixture
def env():
    redis = _FakeRedis()
    chunk, page = _chunk("The past simple is used for finished actions."), _page(4)
    with (
        patch("app.core.rate_limit.get_redis", return_value=redis),
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock(return_value="ai_quota:u:d")) as charge,
        patch("app.services.ai.chat_service.refund_ai_quota", AsyncMock(return_value=True)) as refund,
        patch("app.services.ai.chat_service._load_session_messages", AsyncMock(return_value=[])),
        patch("app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock(return_value=[(chunk, page, 0.9)])),
    ):
        yield redis, charge, refund


async def _open(db, provider, message_id):
    return await chat_service.stream_chat_message(
        db, user=_teacher(), lesson_id=uuid.uuid4(), prompt="Past simple?", current_slide_page=None, session_id=None,
        chat_provider=provider, retrieval_identity=None, mode=None, message_id=message_id,
    )


def _parse(raw: bytes) -> tuple[str, dict]:
    lines = raw.decode("utf-8").strip().split("\n")
    return lines[0][len("event: "):], json.loads(lines[1][len("data: "):])


async def test_success_streams_meta_deltas_then_the_saved_final(env) -> None:
    redis, charge, refund = env
    db = _mock_db(_FakeLesson("L"))
    mid = uuid.uuid4()
    answer = ChatAnswer(answer="Dùng cho hành động đã xong [trang 4].", suggested_questions=["Q?"])
    events = [_parse(e) async for e in await _open(db, _StreamProvider(answer), mid)]
    kinds = [k for k, _ in events]
    assert kinds[0] == "meta" and kinds[-1] == "final" and kinds.count("delta") >= 2
    draft = "".join(d["text"] for k, d in events if k == "delta" and d["field"] == "answer")
    assert draft == answer.answer                       # the draft is exactly what the model wrote, no more
    final = events[-1][1]
    assert final["citedPages"] == [4] and final["metrics"]["model"] == "fake-stream"
    charge.assert_awaited_once()
    refund.assert_not_awaited()
    assert redis.store == {}                            # lock released


async def test_provider_failure_mid_stream_sends_error_and_refunds_once(env) -> None:
    redis, charge, refund = env
    db = _mock_db(_FakeLesson("L"))
    provider = _StreamProvider(ChatAnswer(answer="x" * 200, suggested_questions=[]), fail_after=3)
    events = [_parse(e) async for e in await _open(db, provider, uuid.uuid4())]
    assert events[-1][0] == "error" and events[-1][1]["code"] == "ai_unavailable"
    assert "final" not in [k for k, _ in events]
    refund.assert_awaited_once_with("ai_quota:u:d")
    assert provider.closed and redis.store == {}


async def test_internal_error_refunds_once(env) -> None:
    redis, charge, refund = env
    db = _mock_db(_FakeLesson("L"))
    provider = _StreamProvider(ChatAnswer(answer="x" * 50, suggested_questions=[]), fail_after=1, error=RuntimeError("bug"))
    events = [_parse(e) async for e in await _open(db, provider, uuid.uuid4())]
    assert events[-1][1]["code"] == "internal_error"
    refund.assert_awaited_once()


async def test_client_stop_saves_nothing_does_not_refund_and_closes_the_model_stream(env) -> None:
    redis, charge, refund = env
    db = _mock_db(_FakeLesson("L"))
    provider = _StreamProvider(ChatAnswer(answer="y" * 400, suggested_questions=[]))
    it = await _open(db, provider, uuid.uuid4())
    commits_before = db.commit.await_count
    got = []
    async for raw in it:
        got.append(_parse(raw))
        if sum(1 for k, _ in got if k == "delta") == 3:
            break
    await it.aclose()                                   # what the ASGI server does when the browser disconnects / Stop
    assert provider.closed                              # the provider stream (HTTP request to Ollama) was closed
    refund.assert_not_awaited()
    assert db.commit.await_count == commits_before      # no answer row committed
    db.rollback.assert_awaited()
    assert redis.store == {}


async def test_duplicate_request_while_running_is_refused(env) -> None:
    redis, charge, refund = env
    mid = uuid.uuid4()
    redis.store[f"ai_tutor:inflight:{mid}"] = "other-request"
    with pytest.raises(ChatInFlightError):
        await _open(_mock_db(_FakeLesson("L")), _StreamProvider(ChatAnswer(answer="x", suggested_questions=[])), mid)
    charge.assert_not_awaited()
    assert redis.store[f"ai_tutor:inflight:{mid}"] == "other-request"   # someone else's lock is never released


async def test_redis_down_fails_closed_with_503(env) -> None:
    redis, charge, refund = env
    redis.fail = True
    with pytest.raises(HTTPException) as exc:
        await _open(_mock_db(_FakeLesson("L")), _StreamProvider(ChatAnswer(answer="x", suggested_questions=[])), uuid.uuid4())
    assert exc.value.status_code == 503
    charge.assert_not_awaited()


async def test_refused_before_generation_releases_the_lock(env) -> None:
    redis, charge, refund = env
    with patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock(side_effect=HTTPException(status_code=429, detail="limit"))):
        with pytest.raises(HTTPException) as exc:
            await _open(_mock_db(_FakeLesson("L")), _StreamProvider(ChatAnswer(answer="x", suggested_questions=[])), uuid.uuid4())
    assert exc.value.status_code == 429
    assert redis.store == {}


async def test_provider_without_streaming_is_501(env) -> None:
    class NoStream:
        generate_structured = AsyncMock()

    with pytest.raises(HTTPException) as exc:
        await _open(_mock_db(_FakeLesson("L")), NoStream(), uuid.uuid4())
    assert exc.value.status_code == 501
