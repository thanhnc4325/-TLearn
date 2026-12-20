"""D9 spike (Round 7) on a SCRATCH database, run with the scratch SUPERUSER (it creates objects and swaps a function). It shows (1) production keeps failing closed, (2) the proposed tables are tamper
resistant, (3) swapping ONE function would make a verified recording eligible and nothing else. It is NOT evidence that D9 is satisfied: the function is restored to the NULL stub at the end."""
import importlib.util
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import consent_helpers as ch
import pytest
from conftest import SCRATCH
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

import test_training_api_pg as base
from test_training_api_pg import submission
from app.models.enums import UserRole
from app.services.training_data import student_consent_service as scs
from app.services.training_data.domain import DomainError

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
users = base.users
_settings = base._settings
_wire_db = base._wire_db

PROTO = Path(__file__).resolve().parents[2] / "alembic_proposed" / "u3q7m9o1j3l5_capture_challenge_prototype.py"
STUB = "CREATE OR REPLACE FUNCTION training_student_capture_time(sub uuid) RETURNS timestamptz AS $$ SELECT NULL::timestamptz $$ LANGUAGE sql STABLE"
SWAP = "CREATE OR REPLACE FUNCTION training_student_capture_time(sub uuid) RETURNS timestamptz AS $$ SELECT training_student_capture_time_proto(sub) $$ LANGUAGE sql STABLE"


def _statements():
    spec = importlib.util.spec_from_file_location("proto_mig", PROTO)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.STATEMENTS


async def _attest(db, user_id, sub_id, *, verdict="verified", received_delta=30, audio=None):
    cid = (await db.execute(text("INSERT INTO capture_challenges (user_id, phrase, issued_at, expires_at) VALUES (:u,'amber river candle marble', now() - interval '1 year', now() + interval '90 seconds') RETURNING id"), {"u": user_id})).scalar()
    sha = audio or uuid.uuid4().hex + uuid.uuid4().hex
    reasons = "'{}'" if verdict == "verified" else "ARRAY['phrase_not_spoken']"
    await db.execute(text(f"INSERT INTO capture_attestations (challenge_id, submission_id, audio_sha256, received_at, verdict, reasons) VALUES (:c,:s,:a, now() + make_interval(secs => :d), :v, {reasons})"),
                     {"c": cid, "s": sub_id, "a": sha, "d": received_delta, "v": verdict})
    await db.commit()
    return cid


@pytest.mark.skip(reason="SUPERSEDED (Round 12): this Round-7 spike assumed the capture-time function is the NULL stub. D9 is now opened by migrations a9w3/b0x4/c1y5 on the server-timed capture (tests/integration/test_capture_sessions_pg.py and test_capture_open_proposal_pg.py). Kept as history; the prototype tables live in alembic_proposed/ only.")
async def test_d9_spike_fail_closed_tamper_resistance_and_the_single_function_swap(db, users, tmp_path, _settings):
    # --- (1) production behaviour: no trusted capture time -> the recording cannot be offered for training
    s1 = users.s1
    sub0 = submission(db, s1)
    await db.commit()
    p = await ch.ensure_policy(db, users.admin)
    cj = await ch.consent_json(db)
    with pytest.raises(DomainError) as e:
        await scs.grant(db, user=s1, submission_id=sub0.id, acknowledged=True, policy_version=cj["policyVersion"], policy_sha256=cj["policySha256"])
    assert e.value.code == "capture_time_untrusted"

    # --- (2) the proposed schema
    for stmt in _statements():
        await db.execute(text(stmt))
    await db.commit()
    s1_id, admin_id = s1.id, users.admin.id
    ok_sub, bad_sub, other_sub = submission(db, s1), submission(db, s1), submission(db, users.s2)
    await db.commit()
    ok_id, bad_id, other_id = ok_sub.id, bad_sub.id, other_sub.id
    # issued_at is the database clock even when a client tries to back-date it
    cid = await _attest(db, s1_id, ok_id)
    issued = (await db.execute(text("SELECT issued_at FROM capture_challenges WHERE id=:c"), {"c": cid})).scalar()
    assert abs((datetime.now(UTC) - issued).total_seconds()) < 60, "a client-supplied issued_at must be overwritten by now()"
    assert (await db.execute(text("SELECT training_student_capture_time_proto(:s)"), {"s": ok_id})).scalar() == issued
    await _attest(db, s1_id, bad_id, verdict="rejected")
    assert (await db.execute(text("SELECT training_student_capture_time_proto(:s)"), {"s": bad_id})).scalar() is None  # a rejected attestation proves nothing
    assert (await db.execute(text("SELECT training_student_capture_time_proto(:s)"), {"s": uuid.uuid4()})).scalar() is None
    cid2 = (await db.execute(text("INSERT INTO capture_challenges (user_id, phrase, expires_at) VALUES (:u,'a b c d', now() + interval '60 seconds') RETURNING id"), {"u": s1_id})).scalar()
    await db.commit()
    forgeries = [
        ("UPDATE capture_attestations SET verdict='verified', reasons='{}' WHERE submission_id=:s", {"s": bad_id}),
        ("DELETE FROM capture_attestations WHERE submission_id=:s", {"s": ok_id}),
        ("UPDATE capture_challenges SET issued_at = now() - interval '5 years' WHERE id=:c", {"c": cid}),
        ("INSERT INTO capture_attestations (challenge_id, submission_id, audio_sha256, received_at, verdict) VALUES (:c,:s,repeat('b',64),now(),'verified')", {"c": cid, "s": bad_id}),        # challenge used twice
        ("INSERT INTO capture_attestations (challenge_id, submission_id, audio_sha256, received_at, verdict) VALUES (:c,:s,repeat('c',64),now(),'verified')", {"c": cid2, "s": other_id}),     # another user's recording
        ("INSERT INTO capture_attestations (challenge_id, submission_id, audio_sha256, received_at, verdict) VALUES (:c,:s,repeat('d',64),now() + interval '1 hour','verified')", {"c": cid2, "s": bad_id}),  # outside the window
    ]
    for sql, params in forgeries:
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), params)
        await db.rollback()
    # the same audio cannot be verified twice (replay), even for a different challenge/submission
    sha_used = (await db.execute(text("SELECT audio_sha256 FROM capture_attestations WHERE submission_id=:s"), {"s": ok_id})).scalar()
    with pytest.raises(DBAPIError):
        await _attest(db, s1_id, bad_id, audio=sha_used)
    await db.rollback()

    # --- (3) the single-function swap (SCRATCH ONLY): verified -> eligible; unverified / pre-policy -> still refused
    await db.execute(text(SWAP))
    await db.commit()
    try:
        for who in (s1, users.admin):
            await db.refresh(who)
        # the verified recording's challenge was issued AFTER the policy approval -> eligible
        res = await scs.grant(db, user=s1, submission_id=ok_id, acknowledged=True, policy_version=cj["policyVersion"], policy_sha256=cj["policySha256"])
        assert res["consent"] == "granted"
        with pytest.raises(DomainError) as e2:   # no attestation -> still fails closed
            await scs.grant(db, user=s1, submission_id=bad_id, acknowledged=True, policy_version=cj["policyVersion"], policy_sha256=cj["policySha256"])
        assert e2.value.code == "capture_time_untrusted"
        # a verified proof that is OLDER than the policy approval is refused by the existing D9 guard (capture < approved_at)
        old_sub = submission(db, s1)
        await db.commit()
        old_id = old_sub.id
        cid_old = (await db.execute(text("INSERT INTO capture_challenges (user_id, phrase, expires_at) VALUES (:u,'x y z w', now() + interval '60 seconds') RETURNING id"), {"u": s1_id})).scalar()
        await db.execute(text("INSERT INTO capture_attestations (challenge_id, submission_id, audio_sha256, received_at, verdict) VALUES (:c,:s,repeat('e',64),now(),'verified')"), {"c": cid_old, "s": old_id})
        await db.commit()
        # a NEW policy is approved after that challenge was issued -> the proof is older than the approval -> the existing guard refuses it
        await ch.approve_policy(db, users.admin, "student")
        for who in (s1, users.admin):
            await db.refresh(who)
        cj2 = await ch.consent_json(db)
        with pytest.raises(DomainError) as e3:
            await scs.grant(db, user=s1, submission_id=old_id, acknowledged=True, policy_version=cj2["policyVersion"], policy_sha256=cj2["policySha256"])
        assert e3.value.code == "recorded_before_policy_approval"
    finally:
        await db.execute(text(STUB))   # restore the production NULL stub: D9 stays BLOCKED
        await db.commit()
    assert (await db.execute(text("SELECT training_student_capture_time(:s)"), {"s": ok_id})).scalar() is None
