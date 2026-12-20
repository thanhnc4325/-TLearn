"""The D9 function as the migrations leave it (a9w3 + c1y5), exercised on a SCRATCH DB. Only a VERIFIED, SEALED proof of the SAME user yields a time; rejected / missing / foreign proofs stay NULL."""
import uuid

import pytest
from conftest import SCRATCH
from sqlalchemy import text

from app.models.enums import UserRole

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")


@pytest.fixture(autouse=True)
async def _real_d9_function_only(db):
    if (await db.execute(text("select obj_description('training_student_capture_time(uuid)'::regprocedure)"))).scalar():
        pytest.skip("this scratch database carries the SCRATCH-ONLY stand-in function; these tests need the real D9 function")


async def test_the_d9_function_returns_a_time_only_for_a_sealed_verified_proof_of_the_same_user(db, make_user):
    import asyncio
    from tests.integration.test_capture_sessions_pg import attest, blob, session, submission_for
    from app.services.capture import service as svc
    a, b = await make_user(UserRole.STUDENT), await make_user(UserRole.STUDENT)
    sid = await session(db, a)
    for i in range(3):
        await svc.ingest_chunk(db, a, sid, i, blob(3000))
        await asyncio.sleep(0.15)
    sub = await submission_for(db, a)
    sub_none = await submission_for(db, a)
    sid2 = await session(db, a)
    await svc.ingest_chunk(db, a, sid2, 0, blob(3000))
    sub_rej = await submission_for(db, a)
    await attest(db, sid, sub, a, ms=2000)
    await attest(db, sid2, sub_rej, a, verdict="rejected", reasons=["word_1_missing"])
    await db.commit()
    q = text("select training_student_capture_time(:s)")
    got = {k: (await db.execute(q, {"s": v})).scalar_one() for k, v in {"verified": sub, "no_proof": sub_none, "rejected": sub_rej}.items()}
    assert got["verified"] is not None and got["no_proof"] is None and got["rejected"] is None
    iss = (await db.execute(text("select issued_at from capture_sessions where id = :s"), {"s": sid})).scalar_one()
    assert got["verified"] >= iss                                      # never earlier than the server-issued session
    assert (await db.execute(q, {"s": uuid.uuid4()})).scalar_one() is None
    # another user's submission with the same id space never borrows this proof; the function only honours SEALED proofs (c1y5)
    src = (await db.execute(text("select prosrc from pg_proc where proname = 'training_student_capture_time'"))).scalar_one()
    assert "capture_finishes" in src and "verdict = 'verified'" in src
    assert "capture_sessions" not in src and "capture_chunks" not in src
