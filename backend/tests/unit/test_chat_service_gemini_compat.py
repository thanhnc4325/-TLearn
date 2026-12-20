"""Verifies chat_service.send_chat_message's citation-extraction and
source-building behavior is unchanged after swapping chat generation from
OpenAI to Gemini. AsyncSession, RAG retrieval, and the chat provider are all
mocked — no real DB, Redis, or Gemini calls are made."""

import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.models.chat import ChatMessage, ChatSession
from app.models.course import Course, Enrollment
from app.models.enums import ChatRole, CourseLevel, UserRole
from app.models.lesson import SlideChunk, SlidePage
from app.models.user import User
from app.services.ai import chat_service
from app.services.ai.chat_service import (
    FULL_LESSON_NUM_CTX,
    FULL_LESSON_SYSTEM_PROMPT_TEMPLATE,
    ChatAnswer,
    LessonEmbeddingNotReadyError,
)
from app.services.ai.embedding_config import ActiveEmbeddingConfig
from app.services.ai.embedding_readiness import LessonEmbeddingReadiness, LessonEmbeddingStatus
from app.services.ai.ollama_chat_provider import OllamaChatProvider
from app.services.ai.ollama_embedding_provider import OllamaEmbeddingError
from app.services.lesson_service import assert_can_view_lesson


@pytest.fixture(autouse=True)
def _phase_b_defaults():
    """Phase B added a session-history query and a quota refund to
    send_chat_message(). These pre-Phase-B tests use a MagicMock session that
    models neither, so by default: no prior messages, and the refund is a
    harmless stub. Phase B behaviour itself is covered in
    test_chat_service_phase_b.py with its own fixtures."""
    with (
        patch("app.services.ai.chat_service._load_session_messages", AsyncMock(return_value=[])),
        patch("app.services.ai.chat_service.refund_ai_quota", AsyncMock(return_value=True)),
    ):
        yield


@contextmanager
def _patched_rag_and_quota(retrieved: list):
    """Keeps these true unit tests (no live Redis for the AI-quota check, no
    live DB/Gemini for retrieval) by patching both at the chat_service
    call-site."""
    with (
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks",
            AsyncMock(return_value=retrieved),
        ),
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()),
    ):
        yield


class _FakeLesson:
    def __init__(self, title: str, *, course_id: uuid.UUID | None = None) -> None:
        self.title = title
        # LOCAL-RAG-15B-2: send_chat_message() now reads lesson.course_id to
        # resolve the Course for the enrollment check -- default to a fresh
        # UUID so existing (TEACHER-bypass) callers that don't care about
        # authorization don't need to pass one explicitly.
        self.course_id = course_id or uuid.uuid4()


class _FakeChatProvider:
    def __init__(self, answer: ChatAnswer) -> None:
        self._answer = answer
        self.generate_structured = AsyncMock(return_value=answer)


def _mock_db(lesson, *, course: Course | None = None) -> MagicMock:
    """A mocked AsyncSession that simulates what a real flush/commit would
    populate: SQLAlchemy's column-level `default=uuid.uuid4` (UUIDPKMixin)
    and `created_at` server_default are only applied on flush, not on plain
    __init__ — every object passed to `db.add()` is tracked here so
    flush/commit/refresh can backfill those fields, the same way a real
    session would.

    `course` backs `db.get(Course, ...)` for the LOCAL-RAG-15B-2 authorization
    check in send_chat_message(). Callers that don't care about authorization
    (the vast majority of these tests, which predate that check) use a
    TEACHER user instead, which short-circuits assert_can_view_lesson()
    before it ever needs `db.scalar()` for an Enrollment lookup -- so `course`
    only needs to be non-None, never a specific real Course, for those."""
    db = MagicMock()
    added_objects: list = []
    course = course or Course(
        id=uuid.uuid4(),
        title="t",
        description="",
        level=CourseLevel.BEGINNER,
        teacher_id=uuid.uuid4(),
    )

    async def _get(model, obj_id):
        if model.__name__ == "Lesson":
            return lesson
        if model.__name__ == "Course":
            return course
        return None

    def _add(obj):
        added_objects.append(obj)

    def _backfill_ids() -> None:
        for obj in added_objects:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    async def _flush() -> None:
        _backfill_ids()

    async def _commit() -> None:
        _backfill_ids()

    async def _refresh(obj) -> None:
        _backfill_ids()
        obj.created_at = datetime.now(UTC)

    db.get = AsyncMock(side_effect=_get)
    db.scalar = AsyncMock(return_value=None)  # no existing messages -> title gets set
    db.add = MagicMock(side_effect=_add)
    db.flush = AsyncMock(side_effect=_flush)
    db.commit = AsyncMock(side_effect=_commit)
    db.refresh = AsyncMock(side_effect=_refresh)
    db.rollback = AsyncMock()
    return db


def _mock_db_with_enrollment(
    lesson, *, course: Course, user_id: uuid.UUID, enrolled_course_id: uuid.UUID | None
) -> MagicMock:
    """Like `_mock_db`, but drives `db.scalar()`'s two call sites in the
    exact order `send_chat_message()` hits them: (1) `assert_can_view_lesson`
    ()'s Enrollment lookup (LOCAL-RAG-15B-2), (2) the existing-ChatMessage
    count check. The Enrollment is only returned when `enrolled_course_id`
    matches `course.id`, mirroring the real query's WHERE clause instead of
    a blind canned value -- so a mismatched course_id correctly collapses to
    "not enrolled" the same way the real SQL would filter it out."""
    db = _mock_db(lesson, course=course)
    enrollment = (
        Enrollment(
            id=uuid.uuid4(),
            user_id=user_id,
            course_id=enrolled_course_id,
            enrolled_at=datetime.now(UTC),
            progress_percent=0,
            completed_lessons_count=0,
        )
        if enrolled_course_id == course.id
        else None
    )
    db.scalar = AsyncMock(side_effect=[enrollment, None])
    return db


def _fake_retrieved_chunk(*, page_number: int, lesson_id: uuid.UUID):
    page = SlidePage(
        id=uuid.uuid4(),
        slide_deck_id=uuid.uuid4(),
        page_number=page_number,
        title=f"Page {page_number}",
    )
    chunk = SlideChunk(
        id=uuid.uuid4(),
        slide_page_id=page.id,
        lesson_id=lesson_id,
        chunk_text=f"content of page {page_number}",
        content_hash=f"hash-{page_number}",
        embedding=[0.1] * 1536,
    )
    return chunk, page, 0.9


async def test_citation_pages_extracted_from_answer_text() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="Student",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    retrieved = [
        _fake_retrieved_chunk(page_number=3, lesson_id=lesson_id),
        _fake_retrieved_chunk(page_number=7, lesson_id=lesson_id),
    ]
    answer = ChatAnswer(
        answer="**Blocker** ngăn hoàn toàn tiến độ [trang 3]. Xem thêm ví dụ [trang 7].",
        suggested_questions=["Impediment là gì?", "Cho ví dụ về blocker?"],
    )
    provider = _FakeChatProvider(answer)

    with _patched_rag_and_quota(retrieved):
        result = await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt="what is a blocker?",
            current_slide_page=3,
            session_id=None,
            chat_provider=provider,
        )

    assert result.cited_pages == [3, 7]
    assert result.content == answer.answer
    assert result.suggested_questions == answer.suggested_questions


async def test_sources_built_from_retrieved_chunks_not_from_llm_output() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="Student",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    chunk, page, score = _fake_retrieved_chunk(page_number=7, lesson_id=lesson_id)
    answer = ChatAnswer(answer="No citations here.", suggested_questions=[])
    provider = _FakeChatProvider(answer)

    with _patched_rag_and_quota([(chunk, page, score)]):
        result = await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt="anything",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
        )

    assert result.sources is not None
    assert len(result.sources) == 1
    assert result.sources[0].page_number == 7
    assert result.sources[0].chunk_text == chunk.chunk_text
    assert result.sources[0].slide_title == page.title


async def test_generate_structured_called_with_chat_answer_model_and_gemini_provider() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="Student",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    answer = ChatAnswer(answer="ok", suggested_questions=[])
    provider = _FakeChatProvider(answer)

    with _patched_rag_and_quota([]):
        await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt="what is a blocker?",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
        )

    provider.generate_structured.assert_awaited_once()
    _, kwargs = provider.generate_structured.call_args
    assert kwargs["response_model"] is ChatAnswer
    assert kwargs["user_prompt"] == "what is a blocker?"
    assert "Day 06: Agile Workflow" in kwargs["system_prompt"]
    assert str(user.id) == kwargs["user_id"]


async def test_no_citations_yields_none_not_empty_list() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="Student",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    answer = ChatAnswer(answer="Không có trích dẫn nào ở đây.", suggested_questions=[])
    provider = _FakeChatProvider(answer)

    with _patched_rag_and_quota([]):
        result = await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt="anything",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
        )

    assert result.cited_pages is None
    assert result.sources is None
    assert result.suggested_questions is None


async def test_citation_absent_with_non_empty_sources_keeps_sources_full() -> None:
    """LOCAL-RAG-15C-8B: retrieval succeeds with real chunks (sources is
    non-empty) but the model's answer contains no `[trang N]`/`[page N]`
    marker at all -- distinct from test_no_citations_yields_none_not_empty_list
    above, where `retrieved` is empty and `sources` is therefore also None.
    This is the exact real-world case observed in LOCAL-RAG-15C-7B/15C-8A:
    `cited_pages` must be None, but `sources` must still carry every
    retrieved chunk, unaffected by the model's citation behavior."""
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="Student",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Lesson 8: Travel and Transportation"))
    retrieved = [
        _fake_retrieved_chunk(page_number=16, lesson_id=lesson_id),
        _fake_retrieved_chunk(page_number=7, lesson_id=lesson_id),
        _fake_retrieved_chunk(page_number=2, lesson_id=lesson_id),
    ]
    # No "[trang N]"/"[page N]" anywhere in this text -- matches the real
    # answer observed in production ("**I'd like a ticket to...**").
    answer = ChatAnswer(answer="**I'd like a ticket to...**", suggested_questions=[])
    provider = _FakeChatProvider(answer)

    with _patched_rag_and_quota(retrieved):
        result = await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt="What can I say in a shop if I want to buy a one-way ticket?",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
        )

    assert result.cited_pages is None
    assert result.sources is not None
    assert len(result.sources) == len(retrieved)
    assert {s.page_number for s in result.sources} == {16, 7, 2}
    provider.generate_structured.assert_awaited_once()


# --- citation validation: only pages actually retrieved may be cited -------------------


async def test_citation_hallucinated_page_removed_valid_page_kept() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="Student",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    retrieved = [
        _fake_retrieved_chunk(page_number=1, lesson_id=lesson_id),
        _fake_retrieved_chunk(page_number=3, lesson_id=lesson_id),
        _fake_retrieved_chunk(page_number=5, lesson_id=lesson_id),
    ]
    # Gemini cites a real retrieved page (3) and a hallucinated one (99) that
    # was never part of the retrieved context.
    answer = ChatAnswer(
        answer="Xem thêm ở [trang 3] và cả [trang 99] nữa.", suggested_questions=[]
    )
    provider = _FakeChatProvider(answer)

    with _patched_rag_and_quota(retrieved):
        result = await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt="q",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
        )

    assert result.cited_pages == [3]


async def test_citation_all_hallucinated_pages_removed_yields_none() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="Student",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    retrieved = [_fake_retrieved_chunk(page_number=1, lesson_id=lesson_id)]
    answer = ChatAnswer(answer="Xem [trang 99] để biết thêm.", suggested_questions=[])
    provider = _FakeChatProvider(answer)

    with _patched_rag_and_quota(retrieved):
        result = await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt="q",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
        )

    assert result.cited_pages is None


# --- LOCAL-RAG-04C-1: optional `retrieval_identity` retrieval path --------------------


def _identity() -> ActiveEmbeddingConfig:
    return ActiveEmbeddingConfig(
        provider_name="ollama", model="mxbai-embed-large",
        embedding_version="ollama-mxbai-embed-large-v1", dimension=1024, provider=MagicMock(),
    )


def _readiness(
    status: LessonEmbeddingStatus, *, lesson_id: uuid.UUID | None = None
) -> LessonEmbeddingReadiness:
    return LessonEmbeddingReadiness(
        lesson_id=lesson_id or uuid.uuid4(),
        status=status,
        total_chunks=1,
        ready_chunks=1 if status == LessonEmbeddingStatus.READY else 0,
        missing_chunk_ids=frozenset(),
    )


async def test_retrieval_identity_omitted_calls_openai_retrieval_unchanged() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    answer = ChatAnswer(answer="ok", suggested_questions=[])
    provider = _FakeChatProvider(answer)

    with (
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock(return_value=[])
        ) as openai_retrieval,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", AsyncMock()
        ) as identity_retrieval,
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()),
    ):
        await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt="what is a blocker?",
            current_slide_page=2,
            session_id=None,
            chat_provider=provider,
        )

    openai_retrieval.assert_awaited_once_with(
        db, lesson_id=lesson_id, query="what is a blocker?", current_slide_page=2
    )
    identity_retrieval.assert_not_awaited()


async def test_retrieval_identity_provided_calls_identity_retrieval_with_right_args() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    answer = ChatAnswer(answer="ok", suggested_questions=[])
    provider = _FakeChatProvider(answer)
    identity = _identity()

    with (
        patch(
            "app.services.ai.chat_service.check_lesson_embedding_readiness",
            AsyncMock(return_value=_readiness(LessonEmbeddingStatus.READY, lesson_id=lesson_id)),
        ) as readiness_check,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity",
            AsyncMock(return_value=[]),
        ) as identity_retrieval,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock()
        ) as openai_retrieval,
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()),
    ):
        await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt="what is a blocker?",
            current_slide_page=2,
            session_id=None,
            chat_provider=provider,
            retrieval_identity=identity,
        )

    readiness_check.assert_awaited_once_with(db, lesson_id=lesson_id, identity=identity)
    identity_retrieval.assert_awaited_once_with(
        db, lesson_id=lesson_id, query="what is a blocker?", identity=identity, current_slide_page=2
    )
    openai_retrieval.assert_not_awaited()  # no fallback to the OpenAI path


async def test_retrieval_identity_empty_result_falls_back_to_no_context_message() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    answer = ChatAnswer(answer="Không có trích dẫn nào ở đây.", suggested_questions=[])
    provider = _FakeChatProvider(answer)

    with _patched_rag_and_quota([]):
        # _patched_rag_and_quota patches retrieve_relevant_chunks (the OpenAI
        # path's name) -- here we instead drive the identity path directly
        # to confirm it produces the same safe fallback for an empty result.
        with patch(
            "app.services.ai.chat_service.check_lesson_embedding_readiness",
            AsyncMock(return_value=_readiness(LessonEmbeddingStatus.READY)),
        ), patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity",
            AsyncMock(return_value=[]),
        ):
            result = await chat_service.send_chat_message(
                db,
                user=user,
                lesson_id=lesson_id,
                prompt="anything",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
                retrieval_identity=_identity(),
            )

    assert result.cited_pages is None
    assert result.sources is None


async def test_retrieval_identity_error_propagates_without_fallback_to_openai() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    provider = _FakeChatProvider(ChatAnswer(answer="unused", suggested_questions=[]))
    timeout_error = OllamaEmbeddingError("Ollama embedding request timed out after 30.0s")

    with (
        patch(
            "app.services.ai.chat_service.check_lesson_embedding_readiness",
            AsyncMock(return_value=_readiness(LessonEmbeddingStatus.READY, lesson_id=lesson_id)),
        ),
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity",
            AsyncMock(side_effect=timeout_error),
        ),
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock()
        ) as openai_retrieval,
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()),
    ):
        with pytest.raises(OllamaEmbeddingError):
            await chat_service.send_chat_message(
                db,
                user=user,
                lesson_id=lesson_id,
                prompt="q",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
                retrieval_identity=_identity(),
            )

    openai_retrieval.assert_not_awaited()  # must not silently fall back to OpenAI


# --- LOCAL-RAG-15A-2: readiness gate, fail closed, no OpenAI fallback ------------------


async def test_retrieval_identity_not_ready_raises_without_retrieval_or_fallback() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    provider = _FakeChatProvider(ChatAnswer(answer="unused", suggested_questions=[]))

    with (
        patch(
            "app.services.ai.chat_service.check_lesson_embedding_readiness",
            AsyncMock(
                return_value=_readiness(LessonEmbeddingStatus.NOT_READY, lesson_id=lesson_id)
            ),
        ),
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", AsyncMock()
        ) as identity_retrieval,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock()
        ) as openai_retrieval,
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()),
    ):
        with pytest.raises(LessonEmbeddingNotReadyError) as exc_info:
            await chat_service.send_chat_message(
                db,
                user=user,
                lesson_id=lesson_id,
                prompt="q",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
                retrieval_identity=_identity(),
            )

    assert exc_info.value.lesson_id == lesson_id
    assert exc_info.value.readiness_status == LessonEmbeddingStatus.NOT_READY
    identity_retrieval.assert_not_awaited()  # never retrieves on a NOT_READY lesson
    openai_retrieval.assert_not_awaited()  # and never falls back to OpenAI either


async def test_retrieval_identity_no_chunks_raises_without_retrieval_or_fallback() -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    provider = _FakeChatProvider(ChatAnswer(answer="unused", suggested_questions=[]))

    with (
        patch(
            "app.services.ai.chat_service.check_lesson_embedding_readiness",
            AsyncMock(
                return_value=_readiness(LessonEmbeddingStatus.NO_CHUNKS, lesson_id=lesson_id)
            ),
        ),
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", AsyncMock()
        ) as identity_retrieval,
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()),
    ):
        with pytest.raises(LessonEmbeddingNotReadyError):
            await chat_service.send_chat_message(
                db,
                user=user,
                lesson_id=lesson_id,
                prompt="q",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
                retrieval_identity=_identity(),
            )

    identity_retrieval.assert_not_awaited()


async def test_retrieval_identity_omitted_never_calls_readiness_check() -> None:
    """The legacy OpenAI path (retrieval_identity=None) must not pay for or
    depend on the readiness check at all -- it's scoped entirely to the
    identity branch."""
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    answer = ChatAnswer(answer="ok", suggested_questions=[])
    provider = _FakeChatProvider(answer)

    with (
        patch("app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock(return_value=[])),
        patch(
            "app.services.ai.chat_service.check_lesson_embedding_readiness", AsyncMock()
        ) as readiness_check,
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()),
    ):
        await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt="what is a blocker?",
            current_slide_page=2,
            session_id=None,
            chat_provider=provider,
        )

    readiness_check.assert_not_awaited()


# --- LOCAL-RAG-15B-2: enrollment authorization ------------------------------------------


def _make_course(*, teacher_id: uuid.UUID | None = None) -> Course:
    return Course(
        id=uuid.uuid4(),
        title="t",
        description="",
        level=CourseLevel.BEGINNER,
        teacher_id=teacher_id or uuid.uuid4(),
    )


def _make_student() -> User:
    return User(
        id=uuid.uuid4(),
        email="student@example.com",
        hashed_password="x",
        full_name="Student",
        role=UserRole.STUDENT,
    )


async def test_send_chat_message_allows_enrolled_student() -> None:
    lesson_id = uuid.uuid4()
    course = _make_course()
    student = _make_student()
    db = _mock_db_with_enrollment(
        _FakeLesson("Day 06: Agile Workflow", course_id=course.id),
        course=course,
        user_id=student.id,
        enrolled_course_id=course.id,
    )
    answer = ChatAnswer(answer="ok", suggested_questions=[])
    provider = _FakeChatProvider(answer)

    with (
        patch("app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock(return_value=[])),
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()) as quota,
    ):
        result = await chat_service.send_chat_message(
            db,
            user=student,
            lesson_id=lesson_id,
            prompt="q",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
        )

    quota.assert_awaited_once()
    # No retrieved slide context -> the ungrounded answer is replaced (Phase B).
    assert result.content == chat_service.NO_SLIDE_EVIDENCE_TEXT


async def test_send_chat_message_rejects_unenrolled_student() -> None:
    lesson_id = uuid.uuid4()
    course = _make_course()
    student = _make_student()
    db = _mock_db_with_enrollment(
        _FakeLesson("Day 06: Agile Workflow", course_id=course.id),
        course=course,
        user_id=student.id,
        enrolled_course_id=None,  # no enrollment row at all
    )
    provider = _FakeChatProvider(ChatAnswer(answer="unused", suggested_questions=[]))

    with (
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()) as quota,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock()
        ) as openai_retrieval,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", AsyncMock()
        ) as identity_retrieval,
    ):
        with pytest.raises(HTTPException) as exc_info:
            await chat_service.send_chat_message(
                db,
                user=student,
                lesson_id=lesson_id,
                prompt="q",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
            )

    assert exc_info.value.status_code == 403
    quota.assert_not_awaited()
    openai_retrieval.assert_not_awaited()
    identity_retrieval.assert_not_awaited()
    provider.generate_structured.assert_not_awaited()
    db.add.assert_not_called()


async def test_send_chat_message_rejects_student_enrolled_in_different_course() -> None:
    lesson_id = uuid.uuid4()
    course = _make_course()
    other_course_id = uuid.uuid4()
    student = _make_student()
    db = _mock_db_with_enrollment(
        _FakeLesson("Day 06: Agile Workflow", course_id=course.id),
        course=course,
        user_id=student.id,
        enrolled_course_id=other_course_id,  # enrolled, but in a DIFFERENT course
    )
    provider = _FakeChatProvider(ChatAnswer(answer="unused", suggested_questions=[]))

    with (
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()) as quota,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock()
        ) as openai_retrieval,
    ):
        with pytest.raises(HTTPException) as exc_info:
            await chat_service.send_chat_message(
                db,
                user=student,
                lesson_id=lesson_id,
                prompt="q",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
            )

    assert exc_info.value.status_code == 403
    quota.assert_not_awaited()
    openai_retrieval.assert_not_awaited()
    provider.generate_structured.assert_not_awaited()
    db.add.assert_not_called()


async def test_send_chat_message_enrolled_student_reaches_ollama_readiness_and_retrieval() -> None:
    """LOCAL-RAG-15B-4: a single production call for a real STUDENT with a
    real matching Enrollment, exercising authorization -> quota -> Ollama
    identity readiness gate -> identity retrieval -> chat generation, in
    that exact order -- the combined-path gap flagged as a CONCERN in
    LOCAL-RAG-15B-3 (every existing readiness/retrieval test uses a TEACHER,
    which bypasses authorization and therefore never proves this sequence
    for an actual enrolled STUDENT).

    `db.scalar`'s side_effect inspects which model the real statement
    targets (via `column_descriptions`) instead of assuming call order --
    clearer and less fragile than `_mock_db_with_enrollment`'s positional
    `side_effect=[enrollment, None]` list (flagged in LOCAL-RAG-15B-3)."""
    lesson_id = uuid.uuid4()
    course = _make_course()
    student = _make_student()
    enrollment = Enrollment(
        id=uuid.uuid4(),
        user_id=student.id,
        course_id=course.id,
        enrolled_at=datetime.now(UTC),
        progress_percent=0,
        completed_lessons_count=0,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow", course_id=course.id), course=course)

    def _scalar_side_effect(stmt):
        entity = stmt.column_descriptions[0]["entity"]
        return enrollment if entity is Enrollment else None

    db.scalar = AsyncMock(side_effect=_scalar_side_effect)

    identity = _identity()
    chunk, page, score = _fake_retrieved_chunk(page_number=4, lesson_id=lesson_id)
    provider = _FakeChatProvider(ChatAnswer(answer="ok [trang 4]", suggested_questions=[]))

    call_order: list[str] = []

    async def _tracking_authz(db, *, course, user):
        call_order.append("authorization")
        return await assert_can_view_lesson(db, course=course, user=user)

    async def _tracking_quota(_user_id):
        call_order.append("quota")

    async def _tracking_readiness(_db, *, lesson_id, identity):
        call_order.append("readiness")
        return _readiness(LessonEmbeddingStatus.READY, lesson_id=lesson_id)

    async def _tracking_identity_retrieval(
        _db, *, lesson_id, query, identity, current_slide_page=None
    ):
        call_order.append("retrieval")
        return [(chunk, page, score)]

    async def _tracking_generate(**_kwargs):
        call_order.append("generation")
        return ChatAnswer(answer="ok [trang 4]", suggested_questions=[])

    provider.generate_structured = AsyncMock(side_effect=_tracking_generate)

    with (
        patch(
            "app.services.ai.chat_service.assert_can_view_lesson",
            AsyncMock(side_effect=_tracking_authz),
        ),
        patch(
            "app.services.ai.chat_service.check_and_increment_ai_quota",
            AsyncMock(side_effect=_tracking_quota),
        ) as quota,
        patch(
            "app.services.ai.chat_service.check_lesson_embedding_readiness",
            AsyncMock(side_effect=_tracking_readiness),
        ) as readiness_check,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity",
            AsyncMock(side_effect=_tracking_identity_retrieval),
        ) as identity_retrieval,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock()
        ) as openai_retrieval,
    ):
        result = await chat_service.send_chat_message(
            db,
            user=student,
            lesson_id=lesson_id,
            prompt="what can I say in a shop?",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
            retrieval_identity=identity,
        )

    # 6. identity retrieval awaited with the correct lesson + identity
    identity_retrieval.assert_awaited_once_with(
        db,
        lesson_id=lesson_id,
        query="what can I say in a shop?",
        identity=identity,
        current_slide_page=None,
    )
    # 5. readiness checked with the correct lesson + identity
    readiness_check.assert_awaited_once_with(db, lesson_id=lesson_id, identity=identity)
    # 7. chat provider called (after retrieval, verified by call_order below)
    provider.generate_structured.assert_awaited_once()
    # 8. quota incremented exactly once
    quota.assert_awaited_once()
    # 9. legacy OpenAI retrieval never used on the successful identity path
    openai_retrieval.assert_not_awaited()
    # 10. exact ordering: authorization -> quota -> readiness -> retrieval -> generation
    assert call_order == ["authorization", "quota", "readiness", "retrieval", "generation"]
    assert result.content == "ok [trang 4]"  # grounded: cites the retrieved page 4
    assert result.sources is not None
    assert result.sources[0].page_number == 4


# --- LOCAL-RAG-15C-6A: previously-uncovered error branches -----------------------------


async def test_retrieval_identity_readiness_check_unexpected_exception_propagates() -> None:
    """If check_lesson_embedding_readiness() itself raises (e.g. an
    unexpected DB error) -- as opposed to returning a NOT_READY/NO_CHUNKS
    status -- send_chat_message() has no try/except around that call, so
    the raw exception propagates unchanged. Never wrapped into
    LessonEmbeddingNotReadyError, never falls back to OpenAI, never reaches
    retrieval or chat generation. Quota is already confirmed (by the
    current code order) to run before this check."""
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    provider = _FakeChatProvider(ChatAnswer(answer="unused", suggested_questions=[]))
    boom = RuntimeError("readiness check: unexpected DB error")

    with (
        patch(
            "app.services.ai.chat_service.check_lesson_embedding_readiness",
            AsyncMock(side_effect=boom),
        ),
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", AsyncMock()
        ) as identity_retrieval,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock()
        ) as openai_retrieval,
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()) as quota,
    ):
        with pytest.raises(RuntimeError) as exc_info:
            await chat_service.send_chat_message(
                db,
                user=user,
                lesson_id=lesson_id,
                prompt="q",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
                retrieval_identity=_identity(),
            )

    assert exc_info.value is boom
    identity_retrieval.assert_not_awaited()
    openai_retrieval.assert_not_awaited()
    provider.generate_structured.assert_not_awaited()
    quota.assert_awaited_once()  # confirms quota runs before readiness, per current code order
    db.commit.assert_awaited_once()  # Phase B: the question is saved before readiness runs
    # Not asserted: whether any pending ChatSession/ChatMessage "rolled back" --
    # this mock does not model a real Postgres transaction, so that would be
    # an unproven claim. db.add() IS called by this point in the real flow
    # (session + user_message, both before the readiness check).


async def test_send_chat_message_raises_lesson_not_found_error_when_course_missing() -> None:
    """Defensive branch (chat_service.py: `course = await db.get(Course, ...)`
    `if course is None: raise LessonNotFoundError("Course not found")`) --
    previously had no dedicated test. In practice this state cannot occur
    through normal API usage (Lesson.course_id is a NOT NULL FK with
    CASCADE delete, so a course can't be removed while a lesson pointing
    to it still exists) -- this test only proves the defensive code path
    itself behaves correctly, not that the state is reachable in production."""
    lesson_id = uuid.uuid4()
    db = MagicMock()

    async def _get(model, _obj_id):
        if model.__name__ == "Lesson":
            return _FakeLesson("Day 06: Agile Workflow")
        return None  # Course lookup misses

    db.get = AsyncMock(side_effect=_get)
    db.add = MagicMock()
    db.commit = AsyncMock()
    provider = _FakeChatProvider(ChatAnswer(answer="unused", suggested_questions=[]))

    with (
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()) as quota,
        patch(
            "app.services.ai.chat_service.check_lesson_embedding_readiness", AsyncMock()
        ) as readiness_check,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", AsyncMock()
        ) as identity_retrieval,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock()
        ) as openai_retrieval,
    ):
        with pytest.raises(chat_service.LessonNotFoundError) as exc_info:
            await chat_service.send_chat_message(
                db,
                user=_make_student(),
                lesson_id=lesson_id,
                prompt="q",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
            )

    assert "Course" in str(exc_info.value)
    quota.assert_not_awaited()
    readiness_check.assert_not_awaited()
    identity_retrieval.assert_not_awaited()
    openai_retrieval.assert_not_awaited()
    provider.generate_structured.assert_not_awaited()
    db.add.assert_not_called()
    db.commit.assert_not_awaited()


async def test_send_chat_message_propagates_quota_exceeded_http_exception() -> None:
    """check_and_increment_ai_quota() raises HTTPException(429) (the real
    implementation's own exception, rate_limit.py) when the daily limit is
    exceeded. This test only verifies send_chat_message() propagates that
    exact exception object unchanged and runs nothing past it -- it does
    NOT assert that HTTP 429 reaches a real client (that is the global
    HTTPException handler's responsibility, outside this service
    function). No real Redis connection is made; the quota function is
    fully mocked."""
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    provider = _FakeChatProvider(ChatAnswer(answer="unused", suggested_questions=[]))
    quota_exceeded = HTTPException(
        status_code=429, detail="Bạn đã đạt giới hạn 50 câu hỏi AI hôm nay."
    )

    with (
        patch(
            "app.services.ai.chat_service.check_and_increment_ai_quota",
            AsyncMock(side_effect=quota_exceeded),
        ),
        patch(
            "app.services.ai.chat_service.check_lesson_embedding_readiness", AsyncMock()
        ) as readiness_check,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", AsyncMock()
        ) as identity_retrieval,
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock()
        ) as openai_retrieval,
    ):
        with pytest.raises(HTTPException) as exc_info:
            await chat_service.send_chat_message(
                db,
                user=user,
                lesson_id=lesson_id,
                prompt="q",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
            )

    assert exc_info.value.status_code == 429
    readiness_check.assert_not_awaited()
    identity_retrieval.assert_not_awaited()
    openai_retrieval.assert_not_awaited()
    provider.generate_structured.assert_not_awaited()
    db.add.assert_not_called()
    db.commit.assert_not_awaited()


async def test_send_chat_message_propagates_commit_failure_without_retry() -> None:
    """If the ANSWER commit raises (e.g. a lost connection), the exception
    propagates unchanged. Retrieval and generation each ran exactly once
    before the failure -- no retry. The question was already committed (first
    commit), and the quota unit is refunded exactly once (Phase B). This only
    proves what this mock models -- it does NOT demonstrate a real Postgres
    rollback, which would require a real database."""
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    commit_error = RuntimeError("commit failed: connection lost")
    db.commit = AsyncMock(side_effect=[None, commit_error])  # question ok, answer fails
    provider = _FakeChatProvider(ChatAnswer(answer="ok", suggested_questions=[]))

    with (
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks", AsyncMock(return_value=[])
        ) as openai_retrieval,
        patch(
            "app.services.ai.chat_service.check_and_increment_ai_quota",
            AsyncMock(return_value="ai_quota:test"),
        ) as quota,
        patch("app.services.ai.chat_service.refund_ai_quota", AsyncMock(return_value=True)) as refund,
    ):
        with pytest.raises(RuntimeError) as exc_info:
            await chat_service.send_chat_message(
                db,
                user=user,
                lesson_id=lesson_id,
                prompt="q",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
            )

    assert exc_info.value is commit_error
    openai_retrieval.assert_awaited_once()
    provider.generate_structured.assert_awaited_once()
    assert db.commit.await_count == 2
    quota.assert_awaited_once()
    refund.assert_awaited_once_with("ai_quota:test")


# --- lesson-not-found raises a dedicated exception, not a bare ValueError ---------------


async def test_send_chat_message_raises_lesson_not_found_error_for_missing_lesson() -> None:
    db = MagicMock()
    db.get = AsyncMock(return_value=None)

    with pytest.raises(chat_service.LessonNotFoundError):
        await chat_service.send_chat_message(
            db,
            user=User(
                id=uuid.uuid4(),
                email="s@example.com",
                hashed_password="x",
                full_name="S",
                role=UserRole.TEACHER,
            ),
            lesson_id=uuid.uuid4(),
            prompt="q",
            current_slide_page=None,
            session_id=None,
            # `chat_provider` is required (2026-10-28 provider hardening) --
            # a throwaway double here, since this test never reaches the
            # point where it would actually be used.
            chat_provider=MagicMock(),
        )


def test_chat_service_module_has_no_reference_to_gemini_factory_at_all() -> None:
    """Strongest possible guard against a reintroduced silent default: the
    Gemini chat factory isn't just unused, it isn't imported."""
    assert not hasattr(chat_service, "get_chat_provider")


async def test_send_chat_message_requires_explicit_chat_provider_no_default() -> None:
    """Regression guard (2026-10-28 provider hardening): omitting
    `chat_provider` must raise immediately -- never silently construct a
    real Gemini chat provider the way the old `chat_provider or
    get_chat_provider()` default did. Raised at argument-binding time
    (before the function body runs at all), so no DB/mock setup is needed."""
    with pytest.raises(TypeError, match="chat_provider"):
        await chat_service.send_chat_message(
            MagicMock(),
            user=User(
                id=uuid.uuid4(),
                email="s@example.com",
                hashed_password="x",
                full_name="S",
                role=UserRole.TEACHER,
            ),
            lesson_id=uuid.uuid4(),
            prompt="q",
            current_slide_page=None,
            session_id=None,
        )


# --- message feedback: ownership -------------------------------------------------------


def _mock_db_for_feedback(*, message, session, existing_feedback=None) -> MagicMock:
    db = MagicMock()

    async def _get(model, _id):
        if model.__name__ == "ChatMessage":
            return message
        if model.__name__ == "ChatSession":
            return session
        return None

    db.get = AsyncMock(side_effect=_get)
    db.scalar = AsyncMock(return_value=existing_feedback)
    db.add = MagicMock()
    db.commit = AsyncMock()
    return db


def _make_message_and_session(*, owner_id: uuid.UUID) -> tuple[ChatMessage, ChatSession]:
    session = ChatSession(
        id=uuid.uuid4(), user_id=owner_id, lesson_id=uuid.uuid4(), title="Hỏi đáp mới"
    )
    message = ChatMessage(
        id=uuid.uuid4(), session_id=session.id, role=ChatRole.ASSISTANT, content="hi"
    )
    return message, session


async def test_set_message_feedback_allows_owner() -> None:
    owner = User(id=uuid.uuid4(), email="o@example.com", hashed_password="x", full_name="Owner")
    message, session = _make_message_and_session(owner_id=owner.id)
    db = _mock_db_for_feedback(message=message, session=session)

    await chat_service.set_message_feedback(
        db, user=owner, message_id=message.id, rating="like"
    )

    db.add.assert_called_once()
    db.commit.assert_awaited()


async def test_set_message_feedback_rejects_non_owner() -> None:
    owner = User(id=uuid.uuid4(), email="o@example.com", hashed_password="x", full_name="Owner")
    other = User(id=uuid.uuid4(), email="x@example.com", hashed_password="x", full_name="Other")
    message, session = _make_message_and_session(owner_id=owner.id)
    db = _mock_db_for_feedback(message=message, session=session)

    with pytest.raises(HTTPException) as exc_info:
        await chat_service.set_message_feedback(
            db, user=other, message_id=message.id, rating="like"
        )

    assert exc_info.value.status_code == 403
    db.add.assert_not_called()


async def test_set_message_feedback_raises_value_error_when_message_missing() -> None:
    db = _mock_db_for_feedback(message=None, session=None)
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )

    with pytest.raises(ValueError, match="Message not found"):
        await chat_service.set_message_feedback(
            db, user=user, message_id=uuid.uuid4(), rating="like"
        )


# --- LOCAL-RAG-15C-9B: send_chat_message() total timing instrumentation ---------------
# `time.monotonic` is patched at chat_service's own module reference only --
# rag_service.py/ollama provider modules each hold their own separate
# `time.monotonic` reference, untouched by this patch, so the fake sequence
# below is consumed solely by this function's two new instrumentation calls.


async def test_ai_tutor_request_timing_logged_once_on_success(caplog) -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    answer = ChatAnswer(answer="ok", suggested_questions=[])
    provider = _FakeChatProvider(answer)

    # Call order in the success path: total_start (function entry), then
    # total_seconds (right before return) -- exactly 2 calls.
    fake_times = iter([100.0, 103.7])
    with _patched_rag_and_quota([]), patch(
        "app.services.ai.chat_service.time.monotonic", side_effect=lambda: next(fake_times)
    ), caplog.at_level("INFO", logger="tlearn.ai_usage"):
        result = await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt="what is a blocker?",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
        )

    timing_records = [
        r for r in caplog.records if r.getMessage().startswith("ai_tutor_request_timing")
    ]
    assert len(timing_records) == 1
    total_seconds, logged_lesson_id = timing_records[0].args
    assert total_seconds == pytest.approx(3.7)
    assert logged_lesson_id == lesson_id
    # instrumentation must not alter the function's actual return value
    # No retrieved slide context -> the ungrounded answer is replaced (Phase B).
    assert result.content == chat_service.NO_SLIDE_EVIDENCE_TEXT


async def test_ai_tutor_request_timing_not_logged_on_commit_failure(caplog) -> None:
    """Error paths (here: db.commit() failing) must never emit the success
    timing event -- it is logged only right before the function returns
    successfully, and this function has no except-and-log-anyway path."""
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    db.commit = AsyncMock(side_effect=RuntimeError("commit failed: connection lost"))
    provider = _FakeChatProvider(ChatAnswer(answer="ok", suggested_questions=[]))

    with _patched_rag_and_quota([]), caplog.at_level("INFO", logger="tlearn.ai_usage"):
        with pytest.raises(RuntimeError):
            await chat_service.send_chat_message(
                db,
                user=user,
                lesson_id=lesson_id,
                prompt="q",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
            )

    timing_records = [
        r for r in caplog.records if r.getMessage().startswith("ai_tutor_request_timing")
    ]
    assert len(timing_records) == 0


async def test_ai_tutor_request_timing_log_never_contains_prompt_or_answer_content(
    caplog,
) -> None:
    lesson_id = uuid.uuid4()
    user = User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.TEACHER,
    )
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    secret_prompt = "UNIQUE_PROMPT_SHOULD_NEVER_APPEAR_IN_TIMING_LOG"
    secret_answer = "UNIQUE_ANSWER_SHOULD_NEVER_APPEAR_IN_TIMING_LOG"
    provider = _FakeChatProvider(ChatAnswer(answer=secret_answer, suggested_questions=[]))

    with _patched_rag_and_quota([]), caplog.at_level("INFO", logger="tlearn.ai_usage"):
        await chat_service.send_chat_message(
            db,
            user=user,
            lesson_id=lesson_id,
            prompt=secret_prompt,
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
        )

    timing_records = [
        r for r in caplog.records if r.getMessage().startswith("ai_tutor_request_timing")
    ]
    assert len(timing_records) == 1
    assert secret_prompt not in caplog.text
    assert secret_answer not in caplog.text


# --- LOCAL-AI-12E: full-lesson-summary mode ---------------------------------
# `mode="full_lesson_summary"` is only ever set by an explicit request
# field from the frontend (never inferred from `prompt` text by
# chat_service itself). Bypasses top-k/similarity retrieval and
# SlideChunk/ChunkEmbedding entirely via get_all_lesson_slide_pages(),
# which is mocked here -- no real DB call.


@contextmanager
def _patched_full_lesson_and_quota(pages: list):
    with (
        patch(
            "app.services.ai.chat_service.get_all_lesson_slide_pages",
            AsyncMock(return_value=pages),
        ),
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()),
    ):
        yield


def _fake_slide_page(*, page_number: int, text: str, slide_deck_id: uuid.UUID | None = None):
    return SlidePage(
        id=uuid.uuid4(),
        slide_deck_id=slide_deck_id or uuid.uuid4(),
        page_number=page_number,
        title=f"Page {page_number}",
        extracted_text=text,
    )


def _teacher_user() -> User:
    # TEACHER bypasses the enrollment check in assert_can_view_lesson(),
    # same convention every other test above uses for tests not focused on
    # authorization itself.
    return User(
        id=uuid.uuid4(),
        email="t@example.com",
        hashed_password="x",
        full_name="Teacher",
        role=UserRole.TEACHER,
    )


async def test_default_mode_never_calls_full_lesson_retrieval() -> None:
    """Regression guard: omitting `mode` (or "default") must not touch
    get_all_lesson_slide_pages at all -- the existing top-5 path is
    untouched."""
    lesson_id = uuid.uuid4()
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    provider = _FakeChatProvider(ChatAnswer(answer="ok", suggested_questions=[]))

    with (
        _patched_rag_and_quota([]),
        patch(
            "app.services.ai.chat_service.get_all_lesson_slide_pages",
            AsyncMock(),
        ) as full_lesson_mock,
    ):
        await chat_service.send_chat_message(
            db,
            user=_teacher_user(),
            lesson_id=lesson_id,
            prompt="what is a blocker?",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
        )

    full_lesson_mock.assert_not_awaited()


async def test_full_lesson_mode_includes_all_slides_with_content_in_sources() -> None:
    lesson_id = uuid.uuid4()
    db = _mock_db(_FakeLesson("Lesson 1: Introducing Yourself"))
    pages = [_fake_slide_page(page_number=n, text=f"Slide {n} content") for n in range(1, 19)]
    provider = _FakeChatProvider(ChatAnswer(answer="Tóm tắt toàn bài.", suggested_questions=[]))

    with _patched_full_lesson_and_quota(pages):
        result = await chat_service.send_chat_message(
            db,
            user=_teacher_user(),
            lesson_id=lesson_id,
            prompt="Tóm tắt toàn bài",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
            mode="full_lesson_summary",
        )

    assert result.sources is not None
    assert len(result.sources) == 18
    assert [s.page_number for s in result.sources] == list(range(1, 19))


async def test_full_lesson_mode_system_prompt_contains_every_slide_in_page_order() -> None:
    lesson_id = uuid.uuid4()
    db = _mock_db(_FakeLesson("Lesson 1: Introducing Yourself"))
    pages = [_fake_slide_page(page_number=n, text=f"Unique marker slide {n}") for n in (1, 2, 3)]
    provider = _FakeChatProvider(ChatAnswer(answer="ok", suggested_questions=[]))

    with _patched_full_lesson_and_quota(pages):
        await chat_service.send_chat_message(
            db,
            user=_teacher_user(),
            lesson_id=lesson_id,
            prompt="Tóm tắt toàn bài",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
            mode="full_lesson_summary",
        )

    _, kwargs = provider.generate_structured.call_args
    system_prompt = kwargs["system_prompt"]
    pos1 = system_prompt.index("Unique marker slide 1")
    pos2 = system_prompt.index("Unique marker slide 2")
    pos3 = system_prompt.index("Unique marker slide 3")
    assert pos1 < pos2 < pos3


async def test_full_lesson_mode_marks_empty_slide_and_excludes_it_from_citable_pages() -> None:
    lesson_id = uuid.uuid4()
    db = _mock_db(_FakeLesson("Lesson 1: Introducing Yourself"))
    pages = [
        _fake_slide_page(page_number=1, text="Real content"),
        _fake_slide_page(page_number=2, text="   "),  # whitespace-only
    ]
    # Model tries to cite page 2 (the empty one) -- must be filtered out,
    # exactly like the existing hallucinated-citation protection for
    # default mode (CITATION_PATTERN ∩ retrieved_page_numbers).
    answer = ChatAnswer(
        answer="Nội dung [trang 1] và [trang 2].", suggested_questions=[]
    )
    provider = _FakeChatProvider(answer)

    with _patched_full_lesson_and_quota(pages):
        result = await chat_service.send_chat_message(
            db,
            user=_teacher_user(),
            lesson_id=lesson_id,
            prompt="Tóm tắt toàn bài",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
            mode="full_lesson_summary",
        )

    _, kwargs = provider.generate_structured.call_args
    assert "trang 2" in kwargs["system_prompt"]  # empty slide is still flagged to the model
    assert result.cited_pages == [1]  # page 2 never becomes a real citation
    assert result.sources is not None
    assert [s.page_number for s in result.sources] == [1]  # empty slide not a "source"


async def test_full_lesson_mode_handles_lesson_with_no_ready_slides() -> None:
    """No READY deck (get_all_lesson_slide_pages returns []) must not
    crash and must not fabricate a "summary succeeded" result -- it still
    calls the provider once (so the AI can respond appropriately) with a
    prompt that honestly states there is nothing to summarize."""
    lesson_id = uuid.uuid4()
    db = _mock_db(_FakeLesson("Lesson 1: Introducing Yourself"))
    provider = _FakeChatProvider(
        ChatAnswer(answer="Bài học này chưa có nội dung.", suggested_questions=[])
    )

    with _patched_full_lesson_and_quota([]):
        result = await chat_service.send_chat_message(
            db,
            user=_teacher_user(),
            lesson_id=lesson_id,
            prompt="Tóm tắt toàn bài",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
            mode="full_lesson_summary",
        )

    assert result.sources is None
    assert result.cited_pages is None
    provider.generate_structured.assert_awaited_once()


async def test_full_lesson_mode_increments_quota_exactly_once() -> None:
    lesson_id = uuid.uuid4()
    db = _mock_db(_FakeLesson("Lesson 1: Introducing Yourself"))
    pages = [_fake_slide_page(page_number=n, text=f"Slide {n}") for n in (1, 2)]
    provider = _FakeChatProvider(ChatAnswer(answer="ok", suggested_questions=[]))

    with (
        patch(
            "app.services.ai.chat_service.get_all_lesson_slide_pages",
            AsyncMock(return_value=pages),
        ),
        patch(
            "app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock()
        ) as quota,
    ):
        await chat_service.send_chat_message(
            db,
            user=_teacher_user(),
            lesson_id=lesson_id,
            prompt="Tóm tắt toàn bài",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
            mode="full_lesson_summary",
        )

    quota.assert_awaited_once()


async def test_full_lesson_mode_rejects_unenrolled_student_before_slide_retrieval() -> None:
    """Authorization still runs before full-lesson retrieval -- a student
    not enrolled in the course is rejected exactly like default mode,
    never reaching get_all_lesson_slide_pages."""
    lesson_id = uuid.uuid4()
    course = Course(
        id=uuid.uuid4(), title="t", description="", level=CourseLevel.BEGINNER,
        teacher_id=uuid.uuid4(),
    )
    student = User(
        id=uuid.uuid4(), email="s@example.com", hashed_password="x",
        full_name="S", role=UserRole.STUDENT,
    )
    db = _mock_db_with_enrollment(
        _FakeLesson("Lesson 1", course_id=course.id),
        course=course,
        user_id=student.id,
        enrolled_course_id=None,  # not enrolled in any course
    )
    provider = _FakeChatProvider(ChatAnswer(answer="ok", suggested_questions=[]))

    with patch(
        "app.services.ai.chat_service.get_all_lesson_slide_pages", AsyncMock()
    ) as full_lesson_mock:
        with pytest.raises(HTTPException) as exc_info:
            await chat_service.send_chat_message(
                db,
                user=student,
                lesson_id=lesson_id,
                prompt="Tóm tắt toàn bài",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
                mode="full_lesson_summary",
            )

    assert exc_info.value.status_code == 403
    full_lesson_mock.assert_not_awaited()


async def test_full_lesson_mode_propagates_ollama_error_without_fake_success() -> None:
    lesson_id = uuid.uuid4()
    db = _mock_db(_FakeLesson("Lesson 1: Introducing Yourself"))
    pages = [_fake_slide_page(page_number=1, text="Slide 1")]
    provider = _FakeChatProvider(ChatAnswer(answer="unused", suggested_questions=[]))
    provider.generate_structured = AsyncMock(side_effect=ValueError("Ollama request failed"))

    with _patched_full_lesson_and_quota(pages):
        with pytest.raises(ValueError, match="Ollama request failed"):
            await chat_service.send_chat_message(
                db,
                user=_teacher_user(),
                lesson_id=lesson_id,
                prompt="Tóm tắt toàn bài",
                current_slide_page=None,
                session_id=None,
                chat_provider=provider,
                mode="full_lesson_summary",
            )


# --- LOCAL-AI-12E Phase 4F: explicit num_ctx for full-lesson-summary mode ---
# (Option A) and the corresponding prompt improvements (Option B).


def _real_ollama_provider_with_mocked_generate(answer: ChatAnswer) -> OllamaChatProvider:
    """A genuine OllamaChatProvider instance (so isinstance() checks in
    send_chat_message() pass) with generate_structured replaced at the
    instance level -- no real HTTP call is ever made."""
    provider = OllamaChatProvider(base_url="http://test-ollama:11434", model="qwen3:8b")
    provider.generate_structured = AsyncMock(return_value=answer)
    return provider


async def test_full_lesson_mode_passes_num_ctx_options_to_real_ollama_provider() -> None:
    lesson_id = uuid.uuid4()
    db = _mock_db(_FakeLesson("Lesson 1: Introducing Yourself"))
    pages = [_fake_slide_page(page_number=1, text="Slide 1")]
    provider = _real_ollama_provider_with_mocked_generate(
        ChatAnswer(answer="ok", suggested_questions=["Câu hỏi 1?"])
    )

    with _patched_full_lesson_and_quota(pages):
        await chat_service.send_chat_message(
            db,
            user=_teacher_user(),
            lesson_id=lesson_id,
            prompt="Tóm tắt toàn bài",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
            mode="full_lesson_summary",
        )

    _, kwargs = provider.generate_structured.call_args
    assert kwargs["options"] == {"num_ctx": FULL_LESSON_NUM_CTX}
    assert FULL_LESSON_NUM_CTX == 8192


async def test_default_mode_never_passes_options_even_with_real_ollama_provider() -> None:
    """Regression guard (Option A scope): default-mode chat must NOT gain
    `options` just because the resolved provider happens to be Ollama --
    only full_lesson_summary mode may pass it."""
    lesson_id = uuid.uuid4()
    db = _mock_db(_FakeLesson("Day 06: Agile Workflow"))
    provider = _real_ollama_provider_with_mocked_generate(
        ChatAnswer(answer="ok", suggested_questions=[])
    )

    with _patched_rag_and_quota([]):
        await chat_service.send_chat_message(
            db,
            user=_teacher_user(),
            lesson_id=lesson_id,
            prompt="what is a blocker?",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
        )

    _, kwargs = provider.generate_structured.call_args
    assert "options" not in kwargs


async def test_full_lesson_mode_does_not_pass_options_to_non_ollama_provider() -> None:
    """Regression guard (Option A scope): a non-Ollama provider (e.g. the
    default-mode Gemini fallback, or any test double that only implements
    the shared ChatProvider interface) must never receive `options` --
    GeminiChatProvider.generate_structured() has no such parameter and
    would raise TypeError if it did."""
    lesson_id = uuid.uuid4()
    db = _mock_db(_FakeLesson("Lesson 1: Introducing Yourself"))
    pages = [_fake_slide_page(page_number=1, text="Slide 1")]
    provider = _FakeChatProvider(ChatAnswer(answer="ok", suggested_questions=[]))

    with _patched_full_lesson_and_quota(pages):
        await chat_service.send_chat_message(
            db,
            user=_teacher_user(),
            lesson_id=lesson_id,
            prompt="Tóm tắt toàn bài",
            current_slide_page=None,
            session_id=None,
            chat_provider=provider,
            mode="full_lesson_summary",
        )

    _, kwargs = provider.generate_structured.call_args
    assert "options" not in kwargs


def test_full_lesson_prompt_instructs_full_coverage_and_conciseness() -> None:
    """Option B.A/B.B: the prompt must explicitly prioritize covering every
    slide over writing long, detailed answers for just the first ones."""
    template = FULL_LESSON_SYSTEM_PROMPT_TEMPLATE
    assert "BAO QUÁT TOÀN BỘ" in template
    assert "GIẢM độ chi tiết" in template
    assert "KHÔNG chép lại nguyên văn" in template


def test_full_lesson_prompt_instructs_connected_narrative_not_disjoint_list() -> None:
    """Option B.A: connect slides into one coherent picture, not a
    disjoint per-slide list."""
    template = FULL_LESSON_SYSTEM_PROMPT_TEMPLATE
    assert "BỨC TRANH TỔNG THỂ" in template


def test_full_lesson_prompt_instructs_real_questions_not_phrases() -> None:
    """Option B.D: suggested_questions must be real, complete questions --
    not greetings/sample phrases/statements/irrelevant content."""
    template = FULL_LESSON_SYSTEM_PROMPT_TEMPLATE
    assert "CÂU HỎI HOÀN CHỈNH" in template
    assert "lời chào" in template
    assert "câu mẫu hội thoại" in template
    assert "câu khẳng định không phải" in template


def test_full_lesson_prompt_still_does_not_claim_full_coverage_if_data_incomplete() -> None:
    """Option B.B: must not claim full coverage when the actual generated
    content doesn't support it -- this requirement was already present
    before Phase 4F and must remain."""
    template = FULL_LESSON_SYSTEM_PROMPT_TEMPLATE
    assert "KHÔNG khẳng định đã bao" in template


def test_default_system_prompt_template_separates_slide_and_supplementary_parts() -> None:
    """Phase B contract: the default-mode prompt keeps the two-part split and
    never borrows the full-lesson summary instructions."""
    assert '"answer"' in chat_service.SYSTEM_PROMPT_TEMPLATE
    assert '"supplementary"' in chat_service.SYSTEM_PROMPT_TEMPLATE
    assert "{supplementary_label}" in chat_service.SYSTEM_PROMPT_TEMPLATE
    assert "{history}" in chat_service.SYSTEM_PROMPT_TEMPLATE
    assert "BAO QUÁT TOÀN BỘ" not in chat_service.SYSTEM_PROMPT_TEMPLATE
