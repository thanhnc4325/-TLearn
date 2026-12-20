"""I/O side of the server-timed live capture (D9 track): start a session, ingest numbered chunks, finish (server assembles the audio and creates the normal speaking submission), and the worker-side
verification that writes the append-only attestation. Every rule that matters is ALSO enforced by database triggers (migration z8v2r4t6p8u0); this module never sends a time of its own.

Closed on purpose: nothing here changes training_student_capture_time(), creates a consent, or makes anything training-eligible. A missing attestation means "not trusted"."""
from __future__ import annotations

import hashlib
import io
import logging
import secrets
import uuid
from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers, UploadFile

from app.models.enums import UserRole
from app.models.user import User
from app.services.capture import proof
from app.services.capture_prototype import WORDS
from app.services.speaking import audio_validation
from app.services.storage_service import storage_service

logger = logging.getLogger(__name__)
MAX_CHUNK_BYTES = 256 * 1024
MAX_SESSIONS_PER_HOUR = 12
# Words the recogniser did NOT reliably hear in the measured test (tools/d9/word_recognisability.py: isolated, four voices, confidence >= 0.5). They stay in the recogniser's closed
# vocabulary (a misheard word must still be a rejection) but are never ISSUED as a challenge, so an honest speaker is not failed by a word the model cannot hear. Measured on synthetic voices only.
WEAK_WORDS = frozenset({"button", "otter", "feather", "copper", "amber", "harbor", "silver", "jungle"})
CHALLENGE_WORDS = tuple(w for w in WORDS if w not in WEAK_WORDS)
_DB_ERRORS = (
    ("expired", status.HTTP_409_CONFLICT, "session_expired", "Phiên thu âm đã hết hạn. Hãy bắt đầu lại."),
    ("already finished", status.HTTP_409_CONFLICT, "session_finished", "Phiên thu âm đã kết thúc."),
    ("without gaps", status.HTTP_409_CONFLICT, "chunk_order", "Dữ liệu âm thanh đến sai thứ tự."),
    ("faster than real time", status.HTTP_429_TOO_MANY_REQUESTS, "too_fast", "Âm thanh được gửi nhanh hơn thời gian thực nên bị từ chối."),
    ("duplicate key", status.HTTP_409_CONFLICT, "chunk_replayed", "Đoạn âm thanh này đã được gửi trước đó."),
)


def _student(user: User) -> None:
    if user.role != UserRole.STUDENT or not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Chỉ học viên đang hoạt động được thu âm theo phiên.")


async def _session_row(db: AsyncSession, user: User, session_id: uuid.UUID) -> dict:
    row = (await db.execute(text(
        "select id, user_id, challenge_words, issued_at, expires_at, chunk_interval_ms, max_bytes_per_second, reveal_second_half_after_ms, clock_timestamp() as db_now "
        "from capture_sessions where id = :i"), {"i": session_id})).mappings().first()
    if row is None or row["user_id"] != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy phiên thu âm.")   # same answer for 'missing' and 'not yours'
    return dict(row)


async def start_session(db: AsyncSession, user: User) -> dict:
    _student(user)
    n = (await db.execute(text("select count(*) from capture_sessions where user_id = :u and issued_at > clock_timestamp() - interval '1 hour'"), {"u": user.id})).scalar_one()
    if n >= MAX_SESSIONS_PER_HOUR:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Bạn đã bắt đầu quá nhiều phiên thu âm. Vui lòng thử lại sau.")
    words = secrets.SystemRandom().sample(CHALLENGE_WORDS, 4)
    sid = (await db.execute(text("insert into capture_sessions (user_id, challenge_words) values (:u, :w) returning id"), {"u": user.id, "w": words})).scalar_one()
    await db.commit()
    return await session_view(db, user, sid)


async def session_view(db: AsyncSession, user: User, session_id: uuid.UUID) -> dict:
    s = await _session_row(db, user, session_id)
    elapsed_ms = (s["db_now"] - s["issued_at"]).total_seconds() * 1000
    second_half = elapsed_ms >= s["reveal_second_half_after_ms"]          # decided by the DATABASE clock; the client cannot ask for the later words early
    att = (await db.execute(text("select verdict, reasons from capture_proofs where session_id = :i"), {"i": session_id})).mappings().first()
    chunks = (await db.execute(text("select count(*) from capture_chunks where session_id = :i"), {"i": session_id})).scalar_one()
    return {
        "session_id": str(session_id), "issued_at": s["issued_at"], "expires_at": s["expires_at"], "chunk_interval_ms": s["chunk_interval_ms"],
        "max_bytes_per_second": s["max_bytes_per_second"], "words": s["challenge_words"][: 4 if second_half else 2], "second_half_revealed": second_half,
        "reveal_second_half_after_ms": s["reveal_second_half_after_ms"], "chunks": int(chunks),
        "state": "expired" if s["db_now"] > s["expires_at"] and att is None else ("collecting" if att is None else ("verified" if att["verdict"] == "verified" else "rejected")),
        "reasons": list(att["reasons"]) if att is not None else [],
    }


def _chunk_path(session_id: uuid.UUID, seq: int) -> tuple[str, str]:
    return f"capture/{session_id}", f"{seq:05d}.part"


async def ingest_chunk(db: AsyncSession, user: User, session_id: uuid.UUID, seq: int, data: bytes) -> dict:
    _student(user)
    await _session_row(db, user, session_id)
    if not data or len(data) > MAX_CHUNK_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE if data else status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Đoạn âm thanh không hợp lệ.")
    sha = hashlib.sha256(data).hexdigest()
    try:
        row = (await db.execute(text("insert into capture_chunks (session_id, seq, byte_len, sha256, cum_bytes) values (:s, :q, :b, :h, 0) returning received_at, cum_bytes"),
                                {"s": session_id, "q": seq, "b": len(data), "h": sha})).mappings().one()
        d, f = _chunk_path(session_id, seq)
        storage_service.save_bytes(d, f, data)
        await db.commit()
    except DBAPIError as exc:
        await db.rollback()
        msg = str(exc.orig)
        for needle, code, key, human in _DB_ERRORS:
            if needle in msg:
                raise HTTPException(status_code=code, detail={"code": key, "message": human}) from exc
        raise
    return {"seq": seq, "received_at": row["received_at"], "bytes": row["cum_bytes"]}


async def finish(db: AsyncSession, user: User, session_id: uuid.UUID, redis, *, topic: str, sentence_id: uuid.UUID | None = None, question_id: uuid.UUID | None = None,
                 model_option_id: str | None = None) -> dict:  # noqa: ANN001
    """Assembles the chunks IN THE SERVER, validates the audio like any upload, creates the normal speaking submission and queues the verification. The student's own file is never trusted."""
    from app.services import speaking_service
    from app.workers.pool import get_arq_pool

    _student(user)
    await _session_row(db, user, session_id)
    if await redis.set(f"capture:finish:{session_id}", "1", nx=True, ex=3600) is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "already_finishing", "message": "Phiên thu âm đã được gửi."})
    try:
        rows = (await db.execute(text("select seq, sha256 from capture_chunks where session_id = :i order by seq"), {"i": session_id})).all()
        if not rows:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": "no_audio", "message": "Chưa có âm thanh nào được gửi."})
        parts = []
        for seq, sha in rows:
            d, f = _chunk_path(session_id, seq)
            b = storage_service.read_bytes(f"{d}/{f}")
            if hashlib.sha256(b).hexdigest() != sha:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "chunk_tampered", "message": "Dữ liệu âm thanh không khớp bản ghi."})
            parts.append(b)
        data = b"".join(parts)
        facts = await audio_validation.validate_audio_upload(data, extension="webm", content_type="audio/webm")
        # SEAL the session before anything else is created: from now on the database refuses any further chunk and a verified proof must be about exactly this audio (hash) and this chunk count.
        try:
            await db.execute(text("insert into capture_finishes (session_id, user_id, chunk_count, audio_sha256) values (:s, :u, :n, :h)"),
                             {"s": session_id, "u": user.id, "n": len(rows), "h": hashlib.sha256(data).hexdigest()})
            await db.commit()
        except DBAPIError as exc:
            await db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"code": "session_finished", "message": "Phiên thu âm đã kết thúc hoặc dữ liệu đã thay đổi. Hãy ghi âm lại."}) from exc
        up = UploadFile(file=io.BytesIO(data), filename="capture.webm", headers=Headers({"content-type": "audio/webm"}))
        sub = await speaking_service.create_submission(db, user=user, topic=topic, lesson_id=None, file=up, sentence_id=sentence_id, question_id=question_id, model_option_id=model_option_id)
        pool = await get_arq_pool()
        await pool.enqueue_job("verify_capture_task", str(session_id), str(sub.submission_id), int(facts.duration_s * 1000))
        return {"submission_id": str(sub.submission_id), "status": sub.status, "audio_ms": int(facts.duration_s * 1000)}
    except BaseException:
        await redis.delete(f"capture:finish:{session_id}")     # nothing was created: the student may try again
        raise


async def verify_capture(db: AsyncSession, *, session_id: uuid.UUID, submission_id: uuid.UUID, audio_ms: int) -> dict:
    """Worker side. Writes ONE append-only attestation (verified or rejected). If the recogniser is unavailable nothing is written: no attestation = not trusted."""
    from app.services.speaking.audio_processing import normalize_to_wav
    from app.services.speaking.vosk_transcription_service import transcribe

    s = (await db.execute(text("select user_id, challenge_words, issued_at, expires_at, chunk_interval_ms, reveal_second_half_after_ms from capture_sessions where id = :i"), {"i": session_id})).mappings().first()
    sub = (await db.execute(text("select user_id, audio_file_path from speaking_submissions where id = :i"), {"i": submission_id})).mappings().first()
    if s is None or sub is None:
        raise ValueError("unknown capture session or submission")
    if (await db.execute(text("select 1 from capture_proofs where session_id = :i"), {"i": session_id})).first():
        return {"outcome": "already_attested"}
    audio = storage_service.read_bytes(sub["audio_file_path"])
    sha = hashlib.sha256(audio).hexdigest()
    chunks = [proof.ChunkFact(r["seq"], r["received_at"], r["byte_len"]) for r in (await db.execute(text("select seq, received_at, byte_len from capture_chunks where session_id = :i order by seq"), {"i": session_id})).mappings()]
    seen = {r[0] for r in (await db.execute(text("select audio_sha256 from capture_proofs where verdict = 'verified'"))).all()}
    wav = await normalize_to_wav(audio)
    result = await transcribe(wav, grammar=list(WORDS))               # closed vocabulary: a misrecognised word is a rejection, never a guess
    heard = [proof.HeardWord(w.word, int(w.start * 1000), int(w.end * 1000), w.confidence) for w in result.words]
    verdict = proof.verify(words=list(s["challenge_words"]), issued_at=s["issued_at"], expires_at=s["expires_at"], reveal_second_half_after_ms=s["reveal_second_half_after_ms"],
                           chunk_interval_ms=s["chunk_interval_ms"], session_user_id=s["user_id"], submission_user_id=sub["user_id"], chunks=chunks, audio_ms=audio_ms, audio_sha256=sha,
                           seen_audio_sha256=seen, heard=heard)
    await db.execute(text(
        "insert into capture_proofs (session_id, submission_id, user_id, verdict, reasons, chunk_count, audio_sha256, audio_ms, heard_words, asr_model, verifier_version) "
        "values (:s, :sub, :u, :v, :r, 0, :h, :ms, :hw, :m, :ver)"),
        {"s": session_id, "sub": submission_id, "u": s["user_id"], "v": "verified" if verdict.verified else "rejected", "r": list(verdict.reasons), "h": sha, "ms": audio_ms,
         "hw": [h.word for h in heard], "m": "vosk-grammar", "ver": proof.VERIFIER_VERSION})
    await db.commit()
    return {"outcome": "verified" if verdict.verified else "rejected", "reasons": list(verdict.reasons)}
