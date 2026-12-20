"""ASR evaluation metrics (task-specific library: WER / CER). Pure Python, no I/O, no thresholds.

Definitions (standard):
  WER = (S + D + I) / N_ref_words        CER = (S + D + I) / N_ref_chars
computed from a minimum-edit-distance alignment of hypothesis against reference. Corpus-level
numbers are MICRO-averaged (sum of errors / sum of reference lengths) -- averaging per-utterance
rates would let short utterances dominate.

Limits worth knowing: WER can exceed 100% (many insertions); an empty reference makes the rate
undefined (returned as None, never 0); results depend on the normalisation, so the normalisation
used is returned with every result and must be identical across compared models. Not a measure of
pronunciation quality.
"""

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass

_PUNCT = re.compile(r"[^\w\s']", re.UNICODE)  # keep letters, digits, underscore, whitespace, apostrophe
_SPACES = re.compile(r"\s+")


class AsrMetricError(ValueError):
    pass


@dataclass(frozen=True)
class Normalization:
    lowercase: bool = True
    strip_punctuation: bool = True
    unicode_form: str = "NFC"

    def describe(self) -> dict:
        return {"lowercase": self.lowercase, "strip_punctuation": self.strip_punctuation,
                "unicode_form": self.unicode_form}


DEFAULT_NORMALIZATION = Normalization()


def normalize(text: str, norm: Normalization = DEFAULT_NORMALIZATION) -> str:
    t = unicodedata.normalize(norm.unicode_form, text)
    if norm.lowercase:
        t = t.lower()
    if norm.strip_punctuation:
        t = _PUNCT.sub(" ", t)
    return _SPACES.sub(" ", t).strip()


@dataclass(frozen=True)
class EditCounts:
    substitutions: int
    deletions: int
    insertions: int
    ref_len: int
    hyp_len: int

    @property
    def errors(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    @property
    def hits(self) -> int:
        return self.ref_len - self.substitutions - self.deletions

    @property
    def rate(self) -> float | None:
        return None if self.ref_len == 0 else self.errors / self.ref_len


def edit_counts(ref: Sequence, hyp: Sequence) -> EditCounts:
    """Levenshtein alignment with S/D/I counts (cost 1 each). Ties are broken deterministically
    (prefer match/substitution, then deletion, then insertion)."""
    n, m = len(ref), len(hyp)
    # dp[i][j] = min edits to turn ref[:i] into hyp[:j]
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0] = i
    for j in range(1, m + 1):
        dp[0][j] = j
    for i in range(1, n + 1):
        ri = ref[i - 1]
        for j in range(1, m + 1):
            cost = 0 if ri == hyp[j - 1] else 1
            dp[i][j] = min(dp[i - 1][j - 1] + cost, dp[i - 1][j] + 1, dp[i][j - 1] + 1)
    s = d = ins = 0
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + (0 if ref[i - 1] == hyp[j - 1] else 1):
            if ref[i - 1] != hyp[j - 1]:
                s += 1
            i, j = i - 1, j - 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            d += 1
            i -= 1
        else:
            ins += 1
            j -= 1
    return EditCounts(s, d, ins, n, m)


def _tokens(text: str, level: str, norm: Normalization) -> list[str]:
    t = normalize(text, norm)
    if level == "word":
        return t.split(" ") if t else []
    if level == "char":
        return list(t)
    raise AsrMetricError("level must be 'word' or 'char'")


def utterance_error(ref: str, hyp: str, *, level: str = "word",
                    norm: Normalization = DEFAULT_NORMALIZATION) -> EditCounts:
    return edit_counts(_tokens(ref, level, norm), _tokens(hyp, level, norm))


def wer(ref: str, hyp: str, *, norm: Normalization = DEFAULT_NORMALIZATION) -> float | None:
    return utterance_error(ref, hyp, level="word", norm=norm).rate


def cer(ref: str, hyp: str, *, norm: Normalization = DEFAULT_NORMALIZATION) -> float | None:
    return utterance_error(ref, hyp, level="char", norm=norm).rate


def corpus_report(pairs: Sequence[tuple[str, str]], *,
                  norm: Normalization = DEFAULT_NORMALIZATION) -> dict:
    """pairs: (reference, hypothesis) per utterance. Micro-averaged WER and CER plus the raw
    S/D/I totals and the normalisation used. Utterances with an empty reference still contribute
    their insertions to the totals but are counted separately (their own rate is undefined)."""
    if not pairs:
        raise AsrMetricError("no utterances")
    out: dict = {"n_utterances": len(pairs), "normalization": norm.describe()}
    for level, key in (("word", "wer"), ("char", "cer")):
        tot = [0, 0, 0, 0]
        empty_refs = 0
        for ref, hyp in pairs:
            c = utterance_error(ref, hyp, level=level, norm=norm)
            tot[0] += c.substitutions
            tot[1] += c.deletions
            tot[2] += c.insertions
            tot[3] += c.ref_len
            empty_refs += 1 if c.ref_len == 0 else 0
        out[key] = None if tot[3] == 0 else sum(tot[:3]) / tot[3]
        out[f"{key}_counts"] = {"substitutions": tot[0], "deletions": tot[1], "insertions": tot[2],
                                 "ref_units": tot[3], "empty_reference_utterances": empty_refs}
    return out


def per_utterance(pairs: Sequence[tuple[str, str]], *, norm: Normalization = DEFAULT_NORMALIZATION,
                  key: Callable[[int], str] = str) -> dict[str, dict]:
    """Per-utterance WER/CER (None when the reference is empty), for listing the worst cases."""
    return {key(i): {"wer": wer(r, h, norm=norm), "cer": cer(r, h, norm=norm)} for i, (r, h) in enumerate(pairs)}
