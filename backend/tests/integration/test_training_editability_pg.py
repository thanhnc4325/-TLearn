"""WP-B1.1 / WP-B1.4: server-side sample immutability (G1) against a REAL scratch PostgreSQL.

The gate `service._lock_editable_sample` protects `save_revision`, `add_annotation` and `reveal_ai_result`:
row lock (FOR UPDATE) + `populate_existing` refresh, THEN authorisation (404), THEN editability (409
`sample_not_editable`), THEN locked-version defence. Covers state x operation, authorisation, stale
sessions, real two-connection concurrency, the locked-version branch and the HTTP contract.

SKIPPED unless TLEARN_SCRATCH_DB_TEST=1 and DATABASE_URL contains 'scratch' (rows are committed and the
append-only triggers forbid deleting them). Never point it at a live database.
Not covered on purpose (other work packages): claim closure on submit (G3), duplicate-submit races in
`_transition` (G3), annotation schema (G2), consent-withdrawal vs edit race (`_withdraw_samples` takes no lock).
"""

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest

import consent_helpers as ch
import test_training_api_pg as base
from conftest import SCRATCH
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_training_api_pg import A, T, api, published_task, rec, wav_bytes

from app.models.enums import TrainingConsentStatus
from app.models.enums import TrainingReviewDecision as Dec
from app.models.enums import TrainingReviewStage
from app.models.enums import TrainingSampleStatus as S
from app.models.enums import TrainingSourceType as Src
from app.models.enums import TrainingTaskType as TT
from app.models.enums import UserRole
from app.models.training_claims import TrainingReviewClaim
from app.models.training_data import TrainingSample, TrainingSampleReview
from app.services.training_data import claims
from app.services.training_data import service as svc
from app.services.training_data.domain import DomainError

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")

SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.5, "fluency": 10.0}
AI = {"overall_score": 75.5, "model": "baseline"}
NOT_EDITABLE = "sample_not_editable"


# ------------------------------------------------------------------------------------------ fixtures


@pytest.fixture(autouse=True)
def _wire(db_engine, tmp_path, monkeypatch):
    base._STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(base.config.get_settings(), "upload_dir", str(tmp_path / "uploads"))


@pytest.fixture
async def db2(db_engine):
    """A SECOND, independent session (own connection) for stale-session and concurrency tests."""
    async with async_sessionmaker(db_engine, expire_on_commit=False)() as session:
        yield session


@pytest.fixture
async def actors(make_user, db_engine):
    from types import SimpleNamespace

    a = SimpleNamespace(
        admin=await make_user(UserRole.ADMIN), ta=await make_user(UserRole.TEACHER), tb=await make_user(UserRole.TEACHER),
        student=await make_user(UserRole.STUDENT))
    yield a
    # Release the claims this test left open (claims cannot be deleted): `test_claims_pg` lists the newest
    # 100 unreleased claims, so leaking them would make that older test fail on a reused scratch DB.
    async with async_sessionmaker(db_engine, expire_on_commit=False)() as cleanup:
        await cleanup.execute(text(
            "UPDATE training_review_claims SET released_at=now(), release_reason='teacher', released_by=teacher_user_id"
            " WHERE released_at IS NULL AND teacher_user_id IN (:a, :b)"), {"a": a.ta.id, "b": a.tb.id})
        await cleanup.commit()


# ------------------------------------------------------------------------------------------- helpers


def _sha() -> str:
    return hashlib.sha256(uuid.uuid4().bytes).hexdigest()


async def mk_sample(db, *, source=Src.TEACHER, task=TT.ASR, owner=None, consent_owner=None, rec_id=None):
    rec_id = rec_id or uuid.uuid4()
    if source == Src.STUDENT:
        # Master 4.2: approved policy first (D9), attested adult, a REAL recording, consent through the guarded path
        admin0 = await ch.make_admin(db)
        p = await ch.ensure_policy(db, admin0)
        await ch.ensure_adult(db, admin0, consent_owner)
        ch.new_submission(db, consent_owner, sid=rec_id)
        await db.commit()
        await svc.record_consent(db, user=consent_owner, submission_id=rec_id, status=TrainingConsentStatus.GRANTED,
                                 policy_version=p.version, policy_text_sha256=p.text_sha256, owner_id=consent_owner.id)
    if source == Src.TEACHER and owner is not None:
        await ch.grant_staff_consent(db, owner)
    sample = await svc.create_sample(
        db, source_type=source, task_type=task, source_record_id=rec_id, owner_user_id=owner.id if owner else None,
        source_group=f"g-{uuid.uuid4().hex[:8]}", language="en", audio_ref=f"uploads/{rec_id}.wav", audio_sha256=_sha(),
        original_transcript="hello there my friend", ai_evaluation=AI, context=None)
    return sample


async def advance(db, sample, teacher, admin, to: str) -> None:
    """Drive a TEACHER-owned ASR sample through the REAL service transitions (no raw status updates)."""
    await svc.save_revision(db, sample_id=sample.id, author=teacher, corrected_transcript="base")
    if to == "pending_teacher_review":
        return
    await svc.teacher_submit(db, sample_id=sample.id, teacher=teacher)
    if to == "pending_admin":
        return
    decision = {"approved": (Dec.APPROVED, None), "rejected": (Dec.REJECTED, "bad audio"),
                "needs_correction": (Dec.NEEDS_CORRECTION, "fix it")}[to]
    await svc.admin_decide(db, sample_id=sample.id, admin=admin, decision=decision[0], reason=decision[1])


OPS = {
    "revision": lambda db, s, a: svc.save_revision(db, sample_id=s.id, author=a, corrected_transcript="late edit"),
    "annotation": lambda db, s, a: svc.add_annotation(db, sample_id=s.id, author=a, kind="note", payload={"text": "x"}),
    "reveal": lambda db, s, a: svc.reveal_ai_result(db, sample_id=s.id, user=a),
}


async def snap(db, sid) -> tuple:
    """(revisions, annotations, reveals, scores, reviews, status) read with plain SQL on this session."""
    r = (await db.execute(text(
        "SELECT (SELECT count(*) FROM training_sample_revisions WHERE sample_id=:i),"
        " (SELECT count(*) FROM training_sample_annotations WHERE sample_id=:i),"
        " (SELECT count(*) FROM training_ai_reveals WHERE sample_id=:i),"
        " (SELECT count(*) FROM training_sample_scores sc JOIN training_sample_revisions rv ON rv.id=sc.revision_id WHERE rv.sample_id=:i),"
        " (SELECT count(*) FROM training_sample_reviews WHERE sample_id=:i),"
        " (SELECT status::text FROM training_samples WHERE id=:i)"), {"i": sid})).one()
    return tuple(r)


async def settle(db) -> None:
    """Roll back (releasing any row lock a refused call left open) and re-load every ORM object the test still
    holds -- rollback expires them, and touching an expired attribute from async code raises MissingGreenlet."""
    await db.rollback()
    for o in list(db.identity_map.values()):
        await db.refresh(o)


async def refused(db, coro, code: str, *objs) -> None:
    """The call must raise DomainError(code). The refusal leaves the transaction (and the row lock) open
    until the session ends, so roll back explicitly and refresh the ORM objects the test keeps using."""
    with pytest.raises(DomainError) as e:
        await coro
    assert e.value.code == code
    await settle(db)


async def student_sample(db, actors, *, claim_by=None):
    s = await mk_sample(db, source=Src.STUDENT, owner=actors.student, consent_owner=actors.student)
    if claim_by is not None:
        await claims.claim_sample(db, teacher=claim_by, sample_id=s.id)
    return s


# ======================================== A. state x operation ========================================


@pytest.mark.parametrize("op", ["revision", "annotation", "reveal"])
async def test_editable_state_allows_each_operation_for_the_owner(db, actors, op) -> None:
    s = await mk_sample(db, owner=actors.ta)
    before = await snap(db, s.id)
    await OPS[op](db, s, actors.ta)
    after = await snap(db, s.id)
    idx = {"revision": 0, "annotation": 1, "reveal": 2}[op]
    assert after[idx] == before[idx] + 1 and after[5] == "pending_teacher_review"


@pytest.mark.parametrize("state", ["pending_admin", "approved", "rejected", "needs_correction"])
@pytest.mark.parametrize("op", ["revision", "annotation", "reveal"])
async def test_non_editable_states_return_sample_not_editable_and_write_nothing(db, actors, state, op) -> None:
    s = await mk_sample(db, owner=actors.ta)
    await advance(db, s, actors.ta, actors.admin, state)
    before = await snap(db, s.id)
    assert before[5] == state
    await refused(db, OPS[op](db, s, actors.ta), NOT_EDITABLE, actors.ta, actors.admin)
    assert await snap(db, s.id) == before  # no revision/annotation/reveal/score/review row, status unchanged


@pytest.mark.parametrize("op", ["revision", "annotation", "reveal"])
async def test_withdrawn_teacher_gets_404_admin_gets_409(db, actors, op) -> None:
    rec_id = uuid.uuid4()
    s = await mk_sample(db, source=Src.STUDENT, owner=actors.student, consent_owner=actors.student, rec_id=rec_id)
    await claims.claim_sample(db, teacher=actors.ta, sample_id=s.id)
    await ch.withdraw_consent(db, actors.student, rec_id)
    assert (await snap(db, s.id))[5] == "withdrawn"
    before = await snap(db, s.id)
    await refused(db, OPS[op](db, s, actors.ta), "not_found", actors.ta, actors.admin)  # authorisation first
    await refused(db, OPS[op](db, s, actors.admin), NOT_EDITABLE, actors.ta, actors.admin)
    assert await snap(db, s.id) == before


async def test_external_sample_pending_admin_is_not_editable_through_the_service(db, actors) -> None:
    s = await mk_sample(db, source=Src.EXTERNAL)
    assert s.status == S.PENDING_ADMIN
    before = await snap(db, s.id)
    await refused(db, OPS["revision"](db, s, actors.admin), NOT_EDITABLE, actors.admin)
    assert await snap(db, s.id) == before


# ============================================ B. authorisation =========================================


@pytest.mark.parametrize("op", ["revision", "annotation", "reveal"])
async def test_student_sample_without_a_claim_is_404(db, actors, op) -> None:
    s = await student_sample(db, actors)
    before = await snap(db, s.id)
    await refused(db, OPS[op](db, s, actors.ta), "not_found", actors.ta)
    assert await snap(db, s.id) == before


@pytest.mark.parametrize("op", ["revision", "annotation", "reveal"])
async def test_valid_claim_allows_and_other_teacher_is_404(db, actors, op) -> None:
    s = await student_sample(db, actors, claim_by=actors.ta)
    await refused(db, OPS[op](db, s, actors.tb), "not_found", actors.ta, actors.tb)  # not the claimant
    before = await snap(db, s.id)
    await OPS[op](db, s, actors.ta)  # the claimant (SPEAKING task is ASR here: no blind-scoring precondition)
    after = await snap(db, s.id)
    assert after != before


@pytest.mark.parametrize("op", ["revision", "annotation", "reveal"])
async def test_released_claim_is_404(db, actors, op) -> None:
    s = await student_sample(db, actors, claim_by=actors.ta)
    await claims.release_claim(db, user=actors.ta, sample_id=s.id)
    before = await snap(db, s.id)
    await refused(db, OPS[op](db, s, actors.ta), "not_found", actors.ta)
    assert await snap(db, s.id) == before


@pytest.mark.parametrize("op", ["revision", "annotation", "reveal"])
async def test_expired_claim_is_404(db, actors, op) -> None:
    s = await student_sample(db, actors)
    now = datetime.now(UTC)
    db.add(TrainingReviewClaim(sample_id=s.id, teacher_user_id=actors.ta.id,
                               claimed_at=now - timedelta(hours=49), expires_at=now - timedelta(hours=1)))
    await db.commit()  # an already-expired, never-released claim (what the 48 h TTL leaves behind)
    before = await snap(db, s.id)
    await refused(db, OPS[op](db, s, actors.ta), "not_found", actors.ta)
    assert await snap(db, s.id) == before


@pytest.mark.parametrize("state", ["pending_teacher_review", "approved"])
async def test_non_owner_of_a_teacher_sample_is_404_never_409(db, actors, state) -> None:
    s = await mk_sample(db, owner=actors.ta)
    await advance(db, s, actors.ta, actors.admin, state)
    before = await snap(db, s.id)
    for op in OPS:
        await refused(db, OPS[op](db, s, actors.tb), "not_found", actors.ta, actors.tb, actors.admin)
    assert await snap(db, s.id) == before


async def test_unknown_sample_is_404_and_wrong_role_is_forbidden(db, actors) -> None:
    await refused(db, svc.save_revision(db, sample_id=uuid.uuid4(), author=actors.ta, corrected_transcript="x"), "not_found", actors.ta)
    s = await mk_sample(db, owner=actors.ta)
    for op in OPS:
        await refused(db, OPS[op](db, s, actors.student), "forbidden", actors.student)


async def test_admin_keeps_the_existing_service_access_in_the_editable_state(db, actors) -> None:
    s = await mk_sample(db, owner=actors.ta)
    await svc.save_revision(db, sample_id=s.id, author=actors.admin, corrected_transcript="admin fix")
    assert (await snap(db, s.id))[0] == 1


# =========================================== C. stale session =========================================


async def test_stale_cached_status_is_refreshed_after_the_lock(db, db2, actors) -> None:
    s = await mk_sample(db, owner=actors.ta)
    await svc.save_revision(db, sample_id=s.id, author=actors.ta, corrected_transcript="base")
    cached = await db.get(TrainingSample, s.id)
    assert cached.status == S.PENDING_TEACHER_REVIEW  # session A caches the editable status
    await svc.teacher_submit(db2, sample_id=s.id, teacher=actors.ta)  # session B commits pending_admin
    assert cached.status == S.PENDING_TEACHER_REVIEW  # ...and A's identity map is now stale
    await refused(db, OPS["revision"](db, s, actors.ta), NOT_EDITABLE, actors.ta)
    assert (await snap(db2, s.id))[0] == 1
    assert cached.status == S.PENDING_ADMIN  # populate_existing refreshed the cached instance


async def test_stale_status_after_admin_approval_is_refused(db, db2, actors) -> None:
    s = await mk_sample(db, owner=actors.ta)
    await svc.save_revision(db, sample_id=s.id, author=actors.ta, corrected_transcript="base")
    await svc.teacher_submit(db, sample_id=s.id, teacher=actors.ta)
    cached = await db.get(TrainingSample, s.id)
    await svc.admin_decide(db2, sample_id=s.id, admin=actors.admin, decision=Dec.APPROVED)
    assert cached.status == S.PENDING_ADMIN
    await refused(db, OPS["annotation"](db, s, actors.ta), NOT_EDITABLE, actors.ta)
    assert (await snap(db2, s.id))[1] == 0 and cached.status == S.APPROVED


async def test_stale_session_after_withdrawal_is_404_for_the_teacher(db, db2, actors) -> None:
    rec_id = uuid.uuid4()
    s = await mk_sample(db, source=Src.STUDENT, owner=actors.student, consent_owner=actors.student, rec_id=rec_id)
    await claims.claim_sample(db, teacher=actors.ta, sample_id=s.id)
    cached = await db.get(TrainingSample, s.id)
    await ch.withdraw_consent(db2, actors.student, rec_id)
    assert cached.status == S.PENDING_TEACHER_REVIEW
    await refused(db, OPS["revision"](db, s, actors.ta), "not_found", actors.ta)
    assert (await snap(db2, s.id))[0] == 0


# ============================================ D. concurrency ==========================================


async def _hold_submit(db2, sample_id, teacher) -> TrainingSample:
    """Session 2 does what `_transition` does mid-flight and keeps the transaction open: lock the row,
    insert the SUBMITTED review row, flip the status -- WITHOUT committing."""
    row = await db2.scalar(select(TrainingSample).where(TrainingSample.id == sample_id).with_for_update())
    db2.add(TrainingSampleReview(sample_id=sample_id, stage=TrainingReviewStage.TEACHER,
                                 decision=Dec.SUBMITTED, reviewer_user_id=teacher.id, reason=None))
    await db2.flush()
    row.status = S.PENDING_ADMIN
    await db2.flush()
    return row


@pytest.mark.parametrize("op", ["revision", "annotation", "reveal"])
async def test_edit_blocks_on_a_submit_holding_the_row_lock_then_is_refused(db, db2, actors, op) -> None:
    s = await mk_sample(db, owner=actors.ta)
    await svc.save_revision(db, sample_id=s.id, author=actors.ta, corrected_transcript="base")
    assert s.status == S.PENDING_TEACHER_REVIEW  # session `db` has the editable status cached
    await _hold_submit(db2, s.id, actors.ta)
    task = asyncio.create_task(OPS[op](db, s, actors.ta))
    await asyncio.sleep(1.0)
    assert not task.done(), "the edit must WAIT for the row lock, not proceed on stale state"
    await db2.commit()
    with pytest.raises(DomainError) as e:
        await task
    assert e.value.code == NOT_EDITABLE
    await settle(db)
    assert await snap(db2, s.id) == (1, 0, 0, 0, 1, "pending_admin")


async def test_annotation_blocks_on_an_admin_approval_holding_the_lock_then_is_refused(db, db2, actors) -> None:
    s = await mk_sample(db, owner=actors.ta)
    await advance(db, s, actors.ta, actors.admin, "pending_admin")
    row = await db2.scalar(select(TrainingSample).where(TrainingSample.id == s.id).with_for_update())
    db2.add(TrainingSampleReview(sample_id=s.id, stage=TrainingReviewStage.ADMIN, decision=Dec.APPROVED,
                                 reviewer_user_id=actors.admin.id, reason=None))
    await db2.flush()
    row.status = S.APPROVED
    await db2.flush()
    task = asyncio.create_task(OPS["annotation"](db, s, actors.ta))
    await asyncio.sleep(1.0)
    assert not task.done()
    await db2.commit()
    with pytest.raises(DomainError) as e:
        await task
    assert e.value.code == NOT_EDITABLE
    await settle(db)
    assert (await snap(db2, s.id))[1] == 0  # no annotation after the approval


async def test_edit_blocks_on_a_withdrawal_holding_the_lock_then_is_404(db, db2, actors) -> None:
    s = await student_sample(db, actors, claim_by=actors.ta)
    row = await db2.scalar(select(TrainingSample).where(TrainingSample.id == s.id).with_for_update())
    row.status = S.WITHDRAWN
    await db2.flush()
    task = asyncio.create_task(OPS["revision"](db, s, actors.ta))
    await asyncio.sleep(1.0)
    assert not task.done()
    await db2.commit()
    with pytest.raises(DomainError) as e:
        await task
    assert e.value.code == "not_found"
    await settle(db)
    assert (await snap(db2, s.id))[0] == 0


async def test_two_concurrent_revisions_serialise_with_consecutive_numbers(db, db2, actors) -> None:
    for _ in range(4):
        s = await mk_sample(db, owner=actors.ta)
        r1, r2 = await asyncio.gather(
            svc.save_revision(db, sample_id=s.id, author=actors.ta, corrected_transcript="one"),
            svc.save_revision(db2, sample_id=s.id, author=actors.ta, corrected_transcript="two"))
        assert sorted([r1.revision_no, r2.revision_no]) == [1, 2]


async def test_real_submit_racing_a_real_edit_never_leaves_an_edit_after_the_submit(db, db2, actors) -> None:
    """Non-deterministic interleaving, repeated: whichever wins, the invariant holds."""
    for _ in range(8):
        s = await mk_sample(db, owner=actors.ta)
        await svc.save_revision(db, sample_id=s.id, author=actors.ta, corrected_transcript="base")
        edit, submit = await asyncio.gather(
            OPS["annotation"](db, s, actors.ta), svc.teacher_submit(db2, sample_id=s.id, teacher=actors.ta),
            return_exceptions=True)
        assert not isinstance(submit, Exception), submit
        if isinstance(edit, Exception):
            assert isinstance(edit, DomainError) and edit.code == NOT_EDITABLE
            await settle(db)
        n_ann, n_rev, n_reviews = (await snap(db2, s.id))[1], (await snap(db2, s.id))[0], (await snap(db2, s.id))[4]
        # outcome is all-or-nothing: the edit either committed before the submit or was refused (no partial state)
        assert n_ann == (0 if isinstance(edit, Exception) else 1)
        assert n_rev == 1 and n_reviews == 1
        assert (await snap(db2, s.id))[5] == "pending_admin"


# ========================================= E. locked dataset version ===================================


async def test_in_locked_version_helper_and_label_hash_survive_refused_edits(db, actors) -> None:
    ds = await svc.create_dataset(db, admin=actors.admin, name=f"wpb11-{uuid.uuid4().hex[:6]}", task_type=TT.ASR)
    v1 = await svc.create_version(db, admin=actors.admin, dataset_id=ds.id)
    s = await mk_sample(db, source=Src.EXTERNAL)   # Master 4.2: teacher recordings cannot be dataset members (D9 blocked); an external sample is approved by the Admin only
    await svc.admin_decide(db, sample_id=s.id, admin=actors.admin, decision=Dec.APPROVED)
    await svc.add_member(db, admin=actors.admin, version_id=v1.id, sample_id=s.id)
    assert await svc._in_locked_version(db, s.id) is False  # member of a DRAFT version only
    locked = await svc.lock_version(db, admin=actors.admin, version_id=v1.id, seed=1, ratios={"train": 1.0})
    assert await svc._in_locked_version(db, s.id) is True
    other = await mk_sample(db, owner=actors.ta)
    assert await svc._in_locked_version(db, other.id) is False
    hash_before, snap_before = locked.content_sha256, await svc._label_snapshot(db, s)
    before = await snap(db, s.id)
    # Master 4.2: a TEACHER sample can no longer be a member of a locked version (D9 is blocked), so the refusal of teacher edits on a locked member is unreachable through the real
    # state machine; it stays covered by test_gate_rejects_an_editable_looking_sample_that_is_in_a_locked_version (wire test). The hash/snapshot invariants are kept here.
    assert await snap(db, s.id) == before
    assert (await db.scalar(text("SELECT content_sha256 FROM training_dataset_versions WHERE id=:v"), {"v": v1.id})) == hash_before
    assert await svc._label_snapshot(db, s) == snap_before


async def test_gate_rejects_an_editable_looking_sample_that_is_in_a_locked_version(db, actors, monkeypatch) -> None:
    """The branch is unreachable through the real state machine today (member => approved), so wire-test it."""
    async def _locked(_db, _sid) -> bool:
        return True

    s = await mk_sample(db, owner=actors.ta)
    monkeypatch.setattr(svc, "_in_locked_version", _locked)
    before = await snap(db, s.id)
    for op in OPS:
        await refused(db, OPS[op](db, s, actors.ta), NOT_EDITABLE, actors.ta)
    assert await snap(db, s.id) == before


# ========================================= F. HTTP contract (routes) ===================================


async def test_routes_return_409_for_non_editable_and_404_for_non_owner(db, make_user, tmp_path) -> None:
    admin, t1, t2, st = (await make_user(UserRole.ADMIN), await make_user(UserRole.TEACHER),
                         await make_user(UserRole.TEACHER), await make_user(UserRole.STUDENT))
    await ch.grant_staff_consent(db, t1)   # Master 4.2 (D10): a teacher-task recording needs the teacher's own staff consent
    async with api(admin) as ad, api(t1) as c1, api(t2) as c2, api(st) as cs, api() as anon:
        tid = await published_task(ad, [t1], requiredRecordings=1)
        sid = (await rec(c1, tid, wav_bytes(tmp_path))).json()["sample_id"]
        paths = {"revisions": {"correctedTranscript": "x", "scores": SCORES, "independent": True},
                 "annotations": {"kind": "note", "payload": {"text": "x"}}, "reveal-ai": None}

        async def post(client, path):
            return await client.post(f"{T}/samples/{sid}/{path}", json=paths[path]) if paths[path] is not None \
                else await client.post(f"{T}/samples/{sid}/{path}")

        # editable: owner succeeds, contract unchanged (201 / 201 / 200)
        assert (await post(c1, "revisions")).status_code == 201
        assert (await post(c1, "annotations")).status_code == 201
        assert (await post(c1, "reveal-ai")).status_code == 200
        # after the reveal the route itself refuses an *independent* revision (older 409); use a plain one from here on
        paths["revisions"] = {"correctedTranscript": "x"}
        # authentication / role / ownership are NOT turned into 409
        for path in paths:
            assert (await post(anon, path)).status_code in (401, 403)
            assert (await post(cs, path)).status_code == 403
            assert (await post(ad, path)).status_code == 403
            assert (await post(c2, path)).status_code == 404
        assert (await c1.post(f"{T}/samples/{sid}/submit")).status_code == 200
        before = (await ad.get(f"{A}/samples/{sid}")).json()
        for state in ("pending_admin", "approved"):
            for path in paths:
                r = await post(c1, path)
                assert r.status_code == 409, (state, path, r.text)
                # the bare test app has no global handler (production wraps this as {"message": detail, "code": "http_error"})
                assert r.json()["detail"].startswith(NOT_EDITABLE)
                assert (await post(c2, path)).status_code == 404  # non-owner never learns the state
            if state == "pending_admin":
                assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "test approval"})).status_code == 200
        after = (await ad.get(f"{A}/samples/{sid}")).json()
        assert len(after["revisions"]) == len(before["revisions"]) == 1
        assert after["status"] == "approved"
