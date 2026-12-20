"""Stage 3.1 / task A: the teacher CLAIM model (D-S1) on a scratch PostgreSQL.

Covers atomic claiming under real concurrency (separate connections), expiry and reclaim, manual
release by teacher/Admin, access only for the current claimant (audio included), ID guessing, the
anonymous pre-claim queue and the append-only claim/review audit. Synthetic data only.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

import consent_helpers as ch
import gold_helpers as gh
from conftest import SCRATCH
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.exc import DBAPIError

import test_training_api_pg as base
from test_training_api_pg import A, S, T, api, submission
from app.models.enums import UserRole
from app.models.training_claims import TrainingReviewClaim
from app.services.training_data import claims, consent_policy
from app.services.training_data.domain import DomainError

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")


@pytest.fixture(autouse=True)
def _wire(db_engine, tmp_path, monkeypatch):
    base._STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)
    s = base.config.get_settings()
    monkeypatch.setattr(s, "upload_dir", str(tmp_path / "uploads"))
    return s


@pytest.fixture
async def world(db, make_user):
    w = SimpleNamespace(
        admin=await make_user(UserRole.ADMIN), student=await make_user(UserRole.STUDENT),
        teachers=[await make_user(UserRole.TEACHER) for _ in range(6)])
    await ch.ensure_policy(db, w.admin)               # Master 4.2: an approved policy and an attested adult BEFORE any recording exists
    await ch.ensure_adult(db, w.admin, w.student)
    return w


async def consented_sample(db, student) -> str:
    sub = submission(db, student)
    await db.commit()
    async with api(student) as s:
        r = await s.put(f"{S}/{sub.id}/training-consent", json=await ch.consent_json(db))
        assert r.status_code == 200, r.text
    return (await db.execute(text("SELECT id::text FROM training_samples WHERE source_record_id=:i"), {"i": sub.id})).scalar()


async def events(db, sid) -> list[tuple]:
    db.expire_all()
    return [tuple(r) for r in (await db.execute(text(
        "SELECT event, reason FROM training_claim_events WHERE sample_id=:s ORDER BY created_at, id"), {"s": sid})).all()]


async def try_claim(factory, teacher, sid):
    async with factory() as session:
        try:
            await claims.claim_sample(session, teacher=teacher, sample_id=uuid.UUID(sid))
            return "ok"
        except DomainError as e:
            return e.code
        except DBAPIError:
            await session.rollback()
            return "db_conflict"


async def test_concurrent_claims_exactly_one_winner(db, world, db_engine) -> None:
    sid = await consented_sample(db, world.student)
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    results = await asyncio.gather(*[try_claim(factory, t, sid) for t in world.teachers])
    assert results.count("ok") == 1, results
    assert all(r in {"ok", "already_claimed", "db_conflict"} for r in results), results
    n = (await db.execute(text("SELECT count(*) FROM training_review_claims WHERE sample_id=:s AND released_at IS NULL"), {"s": sid})).scalar()
    assert n == 1
    assert await events(db, sid) == [("claimed", None)]


async def test_the_database_alone_refuses_a_second_active_claim(db, world) -> None:
    """Even a code path that skipped the service's row lock cannot create two live claims."""
    sid = await consented_sample(db, world.student)
    db.add(TrainingReviewClaim(sample_id=uuid.UUID(sid), teacher_user_id=world.teachers[0].id))
    await db.commit()
    db.add(TrainingReviewClaim(sample_id=uuid.UUID(sid), teacher_user_id=world.teachers[1].id))
    with pytest.raises(DBAPIError):
        await db.commit()
    await db.rollback()


async def test_expired_claim_grants_nothing_and_can_be_reclaimed(db, world) -> None:
    sid = await consented_sample(db, world.student)
    t1, t2 = world.teachers[:2]
    past = datetime.now(UTC) - timedelta(days=3)
    # an abandoned claim, as it would look three days later (inserted directly: time cannot be faked otherwise)
    db.add(TrainingReviewClaim(sample_id=uuid.UUID(sid), teacher_user_id=t1.id, claimed_at=past, expires_at=past + timedelta(hours=48)))
    await db.commit()
    async with api(t1) as c1, api(t2) as c2, api(world.admin) as ad:
        assert (await c1.get(f"{T}/samples/{sid}")).status_code == 404  # the stale claimant lost access
        assert (await c1.get(f"{T}/samples/{sid}/audio")).status_code == 404
        assert sid not in {c["sample_id"] for c in (await c1.get(f"{T}/claims")).json()}
        assert sid in {e["sample_id"] for e in (await c2.get(f"{T}/student-queue?limit=100")).json()}  # back in the queue
        assert any(x["sample_id"] == sid and x["expired"] for x in (await ad.get(f"{A}/claims?limit=500")).json())      # the list is newest-first and capped: a long-lived scratch DB holds many open claims
        assert (await c2.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        assert (await c1.get(f"{T}/samples/{sid}")).status_code == 404 and (await c2.get(f"{T}/samples/{sid}")).status_code == 200
        assert (await c2.get(f"{T}/samples/{sid}/audio")).status_code == 200
        ev = (await ad.get(f"{A}/samples/{sid}/claim-events")).json()
    assert [(e["event"], e["reason"]) for e in ev] == [("claimed", None), ("expired", "expired"), ("claimed", None)]
    assert ev[1]["teacher_user_id"] == str(t1.id)


async def test_manual_release_reclaim_and_admin_release_are_audited(db, world) -> None:
    sid = await consented_sample(db, world.student)
    t1, t2, t3 = world.teachers[:3]
    async with api(t1) as c1, api(t2) as c2, api(t3) as c3, api(world.admin) as ad:
        assert (await c1.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        assert (await c2.post(f"{T}/samples/{sid}/release")).status_code == 404  # not the claimant
        assert (await c3.post(f"{T}/student-queue/{sid}/claim")).status_code == 409
        assert (await c1.post(f"{T}/samples/{sid}/release")).status_code == 200  # teacher abandons
        assert (await c2.post(f"{T}/student-queue/{sid}/claim")).status_code == 201  # reclaim by another
        assert (await c1.get(f"{T}/samples/{sid}/audio")).status_code == 404
        assert (await ad.post(f"{A}/samples/{sid}/release-claim")).status_code == 200  # Admin force-release
        assert (await c2.get(f"{T}/samples/{sid}/audio")).status_code == 404
        assert (await ad.post(f"{A}/samples/{sid}/release-claim")).status_code == 404  # nothing left to release
    assert await events(db, sid) == [("claimed", None), ("released", "teacher"), ("claimed", None), ("released", "admin")]


async def test_release_rules_hold_in_the_database_itself(db, world) -> None:
    sid = await consented_sample(db, world.student)
    t1, t2 = world.teachers[:2]
    t1id, t2id = t1.id, t2.id
    claim = await claims.claim_sample(db, teacher=t1, sample_id=uuid.UUID(sid))
    cid = claim.id
    now = datetime.now(UTC)

    async def raw(sql, **p):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), p)
            await db.commit()
        await db.rollback()

    base_upd = "UPDATE training_review_claims SET released_at=:now, release_reason=:r, released_by=:u WHERE id=:id"
    await raw(base_upd, now=now, r="expired", u=t1id, id=cid)  # cannot be "expired" before it expires
    await raw(base_upd, now=now, r="admin", u=t1id, id=cid)  # a teacher is not an admin
    await raw(base_upd, now=now, r="teacher", u=t2id, id=cid)  # only the claimant releases as teacher
    await raw(base_upd, now=now, r="teacher", u=None, id=cid)  # who released must be recorded
    await raw("UPDATE training_review_claims SET released_at=:now WHERE id=:id", now=now, id=cid)  # reason required
    await raw("UPDATE training_review_claims SET expires_at = expires_at + interval '1 day' WHERE id=:id", id=cid)  # no self-extension
    await raw("UPDATE training_review_claims SET teacher_user_id=:u WHERE id=:id", u=t2id, id=cid)  # no hand-over
    await raw("DELETE FROM training_review_claims WHERE id=:id", id=cid)
    await db.refresh(t1)  # a rollback expires loaded rows
    await claims.release_claim(db, user=t1, sample_id=uuid.UUID(sid))
    await raw(base_upd, now=now, r="teacher", u=t1id, id=cid)  # released once only
    await raw("UPDATE training_review_claims SET released_at=NULL, release_reason=NULL WHERE id=:id", id=cid)  # no re-opening


async def test_claim_event_log_is_append_only(db, world) -> None:
    sid = await consented_sample(db, world.student)
    await claims.claim_sample(db, teacher=world.teachers[0], sample_id=uuid.UUID(sid))
    for sql in ("UPDATE training_claim_events SET event='released'", "DELETE FROM training_claim_events"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql))
            await db.commit()
        await db.rollback()
    assert len(await events(db, sid)) == 1


async def test_pre_claim_queue_is_anonymous_and_ids_cannot_be_guessed(db, world) -> None:
    sid = await consented_sample(db, world.student)
    t1, t2 = world.teachers[:2]
    async with api(t1) as c1, api(t2) as c2, api(world.student) as st, api() as anon:
        q = await c1.get(f"{T}/student-queue?limit=100")
        entry = next(e for e in q.json() if e["sample_id"] == sid)
        assert {"sample_id", "task", "language", "created_at", "capture_status", "speaker_verification"} <= set(entry)   # the contract keys the Teacher UI needs
        assert not [k for k in entry if any(b in k for b in ("audio", "transcript", "evaluation", "score", "owner", "user", "email", "name"))]   # metadata only: no content, no identity (additive neutral keys are allowed)
        assert str(world.student.id) not in q.text and world.student.email not in q.text
        for path in (f"{T}/samples/{sid}", f"{T}/samples/{sid}/audio"):  # visible in queue != readable
            assert (await c1.get(path)).status_code == 404
        for _ in range(5):  # guessed ids answer exactly like real-but-forbidden ones
            g = uuid.uuid4()
            assert (await c1.get(f"{T}/samples/{g}")).status_code == 404
            assert (await c1.get(f"{T}/samples/{g}/audio")).status_code == 404
            assert (await c1.post(f"{T}/student-queue/{g}/claim")).status_code == 404
        assert (await c1.get(f"{T}/samples/{sid}")).text == (await c1.get(f"{T}/samples/{uuid.uuid4()}")).text
        await c1.post(f"{T}/student-queue/{sid}/claim")
        assert (await c2.get(f"{T}/samples/{sid}/audio")).status_code == 404  # another teacher
        assert (await st.get(f"{T}/samples/{sid}/audio")).status_code == 403  # a student on a teacher route
        assert (await st.get(f"{A}/samples/{sid}/audio")).status_code == 403
        assert (await c2.get(f"{A}/samples/{sid}/audio")).status_code == 403  # a teacher on the admin route
        assert (await anon.get(f"{T}/samples/{sid}/audio")).status_code in (401, 403)
        assert (await c1.get(f"{T}/samples/{sid}/audio")).status_code == 200
        assert str(world.student.id) not in (await c1.get(f"{T}/samples/{sid}")).text


async def test_review_and_decision_history_is_append_only(db, world) -> None:
    sid = await consented_sample(db, world.student)
    t1 = world.teachers[0]
    scores = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.5, "fluency": 10.0}
    async with api(t1) as c1, api(world.admin) as ad:
        await c1.post(f"{T}/student-queue/{sid}/claim")
        await c1.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "hello this is my answer", "scores": scores, "independent": True})
        assert (await c1.post(f"{T}/samples/{sid}/submit")).status_code == 200
        await gh.ensure_gold_criteria(db, world.admin)                           # Round 14 (decision B): a second, different Teacher
        async with api(world.teachers[1]) as c2:
            assert (await gh.second_review_http(c2, T, sid, transcript="hello this is my answer"))["status"] == "pending_admin"
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "needs_correction", "reason": "fix"})).status_code == 200
        assert (await c1.post(f"{T}/samples/{sid}/resume")).status_code == 200           # a reviewer reopens it: a NEW review round starts
        assert (await c1.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        assert (await c1.post(f"{T}/samples/{sid}/submit")).status_code == 200
        async with api(world.teachers[1]) as c2:
            assert (await gh.second_review_http(c2, T, sid, transcript="hello this is my answer"))["status"] == "pending_admin"
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "test approval"})).status_code == 200
    n = (await db.execute(text("SELECT count(*) FROM training_sample_reviews WHERE sample_id=:s"), {"s": sid})).scalar()
    assert n >= 3
    for tbl in ("training_sample_reviews", "training_sample_revisions", "training_consents"):
        for sql in (f"UPDATE {tbl} SET id=id", f"DELETE FROM {tbl}"):
            with pytest.raises(DBAPIError):
                await db.execute(text(sql))
                await db.commit()
            await db.rollback()


async def test_active_claim_limit_ignores_finished_samples(db, world) -> None:
    """A teacher who submitted their reviews is not locked out by stale claims."""
    t = world.teachers[0]
    sids = [await consented_sample(db, world.student) for _ in range(claims.MAX_ACTIVE_CLAIMS_PER_TEACHER + 1)]
    for sid in sids[: claims.MAX_ACTIVE_CLAIMS_PER_TEACHER]:
        await claims.claim_sample(db, teacher=t, sample_id=uuid.UUID(sid))
    with pytest.raises(DomainError) as e:
        await claims.claim_sample(db, teacher=t, sample_id=uuid.UUID(sids[-1]))
    assert e.value.code == "claim_limit"
    scores = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.5, "fluency": 10.0}
    async with api(t) as c:
        await c.post(f"{T}/samples/{sids[0]}/revisions", json={"correctedTranscript": "hello this is my answer", "scores": scores, "independent": True})
        assert (await c.post(f"{T}/samples/{sids[0]}/submit")).status_code == 200
    await claims.claim_sample(db, teacher=t, sample_id=uuid.UUID(sids[-1]))  # the submitted one no longer counts
