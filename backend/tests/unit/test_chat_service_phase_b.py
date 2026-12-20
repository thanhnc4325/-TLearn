"""AI Tutor Phase B: durable question + idempotent retry, exactly-once quota
refund, conversation memory, and the slide / supplementary-knowledge split.
Same style as test_chat_service_gemini_compat.py: AsyncSession, retrieval, Redis
and the chat provider are mocked -- nothing here calls Ollama or a real DB."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.core import rate_limit
from app.models.chat import ChatMessage, ChatSession
from app.models.enums import ChatRole, UserRole
from app.models.user import User
from app.services.ai import chat_service
from app.services.ai.chat_service import ChatAnswer, LessonEmbeddingNotReadyError
from app.services.ai.embedding_readiness import LessonEmbeddingStatus
from app.services.ai.ollama_chat_provider import OllamaChatError
from test_chat_service_gemini_compat import _FakeChatProvider, _FakeLesson, _mock_db


def _teacher() -> User:
    return User(
        id=uuid.uuid4(), email="t@example.com", hashed_password="x", full_name="T", role=UserRole.TEACHER
    )


def _msg(role: ChatRole, content: str, *, session_id: uuid.UUID, age_s: int = 0, id_=None) -> ChatMessage:
    return ChatMessage(
        id=id_ or uuid.uuid4(),
        session_id=session_id,
        role=role,
        content=content,
        created_at=datetime.now(UTC) - timedelta(seconds=age_s),
    )


def _page(number: int):
    page = MagicMock()
    page.page_number = number
    page.title = f"Slide {number}"
    return page


def _chunk(text: str):
    chunk = MagicMock()
    chunk.id = uuid.uuid4()
    chunk.chunk_text = text
    return chunk


async def _send(db, user, provider, *, prompt="Hello?", session_id=None, message_id=None, mode=None):
    return await chat_service.send_chat_message(
        db,
        user=user,
        lesson_id=uuid.uuid4(),
        prompt=prompt,
        current_slide_page=None,
        session_id=session_id,
        message_id=message_id,
        mode=mode,
        chat_provider=provider,
    )


@pytest.fixture
def quota():
    with (
        patch(
            "app.services.ai.chat_service.check_and_increment_ai_quota",
            AsyncMock(return_value="ai_quota:u:2026-11-08"),
        ) as charge,
        patch("app.services.ai.chat_service.refund_ai_quota", AsyncMock(return_value=True)) as refund,
    ):
        yield charge, refund


@pytest.fixture
def no_history():
    with patch("app.services.ai.chat_service._load_session_messages", AsyncMock(return_value=[])) as load:
        yield load


@pytest.fixture
def retrieval():
    chunk, page = _chunk("The past simple is used for finished actions."), _page(4)
    with patch(
        "app.services.ai.chat_service.retrieve_relevant_chunks",
        AsyncMock(return_value=[(chunk, page, 0.91)]),
    ) as r:
        yield r


# --- validation: invalid requests are never charged or refunded -----------------------


async def test_prompt_over_limit_is_rejected_before_quota(quota, no_history) -> None:
    charge, refund = quota
    db = _mock_db(_FakeLesson("L"))
    provider = _FakeChatProvider(ChatAnswer(answer="x", suggested_questions=[]))
    with pytest.raises(HTTPException) as exc:
        await _send(db, _teacher(), provider, prompt="a" * (chat_service.MAX_PROMPT_CHARS + 1))
    assert exc.value.status_code == 422
    assert "quá dài" in exc.value.detail
    charge.assert_not_awaited()
    refund.assert_not_awaited()
    db.commit.assert_not_awaited()
    provider.generate_structured.assert_not_awaited()


async def test_blank_prompt_is_rejected_before_quota(quota, no_history) -> None:
    charge, refund = quota
    db = _mock_db(_FakeLesson("L"))
    with pytest.raises(HTTPException) as exc:
        await _send(db, _teacher(), _FakeChatProvider(ChatAnswer(answer="x", suggested_questions=[])), prompt="   ")
    assert exc.value.status_code == 422
    charge.assert_not_awaited()
    refund.assert_not_awaited()


async def test_over_quota_429_is_not_refunded(no_history) -> None:
    db = _mock_db(_FakeLesson("L"))
    provider = _FakeChatProvider(ChatAnswer(answer="x", suggested_questions=[]))
    limit = HTTPException(status_code=429, detail="limit")
    with (
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock(side_effect=limit)),
        patch("app.services.ai.chat_service.refund_ai_quota", AsyncMock()) as refund,
    ):
        with pytest.raises(HTTPException) as exc:
            await _send(db, _teacher(), provider)
    assert exc.value is limit
    refund.assert_not_awaited()
    db.commit.assert_not_awaited()  # nothing was saved either


# --- durable question + exactly-once refund -------------------------------------------


async def test_question_is_committed_before_the_model_is_called(quota, no_history, retrieval) -> None:
    order: list[str] = []
    db = _mock_db(_FakeLesson("L"))
    real_commit = db.commit.side_effect

    async def commit():
        order.append("commit")
        await real_commit()

    db.commit = AsyncMock(side_effect=commit)
    provider = _FakeChatProvider(ChatAnswer(answer="x", suggested_questions=[]))

    async def generate(**kwargs):
        order.append("generate")
        raise OllamaChatError("down")

    provider.generate_structured = AsyncMock(side_effect=generate)
    with pytest.raises(OllamaChatError):
        await _send(db, _teacher(), provider)
    assert order == ["commit", "generate"]  # question saved first, then the failing call


@pytest.mark.parametrize(
    "failure",
    [OllamaChatError("down"), RuntimeError("boom"), LessonEmbeddingNotReadyError(uuid.uuid4(), LessonEmbeddingStatus.NOT_READY)],
)
async def test_refund_happens_exactly_once_on_system_failure(quota, no_history, retrieval, failure) -> None:
    charge, refund = quota
    db = _mock_db(_FakeLesson("L"))
    provider = _FakeChatProvider(ChatAnswer(answer="x", suggested_questions=[]))
    provider.generate_structured = AsyncMock(side_effect=failure)
    with pytest.raises(type(failure)):
        await _send(db, _teacher(), provider)
    charge.assert_awaited_once()
    refund.assert_awaited_once_with("ai_quota:u:2026-11-08")


async def test_no_refund_on_success(quota, no_history, retrieval) -> None:
    charge, refund = quota
    db = _mock_db(_FakeLesson("L"))
    result = await _send(db, _teacher(), _FakeChatProvider(ChatAnswer(answer="ok [trang 4]", suggested_questions=[])))
    charge.assert_awaited_once()
    refund.assert_not_awaited()
    assert result.status == "completed"
    assert result.cited_pages == [4]


# --- idempotent retry ------------------------------------------------------------------


def _db_with_saved_question(user: User, question: ChatMessage, session: ChatSession) -> MagicMock:
    db = _mock_db(_FakeLesson("L"))
    base_get = db.get.side_effect

    async def get(model, obj_id):
        if model is ChatMessage and obj_id == question.id:
            return question
        if model is ChatSession and obj_id == session.id:
            return session
        return await base_get(model, obj_id)

    db.get = AsyncMock(side_effect=get)
    return db


def _session(user: User, lesson_id=None) -> ChatSession:
    return ChatSession(id=uuid.uuid4(), user_id=user.id, lesson_id=lesson_id or uuid.uuid4(), title="t")


async def test_retry_of_answered_question_returns_saved_reply_without_new_work(quota) -> None:
    charge, refund = quota
    user = _teacher()
    lesson_id = uuid.uuid4()
    session = _session(user, lesson_id)
    question = _msg(ChatRole.USER, "What is past simple?", session_id=session.id, age_s=30)
    reply = _msg(ChatRole.ASSISTANT, "Saved answer", session_id=session.id, age_s=20)
    db = _db_with_saved_question(user, question, session)
    provider = _FakeChatProvider(ChatAnswer(answer="NEW", suggested_questions=[]))

    with patch(
        "app.services.ai.chat_service._load_session_messages", AsyncMock(return_value=[question, reply])
    ):
        result = await chat_service.send_chat_message(
            db, user=user, lesson_id=lesson_id, prompt="What is past simple?", current_slide_page=None,
            session_id=session.id, message_id=question.id, chat_provider=provider,
        )

    assert result.content == "Saved answer"
    assert result.id == reply.id
    charge.assert_not_awaited()  # no second charge
    provider.generate_structured.assert_not_awaited()  # no duplicate generation
    db.add.assert_not_called()  # no duplicate rows


async def test_retry_of_unanswered_question_reuses_it_and_does_not_duplicate(quota, retrieval) -> None:
    charge, refund = quota
    user = _teacher()
    lesson_id = uuid.uuid4()
    session = _session(user, lesson_id)
    question = _msg(ChatRole.USER, "Saved question text", session_id=session.id, age_s=300)
    db = _db_with_saved_question(user, question, session)
    provider = _FakeChatProvider(ChatAnswer(answer="Fresh answer [trang 4]", suggested_questions=[]))

    with patch("app.services.ai.chat_service._load_session_messages", AsyncMock(return_value=[question])):
        result = await chat_service.send_chat_message(
            db, user=user, lesson_id=lesson_id, prompt="ignored edit", current_slide_page=None,
            session_id=session.id, message_id=question.id, chat_provider=provider,
        )

    added = [c.args[0] for c in db.add.call_args_list]
    assert not any(isinstance(o, ChatMessage) and o.role == ChatRole.USER for o in added)  # question not re-added
    assert sum(isinstance(o, ChatMessage) and o.role == ChatRole.ASSISTANT for o in added) == 1
    assert provider.generate_structured.await_args.kwargs["user_prompt"] == "Saved question text"
    charge.assert_awaited_once()
    assert result.content.startswith("Fresh answer")


async def test_message_id_owned_by_another_user_is_409(quota) -> None:
    user, other = _teacher(), _teacher()
    lesson_id = uuid.uuid4()
    their_session = _session(other, lesson_id)
    question = _msg(ChatRole.USER, "secret", session_id=their_session.id)
    db = _db_with_saved_question(user, question, their_session)
    with pytest.raises(HTTPException) as exc:
        await chat_service.send_chat_message(
            db, user=user, lesson_id=lesson_id, prompt="x", current_slide_page=None, session_id=None,
            message_id=question.id, chat_provider=_FakeChatProvider(ChatAnswer(answer="x", suggested_questions=[])),
        )
    assert exc.value.status_code == 409
    quota[0].assert_not_awaited()


async def test_session_of_another_user_is_404_and_never_charged(quota, no_history) -> None:
    user, other = _teacher(), _teacher()
    lesson_id = uuid.uuid4()
    foreign = _session(other, lesson_id)
    db = _mock_db(_FakeLesson("L"))
    base_get = db.get.side_effect

    async def get(model, obj_id):
        return foreign if model is ChatSession else await base_get(model, obj_id)

    db.get = AsyncMock(side_effect=get)
    with pytest.raises(HTTPException) as exc:
        await chat_service.send_chat_message(
            db, user=user, lesson_id=lesson_id, prompt="x", current_slide_page=None, session_id=foreign.id,
            chat_provider=_FakeChatProvider(ChatAnswer(answer="x", suggested_questions=[])),
        )
    assert exc.value.status_code == 404
    quota[0].assert_not_awaited()
    db.commit.assert_not_awaited()


async def test_client_generated_session_and_message_ids_are_used(quota, no_history, retrieval) -> None:
    db = _mock_db(_FakeLesson("L"))
    sid, mid = uuid.uuid4(), uuid.uuid4()
    await _send(db, _teacher(), _FakeChatProvider(ChatAnswer(answer="ok", suggested_questions=[])), session_id=sid, message_id=mid)
    added = [c.args[0] for c in db.add.call_args_list]
    assert any(isinstance(o, ChatSession) and o.id == sid for o in added)
    assert any(isinstance(o, ChatMessage) and o.role == ChatRole.USER and o.id == mid for o in added)


# --- conversation memory ---------------------------------------------------------------


def test_answered_pairs_skip_unanswered_and_current_question() -> None:
    sid = uuid.uuid4()
    q1, a1 = _msg(ChatRole.USER, "q1", session_id=sid, age_s=50), _msg(ChatRole.ASSISTANT, "a1", session_id=sid, age_s=49)
    q_failed = _msg(ChatRole.USER, "failed q", session_id=sid, age_s=40)
    q2, a2 = _msg(ChatRole.USER, "q2", session_id=sid, age_s=30), _msg(ChatRole.ASSISTANT, "a2", session_id=sid, age_s=29)
    current = _msg(ChatRole.USER, "now", session_id=sid, age_s=0)
    pairs = chat_service._answered_pairs([q1, a1, q_failed, q2, a2, current], exclude_user_message_id=current.id)
    assert pairs == [("q1", "a1"), ("q2", "a2")]


def test_history_is_bounded_and_keeps_the_newest_turns() -> None:
    pairs = [(f"question {i} " + "x" * 700, f"answer {i} " + "y" * 700) for i in range(10)]
    text = chat_service._format_history(pairs)
    assert len(text) <= chat_service.HISTORY_MAX_CHARS + 2 * chat_service.HISTORY_MESSAGE_MAX_CHARS
    assert "question 9" in text and "question 0" not in text
    assert text.index("question 8") < text.index("question 9")  # chronological order preserved
    assert text.count("Học viên:") <= chat_service.HISTORY_MAX_PAIRS


def test_short_followup_retrieval_sees_the_previous_question() -> None:
    pairs = [("What is the past simple?", "It is used for ...")]
    assert chat_service._retrieval_query("give an example", pairs) == "What is the past simple? give an example"
    long_q = "Please explain how the present perfect differs from the past simple in detail"
    assert chat_service._retrieval_query(long_q, pairs) == long_q
    assert chat_service._retrieval_query("give an example", []) == "give an example"


async def test_history_reaches_the_model_prompt_for_this_session_only(quota, retrieval) -> None:
    user = _teacher()
    sid = uuid.uuid4()
    db = _mock_db(_FakeLesson("L"))
    q1, a1 = _msg(ChatRole.USER, "What is the past simple?", session_id=sid, age_s=50), _msg(
        ChatRole.ASSISTANT, "It describes finished actions.", session_id=sid, age_s=49
    )
    provider = _FakeChatProvider(ChatAnswer(answer="Example: I walked. [trang 4]", suggested_questions=[]))
    load = AsyncMock(return_value=[q1, a1])
    with patch("app.services.ai.chat_service._load_session_messages", load):
        await _send(db, user, provider, prompt="give an example", session_id=sid)
    system_prompt = provider.generate_structured.await_args.kwargs["system_prompt"]
    assert "What is the past simple?" in system_prompt and "finished actions" in system_prompt
    # history is loaded by the session being written to -- nothing else
    assert load.await_args.args[1] == sid
    # follow-up retrieval used the previous question as extra context
    assert "past simple" in retrieval.await_args.kwargs["query"]


# --- slide vs supplementary ------------------------------------------------------------


def test_supplementary_knowledge_is_labelled_and_never_cited() -> None:
    parsed = ChatAnswer(
        answer="Past simple = finished actions [trang 4].",
        supplementary="Irregular verbs change form, e.g. go -> went [trang 9].",
        suggested_questions=[],
    )
    text, slide_part = chat_service._compose_answer(parsed, retrieved_pages={4, 9})
    assert f"**{chat_service.SUPPLEMENTARY_LABEL}:**" in text
    assert "[trang 4]" in text and "[trang 9]" not in text  # citation stripped from supplementary
    assert "[trang 9]" not in slide_part
    assert text.index("[trang 4]") < text.index(chat_service.SUPPLEMENTARY_LABEL)


def test_without_slide_context_the_model_cannot_claim_slide_content() -> None:
    parsed = ChatAnswer(
        answer="The slides say X [trang 3].", supplementary="General knowledge Y.", suggested_questions=[]
    )
    text, slide_part = chat_service._compose_answer(parsed, retrieved_pages=set())
    assert "slides say X" not in text and slide_part == ""
    assert text.startswith(chat_service.NO_SLIDE_EVIDENCE_TEXT)
    assert f"**{chat_service.SUPPLEMENTARY_LABEL}:**" in text and "General knowledge Y." in text


@pytest.mark.parametrize(
    "raw",
    [
        "Kiến thức bổ sung, không có trong slide: 'My' là ...",
        "**Kiến thức bổ sung, không có trong slide:** 'My' là ...",
        "  ## Kiến thức bổ sung, không có trong slide -\n'My' là ...",
        "KIẾN THỨC BỔ SUNG, KHÔNG CÓ TRONG SLIDE: 'My' là ...",
    ],
)
def test_label_written_by_the_model_is_not_duplicated(raw: str) -> None:
    text, _ = chat_service._compose_answer(
        ChatAnswer(answer="", supplementary=raw, suggested_questions=[]), retrieved_pages=set()
    )
    assert text.lower().count(chat_service.SUPPLEMENTARY_LABEL.lower()) == 1
    assert text.endswith("'My' là ...")


def test_a_label_that_is_the_entire_supplementary_text_adds_nothing() -> None:
    text, _ = chat_service._compose_answer(
        ChatAnswer(answer="From slide [trang 4].", supplementary="Kiến thức bổ sung, không có trong slide:", suggested_questions=[]),
        retrieved_pages={4},
    )
    assert chat_service.SUPPLEMENTARY_LABEL not in text


def test_slide_part_without_a_verifiable_citation_is_demoted_to_labelled_supplementary() -> None:
    # No [trang N] at all: cannot be presented as slide content.
    text, slide_part = chat_service._compose_answer(
        ChatAnswer(answer="Mine is a possessive pronoun.", suggested_questions=[]), retrieved_pages={4}
    )
    assert slide_part == ""
    assert text.startswith(chat_service.NO_SLIDE_EVIDENCE_TEXT)
    assert f"**{chat_service.SUPPLEMENTARY_LABEL}:**\nMine is a possessive pronoun." in text


def test_citation_to_a_page_that_was_not_retrieved_does_not_count_as_grounding() -> None:
    text, slide_part = chat_service._compose_answer(
        ChatAnswer(answer="Slides say so [trang 17].", suggested_questions=[]), retrieved_pages={4}
    )
    assert slide_part == "" and "[trang 17]" not in text  # invented page marker is removed too
    assert chat_service.SUPPLEMENTARY_LABEL in text


def test_grounded_slide_part_keeps_its_place_and_supplementary_follows() -> None:
    text, slide_part = chat_service._compose_answer(
        ChatAnswer(answer="Past simple [trang 4].", supplementary="Irregular verbs.", suggested_questions=[]),
        retrieved_pages={4},
    )
    assert slide_part == "Past simple [trang 4]."
    assert text.startswith("Past simple [trang 4].") and text.endswith("Irregular verbs.")


def test_no_supplementary_means_no_label() -> None:
    text, _ = chat_service._compose_answer(
        ChatAnswer(answer="Only slides [trang 4].", suggested_questions=[]), retrieved_pages={4}
    )
    assert chat_service.SUPPLEMENTARY_LABEL not in text


async def test_citation_in_supplementary_never_becomes_a_source_link(quota, no_history, retrieval) -> None:
    db = _mock_db(_FakeLesson("L"))
    provider = _FakeChatProvider(
        ChatAnswer(answer="From slide [trang 4].", supplementary="Extra [trang 4].", suggested_questions=[])
    )
    result = await _send(db, _teacher(), provider)
    assert result.cited_pages == [4]  # from the slide part only
    assert result.content.count("[trang 4]") == 1


def test_supplementary_is_required_in_the_schema_sent_to_the_model_but_optional_in_python() -> None:
    assert "supplementary" in ChatAnswer.model_json_schema()["required"]
    assert {"answer", "suggested_questions"} <= set(ChatAnswer.model_json_schema()["required"])
    # existing callers/test doubles that omit it still validate
    assert ChatAnswer(answer="x", suggested_questions=[]).supplementary is None
    assert ChatAnswer.model_validate_json('{"answer":"","supplementary":null,"suggested_questions":[]}')


# --- derived message status ------------------------------------------------------------


def test_user_message_status_is_derived_from_answer_and_age() -> None:
    sid = uuid.uuid4()
    now = datetime.now(UTC)
    answered_q, reply = _msg(ChatRole.USER, "q", session_id=sid, age_s=500), _msg(ChatRole.ASSISTANT, "a", session_id=sid, age_s=499)
    young = _msg(ChatRole.USER, "young", session_id=sid, age_s=5)
    old = _msg(ChatRole.USER, "old", session_id=sid, age_s=chat_service.PENDING_WINDOW_SECONDS + 30)
    seq = [answered_q, reply, old, young]
    status = [chat_service._user_message_status(seq, i, now=now) for i in range(len(seq))]
    assert status == ["completed", "completed", "failed", "pending"]


def test_legacy_same_timestamp_pairs_sort_question_first() -> None:
    sid = uuid.uuid4()
    ts = datetime.now(UTC)
    a = ChatMessage(id=uuid.uuid4(), session_id=sid, role=ChatRole.ASSISTANT, content="a", created_at=ts)
    q = ChatMessage(id=uuid.uuid4(), session_id=sid, role=ChatRole.USER, content="q", created_at=ts)
    ordered = sorted([a, q], key=chat_service._message_sort_key)
    assert [m.role for m in ordered] == [ChatRole.USER, ChatRole.ASSISTANT]
    assert chat_service._user_message_status(ordered, 0, now=ts + timedelta(seconds=1)) == "completed"


# --- refund primitive ------------------------------------------------------------------


async def test_refund_ai_quota_uses_the_reserved_key_and_reports_result() -> None:
    redis = MagicMock()
    redis.eval = AsyncMock(return_value=4)
    with patch.object(rate_limit, "get_redis", return_value=redis):
        assert await rate_limit.refund_ai_quota("ai_quota:u:2026-11-08") is True
    assert redis.eval.await_args.args[1:] == (1, "ai_quota:u:2026-11-08")

    redis.eval = AsyncMock(return_value=-1)  # counter already 0 / missing: nothing to give back
    with patch.object(rate_limit, "get_redis", return_value=redis):
        assert await rate_limit.refund_ai_quota("k") is False


async def test_refund_ai_quota_never_raises_and_ignores_a_missing_reservation() -> None:
    redis = MagicMock()
    redis.eval = AsyncMock(side_effect=ConnectionError("redis down"))
    with patch.object(rate_limit, "get_redis", return_value=redis):
        assert await rate_limit.refund_ai_quota("k") is False
        assert await rate_limit.refund_ai_quota(None) is False  # type: ignore[arg-type]
    assert redis.eval.await_count == 1  # None never reached Redis
