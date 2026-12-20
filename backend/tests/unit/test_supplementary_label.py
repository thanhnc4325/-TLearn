"""D8: a label the model writes itself ("Kiến thức bổ sung, không có trong slide") must be
removed WITHOUT damaging the text after it, and never when it is not really a label.

Root cause fixed here: the old regex ate every `*`, `_`, `-` and space after the label to
remove the label's closing `**`, so it also ate the OPENING markup of the real content
("**My**" -> "My**", "_my_" -> "my_", "---\\n- item" -> "item"); it left the "." that follows a
plain label; and it stripped the phrase even from an ordinary sentence that merely starts with
it. Tests go through `_compose_answer` and `send_chat_message` (the real supplementary flow),
not only the helper."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.enums import UserRole
from app.models.user import User
from app.services.ai import chat_service
from app.services.ai.chat_service import ChatAnswer, _strip_leading_label
from test_chat_service_gemini_compat import _FakeLesson, _mock_db

L = chat_service.SUPPLEMENTARY_LABEL
BACKEND_LABEL = f"**{L}:**"
NO_SLIDE = chat_service.NO_SLIDE_EVIDENCE_TEXT


def compose(supplementary: str | None = None, answer: str = "", pages: set[int] | None = None) -> str:
    parsed = ChatAnswer(answer=answer, supplementary=supplementary, suggested_questions=[])
    return chat_service._compose_answer(parsed, retrieved_pages=pages if pages is not None else {4})[0]


def supplementary_part(text: str) -> str:
    """What the user reads under the backend's own label."""
    assert text.count(L) >= 1
    return text.split(f"{BACKEND_LABEL}\n", 1)[1]


# --- A–E: the cases from the bug report ---------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # A. Markdown bold after the label
        (f"{L}. **My** là tính từ sở hữu.", "**My** là tính từ sở hữu."),
        # B. Markdown italic
        (f"{L}. *My* is a possessive adjective.", "*My* is a possessive adjective."),
        # C. no Markdown
        (f"{L}. My là tính từ sở hữu.", "My là tính từ sở hữu."),
        # D. blank lines between label and content
        (f"{L}.\n\n**My** là tính từ sở hữu.", "**My** là tính từ sở hữu."),
        # E. label without punctuation
        (f"{L} **My** là tính từ sở hữu.", "**My** là tính từ sở hữu."),
    ],
)
def test_reported_cases_keep_the_markdown_and_leave_no_stray_punctuation(raw: str, expected: str) -> None:
    assert _strip_leading_label(raw) == expected
    # through the real flow: exactly one label (the backend's), content intact
    final = compose(supplementary=raw)
    assert final.count(L) == 1
    assert final == f"{NO_SLIDE}\n\n{BACKEND_LABEL}\n{expected}"


# --- more shapes of the label itself ---------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (f"**{L}:** **My** là ...", "**My** là ..."),  # bold label, colon inside
        (f"**{L}**: **My** là ...", "**My** là ..."),  # bold label, colon outside
        (f"**{L}.** *My* is ...", "*My* is ..."),
        (f"**{L}** **My** là ...", "**My** là ..."),
        (f"__{L}__: _my_ là ...", "_my_ là ..."),
        (f"*{L}*: `my` là ...", "`my` là ..."),
        (f"_{L}_ [Oxford](https://example.com) says ...", "[Oxford](https://example.com) says ..."),
        (f"## {L}\n\n**My** là ...", "**My** là ..."),  # heading form
        (f"{L}: **My** là ...", "**My** là ..."),
        (f"{L} - **My** là ...", "**My** là ..."),
        (f"{L} –\n**My** là ...", "**My** là ..."),
        (f"   \n\n{L}.   \n\n   **My** là ...", "**My** là ..."),  # whitespace and blank lines around it
        (f"KIẾN THỨC BỔ SUNG, KHÔNG CÓ TRONG SLIDE: **My** là ...", "**My** là ..."),  # any case
    ],
)
def test_label_in_its_common_forms_is_removed_and_only_the_label(raw: str, expected: str) -> None:
    assert _strip_leading_label(raw) == expected


def test_markdown_structure_after_the_label_is_untouched() -> None:
    # list, horizontal rule, numbered list, code span, blockquote: all begin with characters the
    # old regex swallowed
    assert _strip_leading_label(f"{L}.\n- **Tên**: My name is ...\n- **Tuổi**: I am ...") == (
        "- **Tên**: My name is ...\n- **Tuổi**: I am ..."
    )
    assert _strip_leading_label(f"{L}\n---\n- mục một") == "---\n- mục một"
    assert _strip_leading_label(f"{L}:\n1. một\n2. hai") == "1. một\n2. hai"
    assert _strip_leading_label(f"{L}.\n> trích dẫn") == "> trích dẫn"
    assert _strip_leading_label(f"{L}: `I am` là ...") == "`I am` là ..."
    body = "**My** là tính từ sở hữu.\n\nParagraph two.\n\n- a\n- b"
    assert _strip_leading_label(f"{L}.\n\n{body}") == body  # paragraph spacing inside the body kept


def test_a_label_the_model_repeats_is_removed_each_time_but_only_the_labels() -> None:
    assert _strip_leading_label(f"**{L}:**\n{L}. **My** là ...") == "**My** là ..."
    assert _strip_leading_label(f"{L}: {L}: **My** là ...") == "**My** là ..."


def test_text_that_merely_contains_the_phrase_is_never_trimmed() -> None:
    # G. an ordinary sentence that starts with the words, or only mentions them
    sentence = f"{L} này gồm hai ý chính."
    assert _strip_leading_label(sentence) == sentence
    comma = f"{L}, nghĩa là ngoài bài học, gồm hai ý."
    assert _strip_leading_label(comma) == comma
    mid = f"Lưu ý: {L} nên được kiểm tra thêm."
    assert _strip_leading_label(mid) == mid
    quoted = f'Mô hình thường viết "{L}" ở đầu câu trả lời.'
    assert _strip_leading_label(quoted) == quoted
    longer = f"{L}ing is not a label"
    assert _strip_leading_label(longer) == longer


def test_an_unclosed_wrapper_is_not_guessed_at() -> None:
    unclosed = f"**{L} My là tính từ."
    assert _strip_leading_label(unclosed) == unclosed  # not sure what ** wraps: leave it


def test_text_without_a_label_is_returned_exactly() -> None:
    raw = "**My** là tính từ sở hữu.\n\n  - indented item\n---\n_x_"
    assert _strip_leading_label(raw) == raw
    assert _strip_leading_label("") == ""


# --- the real flow --------------------------------------------------------------------------


def test_f_backend_label_appears_exactly_once_and_is_not_removed() -> None:
    clean = compose(supplementary="**My** là tính từ sở hữu.")
    assert clean.count(L) == 1 and BACKEND_LABEL in clean
    assert clean == f"{NO_SLIDE}\n\n{BACKEND_LABEL}\n**My** là tính từ sở hữu."
    # and when the model also wrote it
    dup = compose(supplementary=f"{BACKEND_LABEL} **My** là tính từ sở hữu.")
    assert dup == clean


def test_g_a_sentence_in_the_supplementary_text_keeps_its_words() -> None:
    final = compose(supplementary=f"{L} này gồm hai ý chính.")
    assert supplementary_part(final) == f"{L} này gồm hai ý chính."
    # the backend still adds its own label above it: two occurrences, one real label + one sentence
    assert final.startswith(NO_SLIDE)


def test_a_supplementary_that_is_only_a_label_adds_no_empty_section() -> None:
    for raw in (f"{L}.", f"**{L}:**", f"## {L}\n\n", f"{L}:   \n"):
        final = compose(supplementary=raw)
        assert BACKEND_LABEL not in final and final == NO_SLIDE


def test_label_in_the_slide_part_that_gets_demoted_is_not_repeated() -> None:
    # no [trang N] -> the answer is demoted under the backend label; the model's own label goes
    final = compose(answer=f"{L}. **My** là tính từ sở hữu.", supplementary=None)
    assert final == f"{NO_SLIDE}\n\n{BACKEND_LABEL}\n**My** là tính từ sở hữu."


def test_a_valid_slide_answer_is_not_touched_by_label_handling() -> None:
    final = compose(
        answer="Be dùng với I [trang 4].", supplementary=f"{L}. **My** là tính từ sở hữu.", pages={4}
    )
    assert final == f"Be dùng với I [trang 4].\n\n{BACKEND_LABEL}\n**My** là tính từ sở hữu."


def test_citation_markers_and_label_handling_work_together() -> None:
    # marker first, then the label: both removed, content intact
    final = compose(supplementary=f"[trang 4] {L}. **My** là [trang 9] tính từ sở hữu.")
    assert "[trang" not in final
    assert supplementary_part(final) == "**My** là tính từ sở hữu."


def test_fenced_code_and_links_after_the_label_survive() -> None:
    body = "```\nI am\n```\n\nSee [Oxford](https://example.com/a_b*c)."
    assert supplementary_part(compose(supplementary=f"{L}.\n\n{body}")) == body


# --- end to end through send_chat_message -----------------------------------------------------


async def test_send_chat_message_shows_one_label_and_intact_markdown() -> None:
    chunk, page = MagicMock(), MagicMock()
    chunk.id, chunk.chunk_text = uuid.uuid4(), "slide text"
    page.page_number, page.title = 9, "Possessives"
    provider = MagicMock()
    provider.generate_structured = AsyncMock(
        return_value=ChatAnswer(
            answer="Possessive adjectives come before a noun [trang 9].",
            supplementary=f"{L}. **My** là tính từ sở hữu, còn *mine* là đại từ.\n- _my_ book",
            suggested_questions=[],
        )
    )
    user = User(id=uuid.uuid4(), email="t@x.com", hashed_password="x", full_name="T", role=UserRole.TEACHER)
    readiness = MagicMock(status=chat_service.LessonEmbeddingStatus.READY)
    with (
        patch("app.services.ai.chat_service.check_and_increment_ai_quota", AsyncMock(return_value="k")),
        patch("app.services.ai.chat_service.refund_ai_quota", AsyncMock()),
        patch("app.services.ai.chat_service._load_session_messages", AsyncMock(return_value=[])),
        patch("app.services.ai.chat_service.check_lesson_embedding_readiness", AsyncMock(return_value=readiness)),
        patch("app.services.ai.chat_service.retrieve_relevant_chunks_by_identity", AsyncMock(return_value=[(chunk, page, 0.8)])),
    ):
        result = await chat_service.send_chat_message(
            _mock_db(_FakeLesson("L")), user=user, lesson_id=uuid.uuid4(), prompt="Phân biệt my và mine",
            current_slide_page=None, session_id=None, chat_provider=provider, retrieval_identity=MagicMock(),
        )
    assert result.content.count(L) == 1
    assert result.cited_pages == [9]  # slide part and citation unaffected
    # exactly what the frontend splits on: backend label, then the model's text unharmed
    slide, supp = result.content.split(BACKEND_LABEL, 1)
    assert slide.strip() == "Possessive adjectives come before a noun [trang 9]."
    assert supp.strip() == "**My** là tính từ sở hữu, còn *mine* là đại từ.\n- _my_ book"
