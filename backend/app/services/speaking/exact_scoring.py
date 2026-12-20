"""Exact Word Matching + AI-rubric aggregation for Speaking Practice (scoring version `exact_match_v2`).

Two independent parts, both computed here by the BACKEND (the single authority; no client or model ever supplies a total):

  1. Exact Word Matching, 50 points:  word_match_score = matched_words / reference_word_count * 50
       * `matched_words` is the length of the Longest Common Subsequence (LCS) of the two token sequences, so every reference token and every transcript token is used at most once
         (a repeated word is never counted twice, an inserted word never counts, an out-of-order word counts only if it fits a common subsequence);
       * tokens are compared EXACTLY after one consistent normalisation (Unicode NFC, typographic apostrophes -> ', lower-case, punctuation and whitespace removed). There is NO spelling
         correction, no synonym handling, no phonetic/"near" match and no semantic similarity: `make` is not `may`, `foot` is not `first`, `lame` is not `name`, `do not` is not `don't`;
       * the AI never edits the transcript and takes no part in this number.
  2. AI rubric, 50 points: the model still returns the ORIGINAL scores (content 40, grammar 25, vocabulary 20, fluency 15 - the contract is unchanged); only when the totals are
     built does each criterion contribute `score / criterion_max * 12.5` (4 x 12.5 = 50).

  final_score = word_match_score + rubric_score, clamped to [0, 100]. Components are never rounded before they are added; the stored values are cleaned of floating-point noise
  only (6 decimals), the UI shows at most 2.

Safe by construction: an empty reference, an empty transcript or a transcript made of punctuation never divides by zero (no reference = the word-match part is NOT APPLICABLE, which the caller treats as
"keep the previous scoring", it is not a score of 0); non-finite, boolean, out-of-range or missing rubric values are rejected before any total exists.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

SCORING_VERSION = "exact_match_v2"       # Exact Word Matching 50 + AI rubric 50 (reference sentence present)
LEGACY_VERSION = "legacy"                # the 100-point AI rubric only: free topics / questions (no reference sentence) and every result stored before exact_match_v2
BASIS = "recognised_text"          # the evaluation is based on recognised TEXT (Vosk + Qwen3); there is no acoustic pronunciation assessment
WORD_MATCH_MAX = 50.0
RUBRIC_TOTAL_MAX = 50.0
RUBRIC_VERSION = "speaking-rubric-40-25-20-15-v1"   # identifies the criteria/weights (Content 40, Grammar 25, Vocabulary 20, Fluency 15) stored with every training sample; a change needs a new value and a report
FINAL_MAX = 100.0
CONTRIBUTION_MAX = 12.5            # each of the four criteria contributes at most this much to the final score
RUBRIC_RAW_MAX: dict[str, float] = {"content": 40.0, "grammar": 25.0, "vocabulary": 20.0, "fluency": 15.0}   # the original contract, unchanged
MAX_REFERENCE_TOKENS = 500         # a reference SENTENCE is short; the caps keep the O(n*m) alignment bounded
MAX_TRANSCRIPT_TOKENS = 3000

WORD_MATCH_NOTE = ("Đây là so khớp văn bản giữa bản nhận dạng giọng nói và câu tham chiếu (từng từ phải trùng chính xác). "
                   "Đây không phải điểm phát âm: hệ thống chưa đánh giá âm thanh.")

_APOSTROPHES = {"’": "'", "‘": "'", "ʼ": "'", "′": "'", "`": "'", "´": "'"}
_TOKEN = re.compile(r"[^\W_]+(?:'[^\W_]+)*", re.UNICODE)


def scoring_version_of(evaluation: Mapping[str, Any] | None) -> str:
    """The scoring version an evaluation was produced with: `exact_match_v2` when it carries the v2 breakdown, `legacy` otherwise (also for every result stored before v2 existed).
    Derived from the stored JSON, never recomputed: an old result is never re-scored."""
    sc = (evaluation or {}).get("scoring")
    if isinstance(sc, Mapping) and sc.get("version"):
        return str(sc["version"])
    return LEGACY_VERSION


def camelize(value: Any) -> Any:
    """snake_case keys -> camelCase, recursively (for raw persisted JSON handed to the API as-is)."""
    if isinstance(value, Mapping):
        out = {}
        for k, v in value.items():
            head, *rest = str(k).split("_")
            out[head + "".join(p.title() for p in rest)] = camelize(v)
        return out
    if isinstance(value, list):
        return [camelize(v) for v in value]
    return value


class ScoringInputError(ValueError):
    """Raised for rubric/word-match inputs that must never reach a total (wrong type, non-finite, out of range, missing or extra category)."""


# ------------------------------------------------------------------------------------------- tokenisation
def normalize_text(text: str | None) -> str:
    """Unicode NFC, typographic apostrophes -> ', lower-case. Nothing is corrected, translated or removed here."""
    s = unicodedata.normalize("NFC", text or "")
    for src, dst in _APOSTROPHES.items():
        s = s.replace(src, dst)
    return s.lower()


def tokenize(text: str | None) -> list[str]:
    """Words (letters/digits of any script) with internal apostrophes kept (`don't`); punctuation, symbols, emoji and whitespace never form tokens."""
    return _TOKEN.findall(normalize_text(text))


# ------------------------------------------------------------------------------------------- exact word matching
class TokenMark(BaseModel):
    text: str
    matched: bool


class WordMatch(BaseModel):
    applicable: bool
    reason: str | None = None          # why it is not applicable (no_reference / too_long)
    reference_text: str
    reference_word_count: int
    transcript_word_count: int
    matched_words: int
    score: float
    max_score: float = WORD_MATCH_MAX
    reference_tokens: list[TokenMark]
    transcript_tokens: list[TokenMark]
    note: str = WORD_MATCH_NOTE


def _lcs_marks(ref: list[str], hyp: list[str]) -> tuple[list[bool], list[bool]]:
    """LCS alignment. Returns, per reference token and per transcript token, whether it is part of the (one) chosen common subsequence."""
    n, m = len(ref), len(hyp)
    # dp[i][j] = LCS length of ref[i:] and hyp[j:]
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        row, nxt, r = dp[i], dp[i + 1], ref[i]
        for j in range(m - 1, -1, -1):
            row[j] = nxt[j + 1] + 1 if r == hyp[j] else (nxt[j] if nxt[j] >= row[j + 1] else row[j + 1])
    ref_hit, hyp_hit = [False] * n, [False] * m
    i = j = 0
    while i < n and j < m:
        if ref[i] == hyp[j]:
            ref_hit[i] = hyp_hit[j] = True
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return ref_hit, hyp_hit


def exact_word_match(reference_text: str | None, transcript_text: str | None) -> WordMatch:
    ref, hyp = tokenize(reference_text), tokenize(transcript_text)
    base = {"reference_text": reference_text or "", "reference_word_count": len(ref), "transcript_word_count": len(hyp)}
    if not ref:
        return WordMatch(applicable=False, reason="no_reference", matched_words=0, score=0.0, reference_tokens=[], transcript_tokens=[TokenMark(text=t, matched=False) for t in hyp[:MAX_TRANSCRIPT_TOKENS]], **base)
    if len(ref) > MAX_REFERENCE_TOKENS or len(hyp) > MAX_TRANSCRIPT_TOKENS:
        return WordMatch(applicable=False, reason="too_long", matched_words=0, score=0.0, reference_tokens=[], transcript_tokens=[], **base)
    ref_hit, hyp_hit = _lcs_marks(ref, hyp) if hyp else ([False] * len(ref), [])
    matched = sum(ref_hit)
    score = min(WORD_MATCH_MAX, max(0.0, matched / len(ref) * WORD_MATCH_MAX))
    return WordMatch(applicable=True, matched_words=matched, score=_clean(score), reference_tokens=[TokenMark(text=t, matched=h) for t, h in zip(ref, ref_hit, strict=True)],
                     transcript_tokens=[TokenMark(text=t, matched=h) for t, h in zip(hyp, hyp_hit, strict=True)], **base)


# ------------------------------------------------------------------------------------------- rubric conversion
class RubricContribution(BaseModel):
    category: str
    raw_score: float
    raw_max: float
    contribution: float
    contribution_max: float = CONTRIBUTION_MAX


class RubricPart(BaseModel):
    score: float
    max_score: float = RUBRIC_TOTAL_MAX
    items: list[RubricContribution]


class ScoringBreakdown(BaseModel):
    version: str = SCORING_VERSION
    basis: str = BASIS
    final_score: float
    max_score: float = FINAL_MAX
    word_match: WordMatch
    rubric: RubricPart


def _clean(x: float) -> float:
    """Removes binary floating-point noise only (6 decimals); never a presentation rounding."""
    return round(float(x), 6)


def _number(name: str, value: Any, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ScoringInputError(f"{name} must be a number, got {type(value).__name__}")
    v = float(value)
    if not math.isfinite(v):
        raise ScoringInputError(f"{name} must be finite")
    if v < low or v > high:
        raise ScoringInputError(f"{name}={v} is outside [{low}, {high}]")
    return v


def rubric_contributions(raw_scores: Mapping[str, Any]) -> RubricPart:
    """`raw_scores` = the model's ORIGINAL per-criterion scores (content/40, grammar/25, vocabulary/20, fluency/15). Rejects anything that is not exactly those four valid numbers."""
    if set(raw_scores) != set(RUBRIC_RAW_MAX):
        raise ScoringInputError(f"rubric needs exactly {sorted(RUBRIC_RAW_MAX)}, got {sorted(raw_scores)}")
    items = []
    for category, raw_max in RUBRIC_RAW_MAX.items():
        raw = _number(category, raw_scores[category], 0.0, raw_max)
        items.append(RubricContribution(category=category, raw_score=raw, raw_max=raw_max, contribution=_clean(raw / raw_max * CONTRIBUTION_MAX)))
    total = sum(raw / m * CONTRIBUTION_MAX for raw, m in ((i.raw_score, i.raw_max) for i in items))   # summed from the unrounded values
    return RubricPart(score=_clean(min(RUBRIC_TOTAL_MAX, max(0.0, total))), items=items)


def aggregate_final_score(word_match_score: float, rubric_score: float) -> float:
    """final = word_match + rubric, each validated first, result clamped to [0, 100]."""
    w = _number("word_match_score", word_match_score, 0.0, WORD_MATCH_MAX)
    r = _number("rubric_score", rubric_score, 0.0, RUBRIC_TOTAL_MAX)
    return _clean(min(FINAL_MAX, max(0.0, w + r)))


def build_breakdown(*, reference_text: str | None, transcript_text: str | None, raw_rubric_scores: Mapping[str, Any]) -> ScoringBreakdown:
    """The whole authoritative computation. Raises ScoringInputError when the word match is not applicable (no reference): the caller keeps the previous scoring in that case."""
    wm = exact_word_match(reference_text, transcript_text)
    if not wm.applicable:
        raise ScoringInputError(f"exact word matching is not applicable: {wm.reason}")
    rubric = rubric_contributions(raw_rubric_scores)
    return ScoringBreakdown(final_score=aggregate_final_score(wm.score, rubric.score), word_match=wm, rubric=rubric)
