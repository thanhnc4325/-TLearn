"""Round 13 (D9 security review): the worker side of the capture proof, run through the REAL `verify_capture` against a scratch PostgreSQL. Synthetic users, stub recogniser (these tests are about what the
database and the service do when the recogniser fails, repeats or succeeds; the real recogniser is exercised by the browser tests).
Invariants covered here: 8 (no/invalid proof -> NULL), 9 (a worker failure never produces a proof), plus idempotent retry. They do NOT prove who is speaking (SPEAKER_UNVERIFIED)."""
import asyncio
import hashlib
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from conftest import SCRATCH
from sqlalchemy import text

from app.services.capture import service as svc
from app.services.storage_service import storage_service
from tests.integration.test_capture_sessions_pg import blob, session, student, submission_for
from tests.unit.fake_redis import FakeRedis

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")


@pytest.fixture(autouse=True)
async def _real_d9_function_only(db):
    if (await db.execute(text("select obj_description('training_student_capture_time(uuid)'::regprocedure)"))).scalar():
        pytest.skip("this scratch database carries the SCRATCH-ONLY stand-in function; these tests need the real D9 function")
AUDIO = None      # set per test by the autouse fixture below: unique bytes, because the database refuses to verify the same audio twice (replay protection) and the scratch database persists between runs
SHA = None
WORDS = ["amber", "river", "candle", "marble"]


@pytest.fixture(autouse=True)
def _storage(tmp_path, monkeypatch):
    global AUDIO, SHA
    AUDIO = b"synthetic-audio-bytes-for-the-stub-recogniser-" + uuid.uuid4().hex.encode()
    SHA = hashlib.sha256(AUDIO).hexdigest()
    monkeypatch.setattr(storage_service, "base_dir", tmp_path)
    monkeypatch.setattr("app.core.rate_limit.get_redis", lambda: FakeRedis())
    monkeypatch.setattr(storage_service, "read_bytes", lambda p: AUDIO)


def heard(conf=0.9):
    return SimpleNamespace(words=[SimpleNamespace(word=w, start=0.3 + 0.5 * i, end=0.6 + 0.5 * i, confidence=conf) for i, w in enumerate(WORDS)])


async def sealed_capture(db, user, *, chunks=3):
    sid = await session(db, user, reveal=0)                         # reveal immediately: this test is about the worker's behaviour, the reveal rule has its own unit tests
    for seq in range(chunks):
        await svc.ingest_chunk(db, user, sid, seq, blob(3000))
        await asyncio.sleep(0.15)
    sub = await submission_for(db, user)
    await db.execute(text("insert into capture_finishes (session_id, user_id, chunk_count, audio_sha256) values (:s,:u,:n,:h)"), {"s": sid, "u": user.id, "n": chunks, "h": SHA})
    await db.commit()
    return sid, sub


async def proofs(db, sid):
    return (await db.execute(text("select count(*) from capture_proofs where session_id = :s"), {"s": sid})).scalar_one()


async def d9(db, sub):
    return (await db.execute(text("select training_student_capture_time(:s)"), {"s": sub})).scalar_one()


async def test_a_recogniser_failure_writes_no_proof_and_the_d9_function_stays_null(db, make_user):
    u = await student(make_user)
    sid, sub = await sealed_capture(db, u)
    with patch("app.services.speaking.audio_processing.normalize_to_wav", AsyncMock(return_value=b"wav")), \
            patch("app.services.speaking.vosk_transcription_service.transcribe", AsyncMock(side_effect=RuntimeError("recogniser unavailable"))):
        with pytest.raises(RuntimeError):
            await svc.verify_capture(db, session_id=sid, submission_id=sub, audio_ms=2500)
    await db.rollback()
    assert await proofs(db, sid) == 0                              # no attestation = not trusted
    assert await d9(db, sub) is None


async def test_a_crash_between_recognition_and_the_insert_writes_no_proof(db, make_user):
    u = await student(make_user)
    sid, sub = await sealed_capture(db, u)
    with patch("app.services.speaking.audio_processing.normalize_to_wav", AsyncMock(return_value=b"wav")), \
            patch("app.services.speaking.vosk_transcription_service.transcribe", AsyncMock(return_value=heard())), \
            patch("app.services.capture.proof.verify", side_effect=RuntimeError("worker died")):
        with pytest.raises(RuntimeError):
            await svc.verify_capture(db, session_id=sid, submission_id=sub, audio_ms=2500)
    await db.rollback()
    assert await proofs(db, sid) == 0 and await d9(db, sub) is None


async def test_a_verified_proof_for_a_sealed_capture_gives_a_database_time_and_a_retry_is_idempotent(db, make_user):
    u = await student(make_user)
    sid, sub = await sealed_capture(db, u)
    with patch("app.services.speaking.audio_processing.normalize_to_wav", AsyncMock(return_value=b"wav")), \
            patch("app.services.speaking.vosk_transcription_service.transcribe", AsyncMock(return_value=heard())):
        first = await svc.verify_capture(db, session_id=sid, submission_id=sub, audio_ms=2500)
        second = await svc.verify_capture(db, session_id=sid, submission_id=sub, audio_ms=2500)       # arq retries a job: the second run must not add a second proof
    assert first["outcome"] == "verified", first
    assert second == {"outcome": "already_attested"}
    assert await proofs(db, sid) == 1
    t = await d9(db, sub)
    assert t is not None
    issued = (await db.execute(text("select issued_at from capture_sessions where id = :s"), {"s": sid})).scalar_one()
    assert t >= issued                                             # derived from the database clock, never earlier than the session the server issued


async def test_a_wrong_word_is_a_rejected_proof_and_the_d9_function_returns_null(db, make_user):
    u = await student(make_user)
    sid, sub = await sealed_capture(db, u)
    wrong = heard()
    wrong.words[2].word = "button"
    with patch("app.services.speaking.audio_processing.normalize_to_wav", AsyncMock(return_value=b"wav")), \
            patch("app.services.speaking.vosk_transcription_service.transcribe", AsyncMock(return_value=wrong)):
        out = await svc.verify_capture(db, session_id=sid, submission_id=sub, audio_ms=2500)
    assert out["outcome"] == "rejected" and "word_3_missing" in out["reasons"]
    assert await d9(db, sub) is None


async def test_a_proof_for_audio_other_than_the_finished_audio_is_refused_by_the_database(db, make_user):
    """The worker reads the stored audio; if it differs from the audio hash sealed at finish, the insert fails and no proof exists."""
    u = await student(make_user)
    sid, sub = await sealed_capture(db, u)
    monkey = patch.object(storage_service, "read_bytes", lambda p: AUDIO + b"-swapped")
    with monkey, patch("app.services.speaking.audio_processing.normalize_to_wav", AsyncMock(return_value=b"wav")), \
            patch("app.services.speaking.vosk_transcription_service.transcribe", AsyncMock(return_value=heard())):
        with pytest.raises(Exception):
            await svc.verify_capture(db, session_id=sid, submission_id=sub, audio_ms=2500)
    await db.rollback()
    assert await proofs(db, sid) == 0 and await d9(db, sub) is None
