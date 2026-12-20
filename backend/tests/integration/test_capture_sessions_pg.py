"""D9 track (Round 11): server-timed live capture on a scratch PostgreSQL. Database triggers + the real service code; synthetic users and generated audio only.
These are SECURITY tests of the capture evidence. They do NOT prove who is speaking: a second voice, a live relay or a real-time splice are known, accepted limits (SPEAKER_UNVERIFIED)."""
import hashlib
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from conftest import SCRATCH
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.models.enums import UserRole
from app.services.capture import service as svc
from app.services.storage_service import storage_service
from tests.unit.audio_fixtures import valid_audio
from tests.unit.fake_redis import FakeRedis

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
WORDS = ["amber", "river", "candle", "marble"]


@pytest.fixture(autouse=True)
def _storage(tmp_path, monkeypatch):
    monkeypatch.setattr(storage_service, "base_dir", tmp_path)
    fake = FakeRedis()
    monkeypatch.setattr("app.core.rate_limit.get_redis", lambda: fake)
    return fake


async def student(make_user):
    return await make_user(UserRole.STUDENT)


async def session(db, user, *, rate=24000, interval=1000, reveal=5000):
    sid = (await db.execute(text("insert into capture_sessions (user_id, challenge_words, max_bytes_per_second, chunk_interval_ms, reveal_second_half_after_ms) values (:u, :w, :r, :i, :v) returning id"),
                            {"u": user.id, "w": WORDS, "r": rate, "i": interval, "v": reveal})).scalar_one()
    await db.commit()
    return sid


def blob(n: int, salt: str = "") -> bytes:
    return (hashlib.sha256((salt + uuid.uuid4().hex).encode()).digest() * (n // 32 + 1))[:n]


async def test_the_server_clock_writes_the_session_times_whatever_the_caller_sends(db, make_user):
    u = await student(make_user)
    row = (await db.execute(text("insert into capture_sessions (user_id, challenge_words, issued_at, expires_at) values (:u, :w, '2001-01-01', '2999-01-01') returning issued_at, expires_at, clock_timestamp() n"),
                            {"u": u.id, "w": WORDS})).mappings().one()
    await db.commit()
    assert abs((row["n"] - row["issued_at"]).total_seconds()) < 5 and (row["expires_at"] - row["issued_at"]).total_seconds() == 180


async def test_the_second_half_of_the_words_is_not_in_the_response_until_the_database_clock_says_so(db, make_user):
    u = await student(make_user)
    early = await svc.session_view(db, u, await session(db, u, reveal=60000))
    assert len(early["words"]) == 2 and early["second_half_revealed"] is False
    hidden = set(WORDS[2:])
    assert not (hidden & set(str(early).replace("'", " ").split()))             # the later words are nowhere in the payload
    late = await svc.session_view(db, u, await session(db, u, reveal=0))
    assert len(late["words"]) == 4 and late["words"] == WORDS


async def test_start_session_through_the_service_issues_four_unknown_words_to_students_only(db, make_user):
    u = await student(make_user)
    v = await svc.start_session(db, u)
    assert v["state"] == "collecting" and len(v["words"]) == 2 and v["chunks"] == 0
    for role in (UserRole.TEACHER, UserRole.ADMIN):
        with pytest.raises(HTTPException) as e:
            await svc.start_session(db, await make_user(role))
        assert e.value.status_code == 403


async def test_chunks_are_ordered_gap_free_owner_only_and_never_repeat(db, make_user):
    a, b = await student(make_user), await student(make_user)
    sid = await session(db, a)
    first = await svc.ingest_chunk(db, a, sid, 0, blob(3000))
    assert first["seq"] == 0 and first["received_at"] is not None
    with pytest.raises(HTTPException) as e:
        await svc.ingest_chunk(db, a, sid, 2, blob(3000))                       # gap
    assert e.value.status_code == 409 and e.value.detail["code"] == "chunk_order"
    await db.refresh(a); await db.refresh(b)                                      # the service rolled back; reload the ORM objects
    with pytest.raises(HTTPException) as e:
        await svc.ingest_chunk(db, b, sid, 1, blob(3000))                       # someone else's session: indistinguishable from "missing"
    assert e.value.status_code == 404
    await db.refresh(a); await db.refresh(b)
    same = blob(3000)
    await svc.ingest_chunk(db, a, sid, 1, same)
    sid2 = await session(db, a)
    with pytest.raises(HTTPException) as e:
        await svc.ingest_chunk(db, a, sid2, 0, same)                            # identical bytes in another session = replay
    assert e.value.status_code == 409 and e.value.detail["code"] == "chunk_replayed"


async def test_a_bulk_upload_is_refused_by_the_database_because_it_outruns_real_time(db, make_user):
    u = await student(make_user)
    sid = await session(db, u, rate=24000)
    refused = None
    for seq in range(12):                                                       # 12 x 20 kB in well under a second
        try:
            await svc.ingest_chunk(db, u, sid, seq, blob(20000))
        except HTTPException as e:
            refused = (seq, e.status_code, e.detail["code"])
            break
    assert refused is not None and refused[1] == 429 and refused[2] == "too_fast" and refused[0] <= 5


async def test_a_normal_real_time_stream_is_accepted(db, make_user):
    import asyncio
    u = await student(make_user)
    sid = await session(db, u)
    for seq in range(6):
        await svc.ingest_chunk(db, u, sid, seq, blob(4000))                     # ~4 kB per chunk, the real recorder's size
        await asyncio.sleep(0.25)
    assert (await svc.session_view(db, u, sid))["chunks"] == 6


async def test_evidence_rows_are_append_only(db, make_user):
    u = await student(make_user)
    sid = await session(db, u)
    await svc.ingest_chunk(db, u, sid, 0, blob(3000))
    for sql in ("update capture_chunks set seq = 9 where session_id = :s", "delete from capture_chunks where session_id = :s", "update capture_sessions set challenge_words = '{a,b,c,d}' where id = :s",
                "delete from capture_sessions where id = :s"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"s": sid})
        await db.rollback()


async def submission_for(db, user):
    sid = uuid.uuid4()
    await db.execute(text("insert into speaking_submissions (id,user_id,topic,audio_file_path,status,submitted_at) values (:i,:u,'t','/a.webm','processing',now())"), {"i": sid, "u": user.id})
    await db.commit()
    return sid


def att(sid, sub, user, *, verdict="verified", reasons=(), sha=None, ms=5000, chunk_count=999):
    return text("insert into capture_proofs (session_id, submission_id, user_id, verdict, reasons, chunk_count, audio_sha256, audio_ms, verifier_version, first_chunk_at, last_chunk_at) "
                "values (:s, :sub, :u, :v, :r, :c, :h, :ms, 'test', '2001-01-01', '2001-01-01') returning first_chunk_at, last_chunk_at, chunk_count, capture_not_before"), \
        {"s": sid, "sub": sub, "u": user.id, "v": verdict, "r": list(reasons), "c": chunk_count, "h": sha or uuid.uuid4().hex + uuid.uuid4().hex, "ms": ms}


async def attest(db, sid, sub, user, *, sha=None, **kw):
    """Finish-seals the session (as the service does) and then writes the proof, in ONE transaction: a failed attempt leaves nothing behind after the test's rollback."""
    sha = sha or uuid.uuid4().hex + uuid.uuid4().hex
    if kw.get("verdict", "verified") == "verified":
        n = (await db.execute(text("select count(*) from capture_chunks where session_id = :s"), {"s": sid})).scalar_one()
        await db.execute(text("insert into capture_finishes (session_id, user_id, chunk_count, audio_sha256) values (:s, :u, :n, :h)"), {"s": sid, "u": user.id, "n": n, "h": sha})
    return await db.execute(*att(sid, sub, user, sha=sha, **kw))


async def test_attestation_facts_are_recomputed_from_the_chunk_table_and_the_not_before_time_is_derived_in_the_database(db, make_user):
    import asyncio
    u = await student(make_user)
    sid = await session(db, u)
    for seq in range(3):
        await svc.ingest_chunk(db, u, sid, seq, blob(3000))
        await asyncio.sleep(0.2)
    sub = await submission_for(db, u)
    row = (await attest(db, sid, sub, u, ms=2000)).mappings().one()          # the caller lies about first/last/chunk_count
    await db.commit()
    assert row["chunk_count"] == 3 and row["first_chunk_at"].year == 2026 or row["first_chunk_at"].year >= 2026
    assert row["capture_not_before"] is not None
    iss = (await db.execute(text("select issued_at from capture_sessions where id = :s"), {"s": sid})).scalar_one()
    assert row["capture_not_before"] >= iss                                          # never earlier than the server-issued session
    with pytest.raises(HTTPException) as e:                                          # a finished session accepts no further chunk
        await svc.ingest_chunk(db, u, sid, 3, blob(3000))
    assert e.value.status_code == 409 and e.value.detail["code"] == "session_finished"


async def test_attestation_refusals(db, make_user):
    import asyncio
    a, b = await student(make_user), await student(make_user)
    a = SimpleNamespace(id=a.id, role=a.role, is_active=True); b = SimpleNamespace(id=b.id, role=b.role, is_active=True)      # plain copies: rollbacks expire ORM rows
    sid = await session(db, a)
    sub_other = await submission_for(db, b)
    sub_a = await submission_for(db, a)
    with pytest.raises(DBAPIError):                                                  # verified with no chunk at all
        await attest(db, sid, sub_a, a)
    await db.rollback()
    await svc.ingest_chunk(db, a, sid, 0, blob(3000))
    await asyncio.sleep(0.1)
    with pytest.raises(DBAPIError):                                                  # session of one user, recording of another
        await attest(db, sid, sub_other, a)
    await db.rollback()
    with pytest.raises(DBAPIError):                                                  # verified but with reasons, or rejected without any
        await attest(db, sid, sub_a, a, verdict="verified", reasons=["x"])
    await db.rollback()
    with pytest.raises(DBAPIError):
        await attest(db, sid, sub_a, a, verdict="rejected", reasons=[])
    await db.rollback()
    sha = uuid.uuid4().hex + uuid.uuid4().hex
    await attest(db, sid, sub_a, a, sha=sha)
    await db.commit()
    sid2 = await session(db, a)
    await svc.ingest_chunk(db, a, sid2, 0, blob(3000))
    sub2 = await submission_for(db, a)
    with pytest.raises(DBAPIError):                                                  # the same audio can be verified only once (replay)
        await attest(db, sid2, sub2, a, sha=sha)
    await db.rollback()
    await attest(db, sid2, sub2, a, verdict="rejected", reasons=["audio_replayed"], sha=sha)     # but it can be recorded as rejected
    await db.commit()
    for sql in ("update capture_proofs set verdict = 'verified' where session_id = :s", "delete from capture_proofs where session_id = :s"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"s": sid2})
        await db.rollback()


async def test_finish_assembles_on_the_server_creates_one_submission_and_detects_tampering(db, make_user, _storage):
    import asyncio
    u = await student(make_user)
    import random
    data = valid_audio("webm", 2.0 + random.randint(1, 999) / 1000)                    # unique bytes per run: the database refuses any chunk it has ever seen
    third = len(data) // 3
    parts = [data[:third], data[third:2 * third], data[2 * third:]]
    sid = await session(db, u)
    for i, p in enumerate(parts):
        await svc.ingest_chunk(db, u, sid, i, p)
        await asyncio.sleep(0.15)
    pool = MagicMock()
    pool.enqueue_job = AsyncMock()
    with patch("app.workers.pool.get_arq_pool", AsyncMock(return_value=pool)), patch("app.services.speaking_service.get_arq_pool", AsyncMock(return_value=pool)):
        out = await svc.finish(db, u, sid, _storage, topic="Greetings Introductions")
        assert out["submission_id"] and out["audio_ms"] > 1500
        jobs = [c.args[0] for c in pool.enqueue_job.await_args_list]
        assert jobs.count("evaluate_speaking_submission_task") == 1 and jobs.count("verify_capture_task") == 1
        with pytest.raises(HTTPException) as e:
            await svc.finish(db, u, sid, _storage, topic="Greetings Introductions")             # a second finish never creates a second submission
        assert e.value.status_code == 409
    sid2 = await session(db, u)
    for i, p in enumerate(parts):
        await svc.ingest_chunk(db, u, sid2, i, p[::-1] if i == 0 else p + b"\0")
    d, f = svc._chunk_path(sid2, 1)
    (storage_service.base_dir / d / f).write_bytes(b"tampered after upload")
    with pytest.raises(HTTPException) as e:
        await svc.finish(db, u, sid2, FakeRedis(), topic="x")
    assert e.value.status_code == 409 and e.value.detail["code"] == "chunk_tampered"


async def test_the_capture_time_function_never_reads_a_client_value(db):
    """The function is either the NULL stub (before a9w3) or reads ONLY the append-only proofs; it never reads the session row, a chunk time or anything the client sent."""
    if (await db.execute(text("select obj_description('training_student_capture_time(uuid)'::regprocedure)"))).scalar() or "":
        pytest.skip("this scratch database carries the SCRATCH-ONLY stand-in function (its comment says so); the test inspects the real one")
    src = (await db.execute(text("select prosrc from pg_proc where proname = 'training_student_capture_time'"))).scalar_one()
    assert "capture_sessions" not in src and "capture_chunks" not in src and "submitted_at" not in src and "created_at" not in src


async def test_capture_status_reports_integrity_and_speaker_identity_as_two_separate_facts(db, make_user):
    """Round 12: a verified capture is CAPTURE_INTEGRITY_CHECKED; a rejected one or a classic upload is only CAPTURED. The speaker is ALWAYS SPEAKER_UNVERIFIED, whatever the verdict."""
    import asyncio
    from app.services.capture import status as cap_status
    u = await student(make_user)
    sid_ok, sid_bad = await session(db, u), await session(db, u)
    for sid in (sid_ok, sid_bad):
        for seq in range(3):
            await svc.ingest_chunk(db, u, sid, seq, blob(3000))
            await asyncio.sleep(0.15)
    sub_ok, sub_bad, sub_classic = await submission_for(db, u), await submission_for(db, u), await submission_for(db, u)
    await attest(db, sid_ok, sub_ok, u, ms=2000)
    await attest(db, sid_bad, sub_bad, u, verdict="rejected", reasons=["word_1_missing"])
    await db.commit()
    ok, bad, classic = [await cap_status.for_submission(db, s) for s in (sub_ok, sub_bad, sub_classic)]
    assert ok["capture_status"] == "CAPTURE_INTEGRITY_CHECKED" and ok["capture_integrity"] == "passed"
    assert bad["capture_status"] == "CAPTURED" and bad["capture_integrity"] == "failed" and bad["capture_details"]["reasons"] == ["word_1_missing"]
    assert classic["capture_status"] == "CAPTURED" and classic["capture_integrity"] == "not_checked" and "capture_details" not in classic
    for s in (ok, bad, classic):
        assert s["speaker_verification"] == "SPEAKER_UNVERIFIED" and s["speaker_limits"]
        assert "VERIFIED_SPEAKER" not in str(s)


async def test_finishing_seals_the_session_and_binds_the_proof_to_exactly_that_audio(db, make_user):
    """Round 12 (found by the HTTP security test H5c): after finish no chunk may be added (it would stretch the observed upload time), and a verified proof must be about the finished audio."""
    import asyncio
    a, b = await student(make_user), await student(make_user)
    a = SimpleNamespace(id=a.id, role=a.role, is_active=True); b = SimpleNamespace(id=b.id, role=b.role, is_active=True)
    sid = await session(db, a)
    sub = await submission_for(db, a)
    with pytest.raises(DBAPIError):                                                  # a capture without any chunk cannot be sealed
        await db.execute(text("insert into capture_finishes (session_id, user_id, chunk_count, audio_sha256) values (:s,:u,1,'a')"), {"s": sid, "u": a.id})
    await db.rollback()
    for seq in range(3):
        await svc.ingest_chunk(db, a, sid, seq, blob(3000))
        await asyncio.sleep(0.15)
    for who, n in ((b, 3), (a, 2)):                                                  # another user's session, or a chunk count that is not what the caller assembled
        with pytest.raises(DBAPIError):
            await db.execute(text("insert into capture_finishes (session_id, user_id, chunk_count, audio_sha256) values (:s,:u,:n,'a')"), {"s": sid, "u": who.id, "n": n})
        await db.rollback()
    with pytest.raises(DBAPIError):                                                  # a VERIFIED proof of a capture that was never finished
        await db.execute(*att(sid, sub, a))
    await db.rollback()
    sha = uuid.uuid4().hex + uuid.uuid4().hex
    await db.execute(text("insert into capture_finishes (session_id, user_id, chunk_count, audio_sha256) values (:s,:u,3,:h)"), {"s": sid, "u": a.id, "h": sha})
    await db.commit()
    with pytest.raises(HTTPException) as e:                                          # sealed BEFORE any proof exists: no further chunk
        await svc.ingest_chunk(db, a, sid, 3, blob(3000))
    assert e.value.status_code == 409 and e.value.detail["code"] == "session_finished"
    with pytest.raises(DBAPIError):                                                  # a verified proof about DIFFERENT audio than the finished one
        await db.execute(*att(sid, sub, a, sha=uuid.uuid4().hex + uuid.uuid4().hex))
    await db.rollback()
    row = (await db.execute(*att(sid, sub, a, sha=sha, ms=2000))).mappings().one()   # about exactly the finished audio: accepted, chunk facts recomputed
    await db.commit()
    assert row["chunk_count"] == 3
    with pytest.raises(DBAPIError):                                                  # the seal itself is append-only
        await db.execute(text("update capture_finishes set chunk_count = 9 where session_id = :s"), {"s": sid})
    await db.rollback()
