"""What is known about how a student recording was captured, in words that never over-claim.

Two independent facts, kept apart on purpose:
  * capture integrity   what the server could CHECK about the capture (a server-timed session, gap-free chunks, real-time arrival, challenge words heard in order after they were revealed);
  * speaker identity    who is speaking. NOTHING in the system verifies this, so it is always SPEAKER_UNVERIFIED. A passed capture check is never presented as identity.
Read-only: this module never writes and never changes any eligibility."""
from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

SPEAKER_UNVERIFIED = "SPEAKER_UNVERIFIED"
SPEAKER_LIMITS = (
    "Danh tính người nói chưa được xác minh.",
    "Kiểm tra thu âm không phát hiện được giọng thứ hai, chuyển tiếp trực tiếp hoặc ghép âm thanh được phát theo thời gian thực.",
)


async def for_submission(db: AsyncSession, submission_id: uuid.UUID) -> dict:
    row = (await db.execute(text(
        "select p.verdict, p.reasons, p.verifier_version, p.capture_not_before, p.audio_ms, p.chunk_count, p.heard_words, p.session_id "
        "from capture_proofs p where p.submission_id = :s"), {"s": submission_id})).mappings().first()
    if row is None:
        state, integrity = "CAPTURED", "not_checked"          # classic single-file upload (or the check has not run yet): the audio is received, nothing about its capture is established
    elif row["verdict"] == "verified":
        state, integrity = "CAPTURE_INTEGRITY_CHECKED", "passed"
    else:
        state, integrity = "CAPTURED", "failed"
    out = {"capture_status": state, "capture_integrity": integrity, "speaker_verification": SPEAKER_UNVERIFIED, "speaker_limits": list(SPEAKER_LIMITS)}
    if row is not None:
        out["capture_details"] = {"reasons": list(row["reasons"]), "verifier_version": row["verifier_version"], "audio_ms": row["audio_ms"], "chunk_count": row["chunk_count"],
                                  "trusted_capture_not_before": row["capture_not_before"], "session_id": str(row["session_id"])}
    return out
