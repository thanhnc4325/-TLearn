"""D9 SPIKE (Round 7) -- PROTOTYPE, NOT WIRED INTO ANYTHING. A server-authoritative, challenge-response proof of a "capture NOT BEFORE" timestamp for a student recording.

Idea: the server issues a random spoken CHALLENGE (4 words) at its own clock time `issued_at`. The student records while reading it. The recording is accepted as "captured no earlier than issued_at"
only if (all must hold): the same user, inside the window, a challenge used once, an audio never seen before (replay), and the ASR transcript of THIS audio contains the challenge phrase (so the audio
cannot pre-date the challenge: the words did not exist before the server drew them). The value D9 needs is `capture >= policy.approved_at`; a LOWER bound is exactly that. The proof also gives an UPPER bound
(`received_at`), so the capture interval is at most TTL wide.

What it does NOT prove (stated, not hidden): that the voice is the account owner's, that the audio is not synthesised/relayed LIVE by someone else within the window, that the device microphone was used.
It adds friction (the student must read a phrase) and changes the speaking UX; that is a product decision for the owner. Nothing here changes D9 (still BLOCKED): the production
`training_student_capture_time()` keeps returning NULL; the matching tables live in `alembic_proposed/` and are applied nowhere."""
from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.services.evaluation.asr_metrics import wer

TTL = timedelta(seconds=90)            # window between issuing the challenge and receiving the audio
MAX_PHRASE_WER = 0.25                  # ASR tolerance: at most 1 word in 4 may be misrecognised
WORDS = ("amber", "river", "candle", "marble", "orange", "garden", "pillow", "rocket", "violin", "window", "yellow", "button", "copper", "forest", "silver", "ticket",
         "magnet", "pepper", "castle", "island", "mirror", "basket", "dragon", "feather", "harbor", "jungle", "lemon", "meadow", "napkin", "otter", "planet", "quartz")


@dataclass(frozen=True)
class Challenge:
    id: uuid.UUID
    user_id: uuid.UUID
    phrase: str
    issued_at: datetime         # SERVER clock; the only time the proof relies on
    expires_at: datetime


@dataclass(frozen=True)
class Verdict:
    verified: bool
    capture_not_before: datetime | None
    capture_not_after: datetime | None
    reasons: tuple[str, ...] = field(default_factory=tuple)


def issue(user_id: uuid.UUID, now: datetime, *, rng: secrets.SystemRandom | None = None) -> Challenge:
    rng = rng or secrets.SystemRandom()
    phrase = " ".join(rng.sample(WORDS, 4))
    return Challenge(id=uuid.uuid4(), user_id=user_id, phrase=phrase, issued_at=now, expires_at=now + TTL)


def phrase_match(phrase: str, transcript: str) -> float:
    """Best (lowest) WER of `phrase` against any equally long window of the transcript; 1.0 when the transcript is shorter or empty."""
    p = phrase.split()
    t = (transcript or "").lower().split()
    if not t:
        return 1.0
    n = len(p)
    best = 1.0
    for i in range(max(1, len(t) - n + 1)):
        w = wer(phrase, " ".join(t[i:i + n]))
        if w is not None:
            best = min(best, w)
    return best


def verify(challenge: Challenge, *, submission_user_id: uuid.UUID, received_at: datetime, audio: bytes, transcript: str,
           seen_audio_sha256: set[str], used_challenge_ids: set[uuid.UUID]) -> Verdict:
    reasons: list[str] = []
    if submission_user_id != challenge.user_id:
        reasons.append("other_user")
    if challenge.id in used_challenge_ids:
        reasons.append("challenge_reused")
    if received_at < challenge.issued_at:
        reasons.append("received_before_issue")      # impossible unless clocks or the request are forged
    if received_at > challenge.expires_at:
        reasons.append("expired")
    if hashlib.sha256(audio).hexdigest() in seen_audio_sha256:
        reasons.append("audio_replayed")
    if phrase_match(challenge.phrase, transcript) > MAX_PHRASE_WER:
        reasons.append("phrase_not_spoken")
    if reasons:
        return Verdict(False, None, None, tuple(reasons))
    return Verdict(True, challenge.issued_at, received_at, ())
