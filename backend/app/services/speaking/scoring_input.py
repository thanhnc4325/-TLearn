"""What the AI grader is given to read: the student's ANSWER, without the four verification words of a server-timed capture.

The student reads four random words aloud before answering (D9 capture check). They prove when the recording was made; they are not part of the answer, so they must not reach the rubric. The stored
audio and the stored transcript keep them: only the text sent to the grader changes, and the stored evaluation names exactly what was left out (`scoring_input`).

Why not simply delete the four words from the text: the open-vocabulary recogniser often mishears an isolated word ("lemon napkin" -> "lamb and app kid"). So the words are located in TIME with the same
closed-vocabulary pass the capture check uses, and the transcript words spoken at that moment are left out, whatever they were heard as.

Never guesses: the words are only left out when at least two of them are found in the issued order at the start of the recording (they are read before the answer), or all four anywhere in order. A student
who skipped them, or whose answer happens to contain one of them ("the river near my house"), keeps every word."""
from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from app.core.config import get_settings
from app.services.capture.proof import MIN_WORD_CONF
from app.services.capture_prototype import WORDS
from app.services.speaking.vosk_transcription_service import LOW_CONFIDENCE_THRESHOLD, TranscriptWord, transcribe

logger = logging.getLogger("tlearn.speaking_scoring")

MAX_GAP_WORDS = 2          # at most this many other transcript words before the first verification word, or between two of them (hesitation, or a verification word that was not recognised)
MIN_FOUND = 2
PAD_SECONDS = 0.1          # the two recognition passes cut the same word at slightly different times


@dataclass(frozen=True)
class ScoringInput:
    text: str
    low_confidence_words: list[str]
    excluded: list[str] = field(default_factory=list)      # transcript words (as heard) that the grader does not see

    def record(self) -> dict | None:
        """Stored with the evaluation, only when something was left out."""
        return {"excluded_words": self.excluded, "reason": "capture_verification_words"} if self.excluded else None


def _inside(w: TranscriptWord, spans: list[tuple[float, float]]) -> bool:
    length = max(w.end - w.start, 0.01)
    return any(min(w.end, e + PAD_SECONDS) - max(w.start, s - PAD_SECONDS) >= length / 2 for s, e in spans)


def _chain(words: list[TranscriptWord], challenge: list[str], hits: list[TranscriptWord], *, max_gap: int | None) -> list[TranscriptWord | None]:
    """The verification words in the issued order, each the earliest hit after the previous one; with `max_gap`, only while at most that many other words lie in between."""
    found: list[TranscriptWord | None] = []
    after = 0.0
    for target in challenge:
        hit = next((h for h in hits if h.word.lower() == target and h.start >= after - PAD_SECONDS), None)
        if hit is not None and max_gap is not None:
            between = [w for w in words if w.start >= after - 0.01 and w.end <= hit.start + PAD_SECONDS]
            if len(between) > max_gap:
                hit = None
        found.append(hit)
        if hit is not None:
            after = hit.end
    return found


def split(words: list[TranscriptWord], challenge: list[str], heard: list[TranscriptWord]) -> set[int]:
    """Indexes of the transcript words that belong to the spoken verification words. `heard` = the closed-vocabulary pass over the same audio. Pure."""
    challenge = [c.lower() for c in challenge]
    hits = sorted([h for h in heard if h.confidence >= MIN_WORD_CONF and h.word.lower() in challenge] + [w for w in words if w.word.lower() in challenge], key=lambda h: h.start)
    found = _chain(words, challenge, hits, max_gap=MAX_GAP_WORDS)
    if sum(f is not None for f in found) < MIN_FOUND:
        found = _chain(words, challenge, hits, max_gap=None)
        if not all(found):
            return set()
    spans = [(f.start, f.end) for f in found if f is not None]
    out = {i for i, w in enumerate(words) if _inside(w, spans)}
    # a verification word that neither pass recognised, between two that were: the few words heard in its place are that word
    known = [k for k, f in enumerate(found) if f is not None]
    if known[0] > 0:                                         # ... and the same before the first one (at most MAX_GAP_WORDS, see _chain)
        out |= {i for i, w in enumerate(words) if w.end <= found[known[0]].start + PAD_SECONDS}
    for a, b in zip(known, known[1:]):
        if b > a + 1:
            gap = [i for i, w in enumerate(words) if i not in out and w.start >= found[a].end - PAD_SECONDS and w.end <= found[b].start + PAD_SECONDS]
            if len(gap) <= MAX_GAP_WORDS:
                out |= set(gap)
    return out


def build(text_: str, words: list[TranscriptWord], excluded: set[int]) -> ScoringInput:
    if not excluded:
        return ScoringInput(text_, [w.word for w in words if w.confidence < LOW_CONFIDENCE_THRESHOLD])
    kept = [w for i, w in enumerate(words) if i not in excluded]
    return ScoringInput(" ".join(w.word for w in kept), [w.word for w in kept if w.confidence < LOW_CONFIDENCE_THRESHOLD], [w.word for i, w in enumerate(words) if i in excluded])


async def challenge_of(db: Any, *, user_id: uuid.UUID, audio: bytes) -> list[str] | None:
    """The four words of the capture session that produced exactly this audio; None for a classic upload. The session is sealed with the audio's hash before the submission exists."""
    row = (await db.execute(text("select s.challenge_words from capture_finishes f join capture_sessions s on s.id = f.session_id where f.user_id = :u and f.audio_sha256 = :h limit 1"),
                            {"u": user_id, "h": hashlib.sha256(audio).hexdigest()})).first()
    return list(row[0]) if row else None


async def for_recording(db: Any, *, user_id: uuid.UUID, audio: bytes, wav: bytes, transcript: Any) -> ScoringInput:
    """The grader's input for a fresh transcript. Without a capture session it is the transcript itself."""
    unchanged = ScoringInput(transcript.text, transcript.low_confidence_words)
    if not get_settings().capture_v2_enabled or not transcript.words:
        return unchanged
    challenge = await challenge_of(db, user_id=user_id, audio=audio)
    if not challenge:
        return unchanged
    try:
        heard = (await transcribe(wav, grammar=list(WORDS))).words
    except Exception:  # noqa: BLE001 -- the words that were recognised as themselves can still be left out
        logger.warning("closed-vocabulary pass failed: verification words are matched by text only", exc_info=True)
        heard = []
    result = build(transcript.text, transcript.words, split(transcript.words, challenge, heard))
    logger.info("scoring input: %d of %d transcript words left out as verification words", len(result.excluded), len(transcript.words))
    return result


def for_stored(submission: Any) -> ScoringInput:
    """The same input again for a later re-score: the stored evaluation says which words were left out. A submission scored before this existed is read as it always was."""
    raw = [w for w in (submission.transcript_words or []) if isinstance(w, dict) and "word" in w]
    low = [w["word"] for w in raw if w.get("confidence", 1.0) < LOW_CONFIDENCE_THRESHOLD]
    words = [TranscriptWord(w["word"], float(w.get("start") or 0), float(w.get("end") or 0), float(w.get("confidence", 1.0))) for w in raw]
    stored = submission.evaluation if isinstance(getattr(submission, "evaluation", None), dict) else {}
    excluded = list((stored.get("scoring_input") or {}).get("excluded_words") or [])
    if not excluded:
        return ScoringInput(submission.transcript_text or "", low)
    picked, pos = set(), 0
    for target in excluded:                                  # stored in spoken order
        i = next((i for i in range(pos, len(words)) if words[i].word == target), None)
        if i is None:
            return ScoringInput(submission.transcript_text or "", low)
        picked.add(i)
        pos = i + 1
    return build(submission.transcript_text or "", words, picked)
