"""Vietnamese / English token classification for the AI Tutor's query rewrite.

Two questions are answered here, both without any external model or dictionary:

  1. Is this ASCII word possibly a Vietnamese syllable (written without tone marks)?
     Vietnamese syllables follow a strict phonotactic shape (optional initial consonant +
     vowel nucleus + optional final consonant, with spelling rules). Most English words
     break it (`present`, `perfect`, `countable`, `mine`, `some`, `any`, `how`, `much`,
     `is`, `are`, `Lucas` ...), while Vietnamese words typed without accents keep it
     (`danh`, `mua`, `sinh`, `thu`, `vien`, `sach`). A word that CANNOT be a Vietnamese
     syllable is certainly not Vietnamese, so it is an English term worth protecting.
  2. Is this whole question Vietnamese typed WITHOUT tone marks? Judged by distinct hits
     against a curated list of high-frequency Vietnamese words that are not English words.

The shape check is deliberately one-sided: a few short English words are also valid
Vietnamese shapes (`my`, `to`, `be`, `am`, `he`, `it`); those are handled by an explicit
allow-list instead of guessing.
"""

import re

# ---- 1. phonotactic shape --------------------------------------------------------------
# Tone marks and vowel diacritics are projected away (a/ă/â -> a, e/ê -> e, o/ô/ơ -> o,
# u/ư -> u, d/đ -> d), so this describes the ASCII spelling of Vietnamese.
_INITIAL = r"ngh|ng|nh|ph|th|tr|ch|kh|gh|gi|qu|[bcdghklmnrstvx]|"
_NUCLEUS = (
    r"ieu|yeu|oai|oay|oeo|uai|uay|uoi|uou|uya|uye|uyu|"
    r"ai|ao|au|ay|eo|eu|ia|ie|iu|oa|oe|oi|ua|ue|ui|uo|uy|ya|ye|a|e|i|o|u|y"
)
_FINAL = r"ch|ng|nh|c|m|n|p|t|"
_SYLLABLE = re.compile(rf"^({_INITIAL})({_NUCLEUS})({_FINAL})$")
_GI_ONLY = re.compile(r"^gi(?:ch|ng|nh|c|m|n|p|t)?$")  # "gi", "gin": the i is the vowel


def is_vietnamese_shaped(word: str) -> bool:
    """True if `word` (lowercase ASCII letters) could be one Vietnamese syllable without
    tone marks. False means it certainly is not Vietnamese."""
    w = word.lower()
    if _GI_ONLY.match(w):
        return True
    m = _SYLLABLE.match(w)
    if not m:
        return False
    initial, nucleus, final = m.groups()
    first = nucleus[0]
    # Spelling rules (c/k, g/gh, ng/ngh) and which finals may follow which vowels.
    if initial == "c" and first in "eiy":
        return False
    if initial == "k" and first not in "eiy":
        return False
    if initial == "g" and first in "ei":
        return False
    if initial == "gh" and first not in "ei":
        return False
    if initial == "ng" and first in "ei":
        return False
    if initial == "ngh" and first not in "ei":
        return False
    if final in ("ch", "nh") and nucleus[-1] not in "aeiy":
        return False
    return True


# ---- 2. high-frequency Vietnamese words typed without tone marks ----------------------------
# Only words that are NOT also common English words (no "the", "to", "do", "man", "can",
# "ten", "tap", "hang", "com", "van", "bat", "rat", "bay", "chin", "doc", "day", "ban"...).
VIETNAMESE_LEXICON = frozenset(
    """
    khi nao dung nhu gi la va cua cho voi trong ngoai nhung cac mot nay kia duoc khong thi se
    da dang roi vua moi cung chua hay hoac neu nen phai qua lam xem biet hieu thay noi viet
    nghe hoc bai cau tu chu nghia giai thich phan khac giong su cach sao tai hien gioi thieu
    tuoi mua sach vien thu cuon tieng anh danh dem nhieu nhat hon het ngay gio phut giay bao
    tren duoi giua truoc sau ben canh ra vao xuong chi ong toi minh chung nguoi viec nha
    truong lop sinh gia dinh uong mon nuoc pho banh ngon cay ngot vung dich du mau hoi tra
    loi dap dau ket thuc khoa ngu phap lai nua luon thuong vay nhe nhau theo em ba hai nam
    cai de di ve
    """.split()
)

# Extra Vietnamese words that may be spelled without tone marks; they are exempt from
# "protect this English term" even when too ambiguous to count as evidence of Vietnamese.
VIETNAMESE_ASCII_WORDS = VIETNAMESE_LEXICON | frozenset(
    """ten tap can ma me o doan bo vai den hang ban son tan """.split()
)

# Short words that fit the Vietnamese shape but are English grammar terms a rewrite must
# keep ("am, is, are", "my / mine", "verb to be", "he / it"). Everything else that is
# shape-ambiguous (the, in, on, do, can ...) is intentionally NOT protected.
AMBIGUOUS_ENGLISH_TERMS = frozenset({"am", "my", "he", "it", "to", "be"})

_WORD = re.compile(r"(?<![^\W\d_])[A-Za-z][A-Za-z'’\-]*(?![^\W\d_])")


def ascii_words(text: str) -> list[str]:
    """Whole ASCII words, not glued to other letters (so the ASCII fragments of accented
    Vietnamese words -- "nào" -> "n", "mình" -> "m", "nh" -- are never returned)."""
    return _WORD.findall(text)


def normalize_word(word: str) -> str:
    return word.lower().strip("'’-")


def vietnamese_hits(text: str) -> int:
    """Distinct high-frequency Vietnamese words (no tone marks) in `text`."""
    return len({normalize_word(w) for w in ascii_words(text)} & VIETNAMESE_LEXICON)


# Grammatical words (question words, particles, prepositions, linkers). A question is only
# called Vietnamese when it contains at least one of these: two content words alone
# ("banh cuon", "gioi thieu") can sit inside an English sentence ("Explain banh cuon").
VIETNAMESE_FUNCTION_WORDS = frozenset(
    """
    khi nao dung nhu gi la va cua cho voi trong ngoai nhung cac mot nay kia duoc khong thi se
    da dang roi vua moi cung chua hay hoac neu nen phai qua lam vay nhe nhau theo ve de di
    cach sao tai tren duoi giua truoc sau ben canh ra vao xuong hon nhat nhieu het lai nua luon
    thuong
    """.split()
)


def looks_like_unaccented_vietnamese(text: str) -> bool:
    """Vietnamese typed without tone marks: at least two distinct lexicon words, one of
    them a grammatical word. One stray word, only content words, or only English words is
    not enough signal (-> no rewrite rather than a guessed translation)."""
    words = {normalize_word(w) for w in ascii_words(text)}
    return len(words & VIETNAMESE_LEXICON) >= 2 and bool(words & VIETNAMESE_FUNCTION_WORDS)


def protected_english_terms(question: str) -> set[str]:
    """English terms of the question that a rewrite must keep:
      * whole ASCII words that cannot be a Vietnamese syllable (present, perfect,
        countable, uncountable, nouns, mine, Lucas, ...);
      * a small allow-list of shape-ambiguous grammar words (am, my, he, it, to, be);
      * acronyms (all capitals, 2+ letters) unless the whole question is capitalised.
    Vietnamese words typed without tone marks (danh, mua, sinh, thu, vien ...) are never
    protected, and neither are shape-ambiguous words outside the allow-list."""
    letters = [c for c in question if c.isalpha()]
    all_caps = bool(letters) and all(c.isupper() for c in letters)
    terms: set[str] = set()
    for raw in ascii_words(question):
        word = normalize_word(raw)
        if len(word) < 2 or word in VIETNAMESE_ASCII_WORDS:
            continue
        if raw.isupper() and len(raw) >= 2 and not all_caps:
            terms.add(word)  # acronym / abbreviation
        elif not is_vietnamese_shaped(word):
            terms.add(word)  # cannot be Vietnamese -> an English term
        elif word in AMBIGUOUS_ENGLISH_TERMS:
            terms.add(word)
    return terms
