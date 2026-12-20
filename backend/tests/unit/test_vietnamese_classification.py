"""D1 + D2: telling Vietnamese typed without tone marks from English, protecting only the
English terms a rewrite must keep, and detecting unaccented Vietnamese questions."""

import pytest

from app.services.ai import query_rewrite
from app.services.ai.query_rewrite import (
    needs_rewrite,
    preserves_english_terms,
    protected_terms,
    rewrite_to_english,
)
from app.services.ai.vietnamese import (
    is_vietnamese_shaped,
    looks_like_unaccented_vietnamese,
    vietnamese_hits,
)
from unittest.mock import AsyncMock, MagicMock
from app.services.ai.query_rewrite import QueryRewrite


# --- phonotactic shape --------------------------------------------------------------------


@pytest.mark.parametrize(
    "word", ["danh", "mua", "sinh", "thu", "vien", "sach", "cuon", "mot", "trong", "bai", "khi", "gi", "gioi", "thieu", "tuoi"]
)
def test_vietnamese_words_without_tone_marks_have_a_vietnamese_shape(word: str) -> None:
    assert is_vietnamese_shaped(word)


@pytest.mark.parametrize(
    "word",
    ["present", "perfect", "countable", "uncountable", "nouns", "mine", "some", "any", "how", "much", "is", "are",
     "what", "would", "like", "want", "verb", "adjective", "possessive", "lucas", "ielts", "homework", "dialogue",
     "she", "we", "you", "your", "his", "her", "this", "with", "and", "since", "for"],
)
def test_english_words_cannot_be_vietnamese_syllables(word: str) -> None:
    assert not is_vietnamese_shaped(word)


# --- D1: what a rewrite must keep ---------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        # Vietnamese words with no tone mark are NOT English terms (the D1 bug)
        ("Danh từ đếm được và không đếm được là gì?", set()),
        ("Học sinh Việt Nam mua gì trên mạng?", set()),
        ("Mua mot cuon sach trong thu vien", set()),
        ("Khi nao dung am is are?", {"am", "is", "are"}),
        # English terms inside Vietnamese
        ("Giải thích present perfect.", {"present", "perfect"}),
        ("Phân biệt my và mine.", {"my", "mine"}),
        ("Giải thích countable và uncountable nouns", {"countable", "uncountable", "nouns"}),
        ("Dùng since hay for?", {"since", "for"}),
        ("Cấu trúc câu phủ định với to be", {"to", "be"}),
        # proper names and abbreviations
        ("Bài đọc về Lucas nói gì?", {"lucas"}),
        ("Lucas và IELTS khác nhau thế nào?", {"lucas", "ielts"}),
        ("Hoạt động nói với AI về món ăn", {"ai"}),
        ("Ai là người trả lời?", set()),  # lowercase-i "Ai" is the Vietnamese word, not the acronym
    ],
)
def test_protected_terms(question: str, expected: set[str]) -> None:
    assert protected_terms(question) == expected


def test_protected_terms_of_pure_english() -> None:
    got = protected_terms("When do we use am, is, are?")
    assert {"am", "is", "are", "when", "use", "we"} <= got
    assert "do" not in got  # shape-ambiguous and not on the allow-list


def test_all_caps_question_does_not_turn_every_word_into_an_acronym() -> None:
    got = protected_terms("KHI NAO DUNG AM IS ARE")
    assert got == {"am", "is", "are"}


@pytest.mark.parametrize(
    ("original", "rewrite"),
    [
        ("Danh từ đếm được và không đếm được là gì?", "What are countable and uncountable nouns?"),
        ("Học sinh Việt Nam mua gì trên mạng?", "What do Vietnamese students buy online?"),
        ("Mua mot cuon sach trong thu vien", "Buy a book in the library"),
        ("Khi nao dung am is are?", "When do I use am, is, are?"),
        ("Giải thích present perfect.", "Explain the Present Perfect."),
        ("Phân biệt my và mine.", "What is the difference between my and mine?"),
        ("Giải thích countable và uncountable nouns", "Explain countable and uncountable noun"),  # plural/singular
        ("Bài đọc về Lucas nói gì?", "What is the reading about Lucas?"),
        ("Lucas và IELTS khác nhau thế nào?", "How are Lucas and IELTS different?"),
    ],
)
def test_a_valid_rewrite_is_never_rejected_only_because_of_unaccented_vietnamese_words(original: str, rewrite: str) -> None:
    assert preserves_english_terms(original, rewrite) is True


@pytest.mark.parametrize(
    ("original", "rewrite"),
    [
        ("Phân biệt my và mine.", "What is the difference between possessives?"),
        ("Khi nao dung am is are?", "When do I use the verb to be?"),
        ("Giải thích present perfect.", "Explain the past tense."),
        ("Lucas và IELTS khác nhau thế nào?", "How are the two exams different?"),
        ("Giải thích countable và uncountable nouns", "Explain nouns."),
    ],
)
def test_a_rewrite_that_drops_a_real_english_term_is_still_rejected(original: str, rewrite: str) -> None:
    assert preserves_english_terms(original, rewrite) is False


# --- D2: detecting Vietnamese typed without tone marks --------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "Khi nao dung am is are?",
        "Danh tu dem duoc va khong dem duoc la gi?",
        "Su dung thi hien tai don nhu the nao?",
        "Phan biet my va mine.",
        "Gioi thieu ten va tuoi trong tieng Anh.",
        "Mua mot cuon sach trong thu vien",
        "cach goi mon lich su trong nha hang",
        "bai doc ve Lucas",
        "chi xem thoi khong mua",
    ],
)
def test_unaccented_vietnamese_questions_are_recognised_and_rewritten(question: str) -> None:
    assert looks_like_unaccented_vietnamese(question)
    assert needs_rewrite(question)


@pytest.mark.parametrize(
    "question",
    [
        "When do we use am, is, are?",
        "What is the difference between my and mine?",
        "How many students are in the class?",
        "Do you have any questions?",
        "I ran ten miles last week",  # ran / ten fit the Vietnamese shape but are English
        "What is the capital of Japan?",
        "my, your",
        "verb to be",
        "present perfect",
        "menu",
        "possessive adjective",
        "Who is Ha in the reading text?",
    ],
)
def test_clear_english_is_not_mistaken_for_unaccented_vietnamese(question: str) -> None:
    assert not looks_like_unaccented_vietnamese(question)
    assert not needs_rewrite(question)


@pytest.mark.parametrize("question", ["Tuoi", "ten", "khi", "Lucas", "banh cuon", "gioi thieu", "Explain banh cuon"])
def test_too_little_signal_means_no_rewrite_rather_than_a_guess(question: str) -> None:
    # one stray word, or only content words (no grammatical word), is not enough to call
    # a question Vietnamese; an English sentence containing Vietnamese food names stays English
    assert not looks_like_unaccented_vietnamese(question)
    assert not needs_rewrite(question)


def test_vietnamese_hits_counts_distinct_lexicon_words() -> None:
    assert vietnamese_hits("khi nao khi nao dung") == 3
    assert vietnamese_hits("What is the capital of Japan?") == 0


def test_accented_vietnamese_still_triggers_a_rewrite() -> None:
    assert needs_rewrite("Khi nào mình dùng am, is, are?")
    assert needs_rewrite("Cho ví dụ về possessive adjectives")  # mixed


# --- rewriting an unaccented question end to end (fake provider) -----------------------------


def _provider(result):
    p = MagicMock()
    p.generate_structured = AsyncMock(return_value=result)
    return p


async def test_unaccented_question_gets_a_validated_rewrite() -> None:
    p = _provider(QueryRewrite(english_query="When do I use am, is, are?"))
    assert await rewrite_to_english("Khi nao dung am is are?", chat_provider=p) == "When do I use am, is, are?"
    prompt = p.generate_structured.await_args.kwargs["system_prompt"]
    assert "WITHOUT tone marks" in prompt  # the model is told the text may lack tone marks


async def test_unaccented_rewrite_that_loses_the_english_terms_falls_back() -> None:
    p = _provider(QueryRewrite(english_query="When do I use the verb to be?"))
    assert await rewrite_to_english("Khi nao dung am is are?", chat_provider=p) is None


async def test_unaccented_question_with_only_vietnamese_words_accepts_a_faithful_translation() -> None:
    p = _provider(QueryRewrite(english_query="Buy a book in the library"))
    assert await rewrite_to_english("Mua mot cuon sach trong thu vien", chat_provider=p) == "Buy a book in the library"


async def test_a_rewrite_failure_is_not_an_error_for_the_caller() -> None:
    p = MagicMock()
    p.generate_structured = AsyncMock(side_effect=RuntimeError("ollama down"))
    assert await rewrite_to_english("Khi nao dung am is are?", chat_provider=p) is None
    assert query_rewrite.REWRITE_TIMEOUT_SECONDS > 0
