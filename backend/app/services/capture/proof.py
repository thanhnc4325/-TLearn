"""Pure verification rules for a server-timed live capture (no database, no network, no clock): every attack in the D9 threat model is a unit test against this function.

Inputs are facts the SERVER observed: when each chunk arrived (database clock), how many bytes, the decoded audio length, the audio hash, and the words the speech recogniser heard (constrained to the
32-word challenge vocabulary). Nothing the client reports about time is an input.

What a verified result means: the audio was uploaded in real time, inside a session the server opened, by the account that owns the recording, contains all four challenge words in the order they were
issued (the last two only revealed mid-recording and spoken after the reveal), and has never been verified before. What it does NOT mean (stated, not hidden): that the voice is the account owner's, or that
nobody played or relayed speech into the microphone in real time. Those need a speaker / device attestation decision from the owner."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

VERIFIER_VERSION = "d9-v2.0"
SLACK_MS = 3000            # tolerance between audio length and the server-observed upload time (encoder latency, network jitter)
MIN_AUDIO_MS = 2000        # four words cannot be said in less
MIN_WORD_CONF = 0.5
REVEAL_MARGIN_MS = 300     # words 3-4 must start at least this long AFTER the moment the server revealed them (a person needs time to read and say them)


@dataclass(frozen=True)
class ChunkFact:
    seq: int
    received_at: datetime      # DATABASE clock
    byte_len: int


@dataclass(frozen=True)
class HeardWord:
    word: str
    start_ms: int
    end_ms: int
    conf: float


@dataclass(frozen=True)
class Verdict:
    verified: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)


def verify(
    *,
    words: list[str],
    issued_at: datetime,
    expires_at: datetime,
    reveal_second_half_after_ms: int,
    chunk_interval_ms: int,
    session_user_id: uuid.UUID,
    submission_user_id: uuid.UUID,
    chunks: list[ChunkFact],
    audio_ms: int,
    audio_sha256: str,
    seen_audio_sha256: set[str],
    heard: list[HeardWord],
) -> Verdict:
    r: list[str] = []
    if session_user_id != submission_user_id:
        r.append("other_user")
    if not chunks:
        r.append("no_chunks")
    else:
        ordered = sorted(chunks, key=lambda c: c.seq)
        if [c.seq for c in ordered] != list(range(len(ordered))):
            r.append("chunk_gap")
        first, last = ordered[0].received_at, ordered[-1].received_at
        if first < issued_at:
            r.append("chunk_before_issue")
        if last > expires_at:
            r.append("expired")
        elapsed_ms = (last - first).total_seconds() * 1000
        if audio_ms > elapsed_ms + chunk_interval_ms + SLACK_MS:
            r.append("faster_than_real_time")           # a pre-recorded / bulk-uploaded file cannot be uploaded faster than it was "spoken"
        # wall-clock estimate of the audio start, anchored on the FIRST chunk (the first chunk arrives after its own interval was recorded). Anchoring on the last chunk would let a client
        # delay the final upload to make every word look later than it was.
        start_wall = first - timedelta(milliseconds=chunk_interval_ms)
    if audio_ms < MIN_AUDIO_MS:
        r.append("too_short")
    if audio_sha256 in seen_audio_sha256:
        r.append("audio_replayed")

    # all four words, in the issued order, each heard with enough confidence (no tolerance for a wrong word)
    good = [(i, h) for i, h in enumerate(heard) if h.conf >= MIN_WORD_CONF]
    pos = 0
    matched: list[HeardWord | None] = []
    for target in words:
        hit = next(((i, h) for i, h in good if i >= pos and h.word.lower() == target.lower()), None)
        if hit is None:
            matched.append(None)
        else:
            matched.append(hit[1])
            pos = hit[0] + 1
    for k, m in enumerate(matched):
        if m is None:
            present = any(h.word.lower() == words[k].lower() for _, h in good)
            r.append(f"word_{k + 1}_out_of_order" if present else f"word_{k + 1}_missing")
    if chunks and all(m is not None for m in matched[2:]):
        reveal_wall = issued_at + timedelta(milliseconds=reveal_second_half_after_ms + REVEAL_MARGIN_MS)
        for k in (2, 3):
            m = matched[k]
            if m is not None and start_wall + timedelta(milliseconds=m.start_ms) < reveal_wall:
                r.append("second_half_before_reveal")
                break
    return Verdict(not r, tuple(dict.fromkeys(r)))
