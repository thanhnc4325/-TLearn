"""D3: citation markers in the visible answer must match the pages of THIS answer.
Pure-function tests for `sanitize_citations`, then the same rules through
`_compose_answer` and `send_chat_message` (default and full-lesson modes)."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.enums import UserRole
from app.models.user import User
from app.services.ai import chat_service
from app.services.ai.chat_service import ChatAnswer
from app.services.ai.citations import sanitize_citations
from test_chat_service_gemini_compat import _FakeLesson, _mock_db

VALID = {2, 8, 9}


# --- 1. valid marker ---------------------------------------------------------------------


def test_valid_marker_is_kept_unchanged() -> None:
    text, cited = sanitize_citations("Use am with I [trang 8].", VALID)
    assert text == "Use am with I [trang 8]." and cited == [8]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Use am [Trang 8].", "Use am [trang 8]."),
        ("Use am [page 8].", "Use am [trang 8]."),
        ("Use am [trang8].", "Use am [trang 8]."),
        ("See [trang 8, 9].", "See [trang 8] [trang 9]."),
        ("See [trang 8 và 9].", "See [trang 8] [trang 9]."),
        ("See [trang 8 and 9].", "See [trang 8] [trang 9]."),
    ],
)
def test_accepted_forms_are_normalised(raw: str, expected: str) -> None:
    assert sanitize_citations(raw, VALID)[0] == expected


# --- 2 + 3. page not retrieved / outside the deck ---------------------------------------


def test_marker_for_a_page_that_was_not_retrieved_is_removed_from_the_text() -> None:
    text, cited = sanitize_citations("Slides say so [trang 17].", VALID)
    assert "[trang 17]" not in text and "17" not in text
    assert text == "Slides say so." and cited == []


def test_marker_for_a_page_outside_the_deck_is_removed() -> None:
    text, cited = sanitize_citations("Look at [trang 99] and [trang 0].", VALID)
    assert "[" not in text and cited == []


# --- 4. duplicates -----------------------------------------------------------------------


def test_adjacent_duplicate_markers_collapse_and_cited_pages_are_unique() -> None:
    text, cited = sanitize_citations("Rule [trang 8][trang 8] [trang 8].", VALID)
    assert text == "Rule [trang 8]."
    assert cited == [8]


def test_a_repeated_citation_in_different_sentences_is_kept() -> None:
    text, cited = sanitize_citations("A [trang 8]. B [trang 9]. C [trang 8].", VALID)
    assert text.count("[trang 8]") == 2 and cited == [8, 9]


# --- 5. malformed markers ----------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "Rule [trang abc] here.",
        "Rule [trang] here.",
        "Rule [trang 8 - 9] here.",
        "Rule [page eight] here.",
        "Rule [trang 8 trong sách] here.",
        "Rule [trang 12345678] here.",
    ],
)
def test_malformed_marker_is_removed(raw: str) -> None:
    text, cited = sanitize_citations(raw, VALID)
    assert "[" not in text and "]" not in text
    assert text == "Rule here." and cited == []


def test_an_unclosed_marker_token_is_removed_but_the_sentence_is_kept() -> None:
    text, cited = sanitize_citations("Use am with I [trang 8 because it is the rule.", VALID)
    assert "[trang" not in text and "because it is the rule." in text and cited == []


def test_brackets_that_are_not_citations_are_never_touched() -> None:
    raw = "Examples [1] and [note] and (trang 8) stay."
    assert sanitize_citations(raw, VALID) == (raw, [])


# --- 7. mix of valid and invalid ---------------------------------------------------------


def test_mixed_valid_and_invalid_markers_keep_only_the_valid_ones() -> None:
    text, cited = sanitize_citations(
        "Be [trang 8], possessives [trang 17], objectives [trang 2, 99].", VALID
    )
    assert text == "Be [trang 8], possessives, objectives [trang 2]."
    assert cited == [8, 2]


def test_empty_valid_set_removes_every_marker() -> None:
    text, cited = sanitize_citations("A [trang 8] B [trang 2, 9] C [trang x].", set())
    assert "[" not in text and cited == []


def test_text_without_markers_is_returned_exactly_as_is() -> None:
    raw = "**Bold** line\n  - nested item\n    - deeper  item\n\nLast  line."
    assert sanitize_citations(raw, VALID) == (raw, [])


def test_removal_does_not_leave_dangling_spaces_before_punctuation() -> None:
    assert sanitize_citations("First point [trang 17], second point.", VALID)[0] == "First point, second point."


# --- 6 + 7 through _compose_answer -------------------------------------------------------


def test_fake_citation_with_no_valid_page_demotes_the_slide_part_and_leaves_no_marker() -> None:
    parsed = ChatAnswer(answer="The slides say X [trang 17].", suggested_questions=[])
    text, slide_part = chat_service._compose_answer(parsed, retrieved_pages={4})
    assert slide_part == ""
    assert "[trang" not in text
    assert text.startswith(chat_service.NO_SLIDE_EVIDENCE_TEXT)
    assert f"**{chat_service.SUPPLEMENTARY_LABEL}:**\nThe slides say X." in text


def test_valid_and_invalid_citations_in_one_answer_only_valid_survive() -> None:
    parsed = ChatAnswer(
        answer="Past simple [trang 4] and an invented point [trang 17].",
        supplementary="Extra [trang 4] and [trang abc].",
        suggested_questions=[],
    )
    text, slide_part = chat_service._compose_answer(parsed, retrieved_pages={4})
    assert slide_part == "Past simple [trang 4] and an invented point."
    assert text.count("[trang") == 1 and "[trang 17]" not in text and "[trang abc]" not in text
    cited = {int(m) for m in chat_service.CITATION_PATTERN.findall(slide_part)}
    assert cited == {4}


def test_supplementary_text_never_keeps_any_marker() -> None:
    parsed = ChatAnswer(answer="Ok [trang 4].", supplementary="General [trang 4] [page 9] [trang x]", suggested_questions=[])
    text, _ = chat_service._compose_answer(parsed, retrieved_pages={4, 9})
    tail = text.split(chat_service.SUPPLEMENTARY_LABEL, 1)[1]
    assert "[" not in tail.replace(":**", "")


# --- end to end through send_chat_message ------------------------------------------------


def _user() -> User:
    return User(id=uuid.uuid4(), email="t@x.com", hashed_password="x", full_name="T", role=UserRole.TEACHER)


async def test_send_chat_message_cited_pages_equal_the_markers_left_in_the_text() -> None:
    chunk, page = MagicMock(), MagicMock()
    chunk.id, chunk.chunk_text = uuid.uuid4(), "slide text"
    page.page_number, page.title = 4, "Grammar"
    provider = MagicMock()
    provider.generate_structured = AsyncMock(
        return_value=ChatAnswer(
            answer="Real [trang 4], invented [trang 17], bogus [trang 99], broken [trang abc].",
            suggested_questions=[],
        )
    )
    readiness = MagicMock(status=chat_service.LessonEmbeddingStatus.READY)
    with (
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock(return_value="k")),
        patch("app.services.ai.chat_service.refund_ai_quota", AsyncMock()),
        patch("app.services.ai.chat_service._load_session_messages", AsyncMock(return_value=[])),
        patch("app.services.ai.chat_service.check_lesson_embedding_readiness", AsyncMock(return_value=readiness)),
        patch("app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", AsyncMock(return_value=[(chunk, page, 0.8)])),
    ):
        result = await chat_service.send_chat_message(
            _mock_db(_FakeLesson("L")), user=_user(), lesson_id=uuid.uuid4(), prompt="When do we use am?",
            current_slide_page=None, session_id=None, chat_provider=provider, retrieval_identity=MagicMock(),
        )
    in_text = {int(m) for m in chat_service.CITATION_PATTERN.findall(result.content)}
    assert in_text == {4} == set(result.cited_pages or [])
    assert "[trang 17]" not in result.content and "[trang 99]" not in result.content and "abc" not in result.content


async def test_full_lesson_mode_also_removes_markers_for_pages_without_content() -> None:
    def fake_page(n: int, text: str):
        p = MagicMock()
        p.id, p.page_number, p.title, p.extracted_text = uuid.uuid4(), n, f"S{n}", text
        return p

    pages = [fake_page(1, "intro"), fake_page(2, "grammar"), fake_page(3, "")]  # slide 3 has no text
    provider = MagicMock()
    provider.generate_structured = AsyncMock(
        return_value=ChatAnswer(answer="Intro [trang 1], grammar [trang 2], empty slide [trang 3], fake [trang 18].", suggested_questions=[])
    )
    with (
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock(return_value="k")),
        patch("app.services.ai.chat_service.refund_ai_quota", AsyncMock()),
        patch("app.services.ai.chat_service.get_all_lesson_slide_pages", AsyncMock(return_value=pages)),
    ):
        result = await chat_service.send_chat_message(
            _mock_db(_FakeLesson("L")), user=_user(), lesson_id=uuid.uuid4(), prompt="Tóm tắt toàn bộ bài học",
            current_slide_page=None, session_id=None, chat_provider=provider, mode="full_lesson_summary",
        )
    in_text = {int(m) for m in chat_service.CITATION_PATTERN.findall(result.content)}
    assert in_text == {1, 2} == set(result.cited_pages or [])
    assert "[trang 3]" not in result.content and "[trang 18]" not in result.content
