"""Dual-query retrieval: when to rewrite, rewrite validation + failure fallback, merging
by best rank, and the orchestration inside chat_service. Nothing here calls Ollama."""

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.enums import UserRole
from app.models.user import User
from app.services.ai import chat_service, query_rewrite
from app.services.ai.chat_service import ChatAnswer
from app.services.ai.ollama_chat_provider import OllamaChatError, OllamaChatProvider
from app.services.ai.query_rewrite import (
    QueryRewrite,
    merge_by_best_rank,
    needs_rewrite,
    preserves_english_terms,
    rewrite_to_english,
)
from test_chat_service_gemini_compat import _FakeLesson, _mock_db


def _item(page_number: int, score: float = 0.5):
    chunk = MagicMock()
    chunk.id = f"chunk-{page_number}"
    page = MagicMock()
    page.page_number = page_number
    return (chunk, page, score)


def _pages(merged) -> list[int]:
    return [page.page_number for _c, page, _s in merged]


# --- when to rewrite -------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "When do we use am, is, are?",  # clear English
        "my, your",  # very short English
        "present perfect",  # English technical term
        "verb to be",
        "What is the difference between my and mine?",
        "greetings",
        "",
    ],
)
def test_clear_english_is_never_rewritten(question: str) -> None:
    assert needs_rewrite(question) is False


@pytest.mark.parametrize(
    "question",
    [
        "Khi nào mình dùng am, is, are?",  # Vietnamese
        "Bài đối thoại ở câu lạc bộ tiếng Anh nói về gì?",
        "Dùng am hay is với she?",  # mixed
        "Cho ví dụ về possessive adjectives",  # mixed
        "khi nao dung am is are",  # Vietnamese typed without tone marks
        "gioi thieu ten tuoi cua minh",
    ],
)
def test_vietnamese_and_mixed_questions_are_rewritten(question: str) -> None:
    assert needs_rewrite(question) is True


def test_a_single_stray_unaccented_word_does_not_trigger_a_rewrite() -> None:
    assert needs_rewrite("what does noi mean") is False


# --- the rewrite must keep the English terms -------------------------------------------


@pytest.mark.parametrize(
    ("original", "rewrite", "ok"),
    [
        ("Khi nào mình dùng am, is, are?", "When do I use am, is, are?", True),
        ("my và mine khác nhau thế nào?", "What is the difference between my and mine?", True),
        ("Khi nào dùng present perfect?", "When is the Present Perfect used?", True),  # case-insensitive
        ("my và mine khác nhau thế nào?", "What is the difference between possessives?", False),  # dropped
        ("Khi nào dùng am, is, are?", "When do I use the verb to be?", False),  # am/is/are lost
        ("Tính từ sở hữu my, your", "How are the possessive pronouns my, your used?", True),
    ],
)
def test_rewrite_must_preserve_english_terms(original: str, rewrite: str, ok: bool) -> None:
    assert preserves_english_terms(original, rewrite) is ok


# --- rewrite_to_english: success and every failure falls back to None -------------------


def _provider(result=None, *, side_effect=None) -> MagicMock:
    provider = MagicMock()
    provider.generate_structured = AsyncMock(return_value=result, side_effect=side_effect)
    return provider


async def test_rewrite_returns_the_validated_english_query() -> None:
    p = _provider(QueryRewrite(english_query='"When do I use am, is, are?"'))
    assert await rewrite_to_english("Khi nào mình dùng am, is, are?", chat_provider=p) == "When do I use am, is, are?"
    kwargs = p.generate_structured.await_args.kwargs
    assert kwargs["response_model"] is QueryRewrite
    assert "options" not in kwargs  # only a real OllamaChatProvider gets Ollama options


async def test_rewrite_passes_short_deterministic_options_only_to_ollama_provider() -> None:
    p = MagicMock(spec=OllamaChatProvider)
    p.generate_structured = AsyncMock(return_value=QueryRewrite(english_query="When do I use am, is, are?"))
    await rewrite_to_english("Khi nào mình dùng am, is, are?", chat_provider=p)
    assert p.generate_structured.await_args.kwargs["options"] == {"temperature": 0, "num_predict": 80}


@pytest.mark.parametrize(
    "result",
    [
        QueryRewrite(english_query=""),  # empty
        QueryRewrite(english_query="   "),
        QueryRewrite(english_query="khi nào mình dùng am, is, are?"),  # unchanged
        QueryRewrite(english_query="When do I use the verb to be?"),  # dropped am/is/are
        None,
    ],
)
async def test_unusable_rewrite_returns_none(result) -> None:
    assert await rewrite_to_english("Khi nào mình dùng am, is, are?", chat_provider=_provider(result)) is None


async def test_rewrite_error_returns_none_instead_of_raising() -> None:
    p = _provider(side_effect=OllamaChatError("down"))
    assert await rewrite_to_english("Khi nào mình dùng am, is, are?", chat_provider=p) is None


async def test_rewrite_timeout_returns_none(monkeypatch) -> None:
    async def slow(**_kwargs):
        await asyncio.sleep(5)

    p = MagicMock()
    p.generate_structured = slow
    monkeypatch.setattr(query_rewrite, "REWRITE_TIMEOUT_SECONDS", 0.05)
    assert await rewrite_to_english("Khi nào mình dùng am, is, are?", chat_provider=p) is None


def test_protected_terms_ignore_ascii_fragments_of_accented_vietnamese_words() -> None:
    from app.services.ai.query_rewrite import protected_terms

    assert protected_terms("Khi nào mình dùng am, is, are?") == {"am", "is", "are"}
    assert protected_terms("my và mine khác nhau thế nào?") == {"my", "mine"}
    assert protected_terms("Dùng am hay is với she?") == {"am", "is", "she"}
    assert protected_terms("Tính từ sở hữu my, your dùng như thế nào?") == {"my", "your"}
    assert protected_terms("Khi nào dùng present perfect?") == {"present", "perfect"}


# --- merge by best rank ------------------------------------------------------------------


def test_merge_orders_by_best_rank_across_queries_and_deduplicates() -> None:
    primary = [_item(13), _item(4), _item(5), _item(14), _item(7)]
    secondary = [_item(8), _item(10), _item(13), _item(18), _item(17)]
    merged = merge_by_best_rank([primary, secondary], limit=5)
    pages = _pages(merged)
    assert len(pages) == len(set(pages)) == 5  # no duplicates, cut to limit
    assert pages[:2] == [13, 8]  # both are rank 1 in their own list; 13 was also found by the other query
    assert 8 in pages and 10 in pages and 4 in pages  # best of both lists survive


def test_chunk_found_by_both_queries_wins_a_tie_on_best_rank() -> None:
    primary = [_item(1), _item(2)]
    secondary = [_item(3), _item(1)]
    # 1: ranks [1,2]; 3: rank 1 only -> 1 first despite equal best rank
    assert _pages(merge_by_best_rank([primary, secondary], limit=3)) == [1, 3, 2]


def test_cosine_scores_are_never_added_or_averaged() -> None:
    # A very high score at a poor rank must not beat a rank-1 chunk, and the score kept is
    # the one from the list where the chunk ranked best (not a combination).
    primary = [_item(1, 0.30)]
    secondary = [_item(9, 0.99), _item(8, 0.98), _item(1, 0.97)]
    merged = merge_by_best_rank([primary, secondary], limit=3)
    assert _pages(merged)[0] in (1, 9)  # both are rank 1 somewhere
    page1 = next(r for r in merged if r[1].page_number == 1)
    assert page1[2] == 0.30  # best rank came from `primary`; its own score is kept, 0.97 is ignored


def test_empty_secondary_keeps_the_primary_order() -> None:
    primary = [_item(13), _item(4), _item(5)]
    assert _pages(merge_by_best_rank([primary, []], limit=5)) == [13, 4, 5]


# --- orchestration in chat_service -------------------------------------------------------


def _fake_retrieval(table: dict[str, list]):
    """retrieve_relevant_chunks_by_identity stub: ranking depends on the query text."""
    calls: list[str] = []

    async def retrieve(db, *, lesson_id, query, identity, current_slide_page=None, top_k=5):
        calls.append(query)
        return table[query]

    return retrieve, calls


VI = "Khi nào mình dùng am, is, are?"
EN = "When do I use am, is, are?"


async def _dual(table, *, rewrite_result):
    retrieve, calls = _fake_retrieval(table)
    rewrite = AsyncMock(return_value=rewrite_result)
    with (
        patch("app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", retrieve),
        patch("app.services.ai.chat_service.rewrite_to_english", rewrite),
    ):
        out = await chat_service._retrieve_dual_query(
            MagicMock(), lesson_id=uuid.uuid4(), query=table["query"], identity=MagicMock(),
            current_slide_page=None, chat_provider=MagicMock(), user_id="u",
        )
    return out, calls, rewrite


async def test_vietnamese_question_searches_both_queries_and_surfaces_the_grammar_slide() -> None:
    table = {
        "query": VI,
        VI: [_item(13), _item(4), _item(5), _item(14), _item(7)],  # slide 8 missed (as measured)
        EN: [_item(8), _item(10), _item(18), _item(17), _item(9)],
    }
    out, calls, rewrite = await _dual(table, rewrite_result=EN)
    assert calls == [VI, EN]  # original always first, then the rewrite
    rewrite.assert_awaited_once()  # at most one rewrite per request
    assert 8 in _pages(out) and len(out) == 5
    assert _pages(out).index(8) <= 1


async def test_clear_english_question_makes_no_rewrite_and_one_retrieval() -> None:
    q = "When do we use am, is, are?"
    out, calls, rewrite = await _dual({"query": q, q: [_item(8), _item(10)]}, rewrite_result="x")
    assert calls == [q]
    rewrite.assert_not_awaited()
    assert _pages(out) == [8, 10]


async def test_failed_rewrite_falls_back_to_the_original_ranking_exactly() -> None:
    primary = [_item(13), _item(4), _item(5)]
    out, calls, _ = await _dual({"query": VI, VI: primary}, rewrite_result=None)
    assert calls == [VI]
    assert out == primary


async def test_secondary_retrieval_error_falls_back_to_original() -> None:
    primary = [_item(13), _item(4)]

    async def retrieve(db, *, lesson_id, query, identity, current_slide_page=None, top_k=5):
        if query == EN:
            raise RuntimeError("vector query failed")
        return primary

    with (
        patch("app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", retrieve),
        patch("app.services.ai.chat_service.rewrite_to_english", AsyncMock(return_value=EN)),
    ):
        out = await chat_service._retrieve_dual_query(
            MagicMock(), lesson_id=uuid.uuid4(), query=VI, identity=MagicMock(),
            current_slide_page=None, chat_provider=MagicMock(), user_id="u",
        )
    assert out == primary


async def test_original_retrieval_failure_is_not_hidden_by_the_rewrite() -> None:
    async def retrieve(*a, **k):
        raise RuntimeError("embedding service down")

    with (
        patch("app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", retrieve),
        patch("app.services.ai.chat_service.rewrite_to_english", AsyncMock()) as rewrite,
    ):
        with pytest.raises(RuntimeError):
            await chat_service._retrieve_dual_query(
                MagicMock(), lesson_id=uuid.uuid4(), query=VI, identity=MagicMock(),
                current_slide_page=None, chat_provider=MagicMock(), user_id="u",
            )
    rewrite.assert_not_awaited()  # the primary failure surfaces first; no wasted LLM call


# --- end to end through send_chat_message (fake provider, mocked DB) ---------------------


async def test_tutor_still_answers_when_the_rewrite_call_fails() -> None:
    """The provider fails for the rewrite request only; the answer request succeeds."""
    chunk8, page8 = MagicMock(), MagicMock()
    chunk8.id, chunk8.chunk_text = uuid.uuid4(), "am/is/are with I, he, she"
    page8.page_number, page8.title = 8, "Grammar"

    async def generate(*, response_model, **kwargs):
        if response_model is QueryRewrite:
            raise OllamaChatError("rewrite failed")
        return ChatAnswer(answer="Use am with I [trang 8].", suggested_questions=[])

    provider = MagicMock()
    provider.generate_structured = AsyncMock(side_effect=generate)
    db = _mock_db(_FakeLesson("L"))
    user = User(id=uuid.uuid4(), email="t@x.com", hashed_password="x", full_name="T", role=UserRole.TEACHER)
    readiness = MagicMock(status=chat_service.LessonEmbeddingStatus.READY)

    with (
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock(return_value="k")),
        patch("app.services.ai.chat_service.refund_ai_quota", AsyncMock()) as refund,
        patch("app.services.ai.chat_service._load_session_messages", AsyncMock(return_value=[])),
        patch("app.services.ai.chat_service.check_lesson_embedding_readiness", AsyncMock(return_value=readiness)),
        patch(
            "app.services.ai.chat_service.retrieve_relevant_chunks_by_identity",
            AsyncMock(return_value=[(chunk8, page8, 0.7)]),
        ) as retrieve,
    ):
        result = await chat_service.send_chat_message(
            db, user=user, lesson_id=uuid.uuid4(), prompt=VI, current_slide_page=None, session_id=None,
            chat_provider=provider, retrieval_identity=MagicMock(),
        )

    assert result.cited_pages == [8]
    assert retrieve.await_count == 1  # rewrite failed -> original query only
    assert provider.generate_structured.await_count == 2  # one rewrite attempt + one answer
    refund.assert_not_awaited()  # a rewrite failure is not a request failure: nothing refunded
