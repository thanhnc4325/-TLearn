"""Dual-query retrieval helpers for the AI Tutor.

`mxbai-embed-large` is English-centric, so a Vietnamese question embeds poorly
against English slide text (measured: the grammar slide for "Khi nào mình dùng am,
is, are?" ranked 7th, while the English question ranked it 1st). The Tutor therefore
also searches with an English rewrite of the question and merges the two rankings.

Everything here is deliberately conservative:
  * the rewrite is only attempted when the question is not already clear English;
  * the rewrite is validated (English terms preserved) and discarded if it is not;
  * any rewrite failure (timeout, Ollama error, bad output) falls back to the original
    query alone -- the Tutor never fails because of the rewrite;
  * rankings are merged by RANK, never by adding cosine scores from two different
    queries (those scores are not shown to be comparable);
  * the rewrite goes through the same chat provider -- hence the same shared Redis
    semaphore -- as every other Ollama chat call.
"""

import asyncio
import logging
import re
import time
from typing import Any

from pydantic import BaseModel

from app.services.ai.chat_provider import ChatProvider
from app.services.ai.ollama_chat_provider import OllamaChatProvider
from app.services.ai.vietnamese import (
    ascii_words,
    looks_like_unaccented_vietnamese,
    normalize_word,
    protected_english_terms,
)

logger = logging.getLogger("tlearn.ai_usage")

# A rewrite that has not finished in this long is abandoned (original query only).
# Measured warm: ~0.3s. Includes any time spent waiting for the shared semaphore.
REWRITE_TIMEOUT_SECONDS = 8.0
MAX_REWRITE_INPUT_CHARS = 300
MAX_REWRITE_OUTPUT_CHARS = 300

# Vietnamese-only letters (with tone marks). Their presence is a reliable signal the
# question is (at least partly) Vietnamese; plain English never contains them.
_VIETNAMESE_LETTERS = set(
    "ăâđêôơưàáạảãằắặẳẵầấậẩẫèéẹẻẽềếệểễìíịỉĩòóọỏõồốộổỗờớợởỡùúụủũừứựửữỳýỵỷỹ"
    "ĂÂĐÊÔƠƯÀÁẠẢÃẰẮẶẲẴẦẤẬẨẪÈÉẸẺẼỀẾỆỂỄÌÍỊỈĨÒÓỌỎÕỒỐỘỔỖỜỚỢỞỠÙÚỤỦŨỪỨỰỬỮỲÝỴỶỸ"
)


class QueryRewrite(BaseModel):
    english_query: str


_REWRITE_SYSTEM_PROMPT = """You rewrite a student's question about an English lesson into English, to be used as a search query over the lesson's slides (grammar points, vocabulary, dialogues, readings, speaking activities).

The question may be Vietnamese with tone marks, Vietnamese typed WITHOUT tone marks (for example "Cach dung there is va there are?"), or a mix of Vietnamese and English. Work out the intended Vietnamese meaning from the lesson context before translating.

Rules:
- Preserve the intent and the subject of the question exactly.
- Keep EVERY English word or term that appears in the question exactly as written (for example: am, is, are, my, mine, present perfect, possessive adjective, proper names, abbreviations).
- Translate only the Vietnamese parts. Do not answer the question, do not add information.
- If the question is already English, return it unchanged.
- Output JSON with a single field "english_query".

Examples:
Question: Khi nào mình dùng am, is, are?
english_query: When do I use am, is, are?
Question: my và mine khác nhau thế nào?
english_query: What is the difference between my and mine?
Question: Cach dung there is va there are?
english_query: How do I use there is and there are?
Question: Phan biet since va for
english_query: What is the difference between since and for?
"""


def needs_rewrite(query: str) -> bool:
    """True only when the question is not already clear English: it contains Vietnamese
    letters (tone marks), or it is Vietnamese typed without tone marks (at least two
    distinct high-frequency Vietnamese words -- see `vietnamese.py`). Clear English --
    including very short English like "my, your" or "verb to be" -- is never rewritten,
    and neither is a question with too little signal to classify (a wrong translation is
    worse than no rewrite)."""
    if any(ch in _VIETNAMESE_LETTERS for ch in query):
        return True
    return looks_like_unaccented_vietnamese(query)


def protected_terms(question: str) -> set[str]:
    """English terms a rewrite must keep (am, is, are, my, mine, present, perfect,
    countable, proper names, acronyms ...). Vietnamese words typed without tone marks
    (danh, mua, sinh ...) are NOT terms: see `vietnamese.protected_english_terms`."""
    return protected_english_terms(question)


def _stem(token: str) -> str:
    return token[:-1] if len(token) > 3 and token.endswith("s") else token


def preserves_english_terms(original: str, rewrite: str) -> bool:
    """Every protected English term of the original must still be in the rewrite (a plain
    singular/plural change, e.g. adjectives/adjective, does not count as dropping it)."""
    rewrite_tokens = {normalize_word(t) for t in ascii_words(rewrite)}
    rewrite_stems = {_stem(t) for t in rewrite_tokens}
    return all(t in rewrite_tokens or _stem(t) in rewrite_stems for t in protected_terms(original))


def clean_rewrite(raw: str) -> str:
    return " ".join(raw.strip().strip("\"'“”`").split())[:MAX_REWRITE_OUTPUT_CHARS]


async def rewrite_to_english(
    query: str, *, chat_provider: ChatProvider, user_id: str | None = None
) -> str | None:
    """The validated English rewrite of `query`, or None (then use the original alone).
    Never raises (except task cancellation): every failure is logged and swallowed."""
    started = time.monotonic()
    outcome = "ok"
    result: str | None = None
    try:
        kwargs: dict[str, Any] = {
            "system_prompt": _REWRITE_SYSTEM_PROMPT,
            "user_prompt": query[:MAX_REWRITE_INPUT_CHARS],
            "response_model": QueryRewrite,
            "user_id": user_id,
        }
        if isinstance(chat_provider, OllamaChatProvider):
            # Deterministic and short: a search query, not prose.
            kwargs["options"] = {"temperature": 0, "num_predict": 80}
        parsed = await asyncio.wait_for(
            chat_provider.generate_structured(**kwargs), timeout=REWRITE_TIMEOUT_SECONDS
        )
        candidate = clean_rewrite(parsed.english_query) if parsed else ""
        if not candidate:
            outcome = "empty"
        elif candidate.lower() == query.strip().lower():
            outcome = "unchanged"
        elif not preserves_english_terms(query, candidate):
            outcome = "dropped_english_terms"
        else:
            result = candidate
    except asyncio.TimeoutError:
        outcome = "timeout"
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- the rewrite must never break the Tutor
        outcome = f"error:{type(exc).__name__}"
    logger.info(
        "ai_tutor_query_rewrite outcome=%s used=%s seconds=%.3f",
        outcome,
        result is not None,
        time.monotonic() - started,
    )
    return result


def merge_by_best_rank(
    ranked_lists: list[list[tuple[Any, Any, float]]], *, limit: int
) -> list[tuple[Any, Any, float]]:
    """Merges rankings of `(chunk, page, similarity)` from different queries.

    A chunk's position is its BEST rank in any list (rank 1 beats rank 2 regardless of
    which query produced it). Ties on best rank prefer the chunk found by more of the
    queries (smaller sum of ranks, a missing list counting as `limit + 1`), then the
    higher similarity from the list where it ranked best, then the lower page number.
    Cosine scores of different queries are never added or averaged. The similarity
    kept on each result is the one from the list where that chunk ranked best.
    """
    missing = limit + 1
    best: dict[Any, dict[str, Any]] = {}
    for results in ranked_lists:
        for rank, item in enumerate(results, start=1):
            entry = best.setdefault(
                item[0].id, {"item": item, "ranks": [], "best_rank": rank, "best_score": item[2]}
            )
            entry["ranks"].append(rank)
            if rank < entry["best_rank"] or (
                rank == entry["best_rank"] and item[2] > entry["best_score"]
            ):
                entry.update(item=item, best_rank=rank, best_score=item[2])

    def sort_key(entry: dict[str, Any]):
        rank_sum = sum(entry["ranks"]) + missing * (len(ranked_lists) - len(entry["ranks"]))
        return (entry["best_rank"], rank_sum, -entry["best_score"], entry["item"][1].page_number)

    return [e["item"] for e in sorted(best.values(), key=sort_key)[:limit]]
