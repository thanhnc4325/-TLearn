"""Master 4.2 - final pre-deployment review fixes (P1, P2, P3) on a REAL PostgreSQL (scratch only, synthetic data, real triggers).

P1  training_consents_guard: source type, existence and OWNERSHIP are checked before ANY status, so nobody can withdraw or decline on behalf of the owner,
    while the owner's own withdrawal is never blocked.
P2  D6 (owner confirmed 2026-11-15: Student AND Teacher/staff): staff consent needs the latest adult attestation to be `adult` (service AND trigger).
P3  D9 for teacher recordings is BLOCKED (owner decision): no trustworthy capture timestamp exists, so teacher recordings are excluded from training (service AND trigger) - NOT a D9 compliance test.
Adult eligibility is re-checked for Student and Staff at every use (owner decision)."""

import asyncio
import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

import consent_helpers as ch
from app.models.enums import TrainingConsentStatus as CS
from app.models.enums import TrainingSourceType as Src
from app.models.enums import TrainingTaskType as T
from app.models.enums import UserRole
from app.services.training_data import policy_service as pol
from app.services.training_data import service as svc
from app.services.training_data import staff_consent_service as staff
from app.services.training_data.domain import DomainError
from test_training_data_pg import db, mk_sample, mk_user, review_and_approve  # noqa: F401  (db is a fixture)

pytestmark = pytest.mark.skipif(os.environ.get("TLEARN_SCRATCH_DB_TEST") != "1", reason="scratch-DB test")

INSERT_CONSENT = text(
    "INSERT INTO training_consents (user_id, source_record_type, source_record_id, status, policy_version, policy_text_sha256) "
    "VALUES (:u, :t, :r, CAST(:s AS training_consent_status), :v, :h)")


async def raw_consent(db, *, user_id, rid, status, policy, rtype="speaking_submission") -> None:
    """A direct SQL write on a THROW-AWAY session (what a bug or a misused application credential could do), bypassing every service check."""
    async with async_sessionmaker(db.bind, expire_on_commit=False)() as s2:
        await s2.execute(INSERT_CONSENT, {"u": user_id, "t": rtype, "r": rid, "s": status, "v": policy.version, "h": policy.text_sha256})
        await s2.commit()


async def refused(db, **kw) -> str:
    with pytest.raises(DBAPIError) as e:
        await raw_consent(db, **kw)
    return str(e.value)


async def consent_rows(db, rid) -> int:
    return (await db.execute(text("SELECT count(*) FROM training_consents WHERE source_record_id=:r"), {"r": rid})).scalar()


# ============================================================================================== P1

async def test_p1_nobody_can_withdraw_or_decline_for_the_owner_but_the_owner_always_can(db) -> None:
    admin = await ch.make_admin(db)
    owner, other = await mk_user(db, UserRole.STUDENT), await mk_user(db, UserRole.STUDENT)
    p = await ch.ensure_policy(db, admin)
    await ch.ensure_adult(db, admin, owner)
    await ch.ensure_adult(db, admin, other)
    granted_sub, undecided_sub, third_sub = (ch.new_submission(db, owner) for _ in range(3))
    await db.commit()
    await svc.record_consent(db, user=owner, submission_id=granted_sub.id, status=CS.GRANTED, policy_version=p.version, policy_text_sha256=p.text_sha256, owner_id=owner.id)
    assert await svc.effective_consent_granted(db, granted_sub.id) is True
    before = await consent_rows(db, granted_sub.id)

    # (a) another user cannot WITHDRAW the owner's consent (the old trigger returned before checking anything for `withdrawn`)
    msg = await refused(db, user_id=other.id, rid=granted_sub.id, status="withdrawn", policy=p)
    assert "only the owner" in msg
    assert await svc.effective_consent_granted(db, granted_sub.id) is True and await consent_rows(db, granted_sub.id) == before
    # (b) another user cannot DECLINE for the owner (nothing decided yet)
    assert "only the owner" in await refused(db, user_id=other.id, rid=undecided_sub.id, status="declined", policy=p)
    assert await consent_rows(db, undecided_sub.id) == 0
    # (c) nor grant (unchanged behaviour)
    assert "only the owner" in await refused(db, user_id=other.id, rid=undecided_sub.id, status="granted", policy=p)
    # (d) the record must EXIST: a random id cannot be withdrawn or declined by anybody
    ghost = uuid.uuid4()
    assert "does not exist" in await refused(db, user_id=owner.id, rid=ghost, status="withdrawn", policy=p)
    assert "does not exist" in await refused(db, user_id=owner.id, rid=ghost, status="declined", policy=p)
    # (e) the source type must be the supported one, for every status
    for st in ("withdrawn", "declined", "granted"):
        assert "unsupported consent source type" in await refused(db, user_id=owner.id, rid=granted_sub.id, status=st, policy=p, rtype="chat_session")
    assert await consent_rows(db, ghost) == 0

    # (f) the OWNER's own decline and withdrawal still work (direct SQL, no service involved)
    await raw_consent(db, user_id=owner.id, rid=undecided_sub.id, status="declined", policy=p)
    await raw_consent(db, user_id=owner.id, rid=granted_sub.id, status="withdrawn", policy=p)
    assert await svc.effective_consent_granted(db, granted_sub.id) is False

    # (g) ... even when the policy was revoked and the account is no longer an adult: withdrawal is never blocked for the owner
    await svc.record_consent(db, user=owner, submission_id=third_sub.id, status=CS.GRANTED, policy_version=p.version, policy_text_sha256=p.text_sha256, owner_id=owner.id)
    await pol.revoke(db, admin=admin, audience="student", version=p.version, reason="p1 test")
    await pol.attest_adult(db, admin=admin, user_id=owner.id, status="minor", basis="test")
    await raw_consent(db, user_id=owner.id, rid=third_sub.id, status="withdrawn", policy=p)
    assert await svc.effective_consent_granted(db, third_sub.id) is False


# ============================================================================================== P2

async def test_p2_staff_consent_needs_an_adult_attestation_in_the_service_and_in_the_database(db) -> None:
    admin = await ch.make_admin(db)
    sp = await ch.ensure_policy(db, admin, "staff")
    none_t, minor_t, unknown_t, adult_t = [await mk_user(db, UserRole.TEACHER) for _ in range(4)]
    await pol.attest_adult(db, admin=admin, user_id=minor_t.id, status="minor", basis="test")
    await pol.attest_adult(db, admin=admin, user_id=unknown_t.id, status="unknown", basis="test")
    await pol.attest_adult(db, admin=admin, user_id=adult_t.id, status="adult", method="synthetic_test_only", evidence_ref="SCRATCH-TEST", basis="test")

    for t in (none_t, minor_t, unknown_t):                                                          # service
        with pytest.raises(DomainError) as e:
            await staff.grant(db, user=t, acknowledged=True, policy_version=sp.version, policy_sha256=sp.text_sha256)
        assert e.value.code == "adult_not_verified"
        assert (await staff.status(db, user=t))["eligible"] is False
        with pytest.raises(DomainError) as e2:
            await staff.require_effective(db, t)
        assert e2.value.code == "adult_not_verified"
    for t in (none_t, minor_t, unknown_t):                                                          # direct SQL (the trigger)
        async with async_sessionmaker(db.bind, expire_on_commit=False)() as s2:
            with pytest.raises(DBAPIError) as e3:
                await s2.execute(text("INSERT INTO training_staff_consents (user_id, status, policy_version, policy_text_sha256) VALUES (:u,'granted',:v,:h)"),
                                 {"u": t.id, "v": sp.version, "h": sp.text_sha256})
            assert "not verified as an adult" in str(e3.value)
        assert await pol.staff_consent_effective(db, t.id) is False

    st = await staff.grant(db, user=adult_t, acknowledged=True, policy_version=sp.version, policy_sha256=sp.text_sha256)    # the adult may
    assert st["consent_effective"] is True and st["eligible"] is True
    await staff.require_effective(db, adult_t)

    # a LATER attestation that the account is not an adult ends the effectiveness at once (single SQL function used by every guard)
    await pol.attest_adult(db, admin=admin, user_id=adult_t.id, status="minor", basis="corrected")
    assert await pol.staff_consent_effective(db, adult_t.id) is False
    with pytest.raises(DomainError):
        await staff.require_effective(db, adult_t)
    # withdrawal is never blocked, whatever the attestation says
    async with async_sessionmaker(db.bind, expire_on_commit=False)() as s2:
        await s2.execute(text("INSERT INTO training_staff_consents (user_id, status, policy_version, policy_text_sha256) VALUES (:u,'withdrawn',:v,:h)"),
                         {"u": adult_t.id, "v": sp.version, "h": sp.text_sha256})
        await s2.commit()
    # attestation is available for teachers (D6 "accounts") but still not for an Admin account
    with pytest.raises(DomainError) as e4:
        await pol.attest_adult(db, admin=admin, user_id=admin.id, status="adult", method="synthetic_test_only", evidence_ref="SCRATCH-TEST", basis="test")
    assert e4.value.code == "not_found"


async def test_p2_a_teacher_sample_is_refused_by_the_database_without_an_adult_teacher(db) -> None:
    """The sample trigger must refuse a teacher recording when the (otherwise valid) staff consent belongs to an account that is no longer an adult."""
    admin = await ch.make_admin(db)
    t = await mk_user(db, UserRole.TEACHER)
    await ch.grant_staff_consent(db, t, admin=admin)                       # adult + consent: a recording is accepted ...
    ok = await mk_sample(db, source=Src.TEACHER, owner=t)
    assert ok.id is not None
    await pol.attest_adult(db, admin=admin, user_id=t.id, status="unknown", basis="corrected")   # ... until the attestation changes
    assert await pol.staff_consent_effective(db, t.id) is False
    async with async_sessionmaker(db.bind, expire_on_commit=False)() as s2:
        with pytest.raises(DBAPIError) as e:
            await s2.execute(text("INSERT INTO training_samples (id, source_type, task_type, source_record_id, owner_user_id, source_group, language, audio_ref, audio_sha256, original_sha256, status) "
                                  "VALUES (gen_random_uuid(),'teacher','asr',gen_random_uuid(),:o,'g','en','x.wav',:h,:h,'pending_teacher_review')"), {"o": t.id, "h": "e" * 64})
        assert "effective staff consent" in str(e.value)


# ============================================================================================== P3 (BLOCKED by the owner: policy compliance NOT achieved)

async def test_p3_teacher_recordings_are_excluded_from_training_because_no_trustworthy_capture_timestamp_exists(db) -> None:
    """Owner decision (2026-11-15): the registration/upload time is NOT accepted as proof of WHEN a teacher recording was captured, so D9 cannot be satisfied for teacher recordings
    and they are excluded from training. These tests prove the exclusion (fail-closed), NOT D9 compliance: a recording registered long after the policy approval, with a valid adult
    staff consent, is still refused, so no registration/sample/consent time is used as a substitute."""
    admin = await ch.make_admin(db)
    t = await mk_user(db, UserRole.TEACHER)
    p1 = await ch.approve_policy(db, admin, "staff")
    await asyncio.sleep(0.05)
    smp = await mk_sample(db, source=Src.TEACHER, owner=t)                       # registered AFTER p1 was approved, adult teacher, valid staff consent
    await review_and_approve(db, smp, t, admin)
    assert smp.created_at > p1.approved_at                                       # a registration-time policy WOULD accept it ...
    assert await pol.staff_consent_effective(db, t.id) is True
    assert await pol.teacher_capture_time(db, smp.id) is None                    # ... but there is no capture timestamp
    assert await pol.staff_recording_effective(db, t.id, None) is False

    ds = await svc.create_dataset(db, admin=admin, name=f"p3-{uuid.uuid4().hex[:6]}", task_type=T.SPEAKING_SCORING)
    v = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    with pytest.raises(DomainError) as e:                                        # SERVICE
        await svc.add_member(db, admin=admin, version_id=v.id, sample_id=smp.id)
    assert e.value.code == "teacher_capture_time_unknown"
    async with async_sessionmaker(db.bind, expire_on_commit=False)() as s2:      # DATABASE TRIGGER (direct SQL)
        with pytest.raises(DBAPIError) as e2:
            await s2.execute(text("INSERT INTO training_dataset_members (version_id, sample_id, audio_sha256, source_group, source_type) "
                                  "SELECT :v, id, audio_sha256, source_group, source_type FROM training_samples WHERE id=:s"), {"v": v.id, "s": smp.id})
        assert "no trustworthy capture timestamp" in str(e2.value) or "two-Teacher gold review" in str(e2.value)   # Round 14: the gold-review guard (also a refusal) fires first

    await asyncio.sleep(0.05)                                                    # a NEW staff policy version + a fresh consent (registered even later) changes nothing
    await ch.approve_policy(db, admin, "staff")
    await ch.grant_staff_consent(db, t, admin=admin)
    assert await pol.staff_consent_effective(db, t.id) is True
    with pytest.raises(DomainError) as e3:
        await svc.add_member(db, admin=admin, version_id=v.id, sample_id=smp.id)
    assert e3.value.code == "teacher_capture_time_unknown"

    # the lock guard has the same rule (defence in depth: no teacher member can exist, and the guard text would refuse one anyway)
    fn = (await db.execute(text("SELECT pg_get_functiondef('training_versions_guard()'::regprocedure)"))).scalar()
    assert "training_teacher_capture_time(s.id)" in fn and "teacher_training_recordings" not in fn


# ============================================================================================== adult eligibility, Student and Staff alike

async def test_adult_eligibility_is_rechecked_for_students_at_every_use_and_the_owner_can_still_withdraw(db) -> None:
    from app.services.training_data import student_consent_service as consent
    admin = await ch.make_admin(db)
    owner = await mk_user(db, UserRole.STUDENT)
    reviewer = await mk_user(db, UserRole.TEACHER)
    a = await mk_sample(db, source=Src.STUDENT, owner=owner, consent_owner=owner)
    b = await mk_sample(db, source=Src.STUDENT, owner=owner, consent_owner=owner)
    c = await mk_sample(db, source=Src.STUDENT, owner=owner, consent_owner=owner)
    for smp in (a, b, c):
        await review_and_approve(db, smp, reviewer, admin)
    ds = await svc.create_dataset(db, admin=admin, name=f"adult-{uuid.uuid4().hex[:6]}", task_type=T.SPEAKING_SCORING)
    v = await svc.create_version(db, admin=admin, dataset_id=ds.id)
    vid = v.id
    await svc.add_member(db, admin=admin, version_id=v.id, sample_id=a.id)       # adult: accepted
    assert await svc.effective_consent_granted(db, a.source_record_id) is True

    for status in ("minor", "unknown"):                                          # the latest attestation is no longer `adult`
        await pol.attest_adult(db, admin=admin, user_id=owner.id, status=status, basis=f"later {status}")
        for smp in (a, b, c):
            assert await svc.effective_consent_granted(db, smp.source_record_id) is False                 # effectiveness
        with pytest.raises(DomainError) as e:                                                              # dataset member (service)
            await svc.add_member(db, admin=admin, version_id=v.id, sample_id=b.id)
        assert e.value.code == "consent_required"
        async with async_sessionmaker(db.bind, expire_on_commit=False)() as s2:                            # dataset member (trigger)
            with pytest.raises(DBAPIError):
                await s2.execute(text("INSERT INTO training_dataset_members (version_id, sample_id, audio_sha256, source_group, source_type) "
                                      "SELECT :v, id, audio_sha256, source_group, source_type FROM training_samples WHERE id=:s"), {"v": v.id, "s": b.id})
        with pytest.raises(DomainError):                                                                   # lock (service) ...
            await svc.lock_version(db, admin=admin, version_id=vid, seed=1, ratios={"train": 1.0, "validation": 0.0, "test": 0.0})
        db.expunge_all()          # keep the loaded objects usable after the refusal (a plain rollback would expire them)
        await db.rollback()
        async with async_sessionmaker(db.bind, expire_on_commit=False)() as s3:                            # ... and lock (trigger)
            with pytest.raises(DBAPIError):
                await s3.execute(text("UPDATE training_dataset_versions SET status='locked', content_sha256='x', member_count=1, locked_at=now() WHERE id=:v"), {"v": vid})
        st = await consent.status(db, user=owner, submission_id=a.source_record_id)
        assert st["consent_effective"] is False and st["needs_reconfirmation"] is False                    # re-confirming cannot cure it
        assert "adult_not_verified" in st["eligibility"]["reasons"]

    await ch.withdraw_consent(db, owner, c.source_record_id)                                               # the OWNER can still withdraw, whatever the attestation says
    assert (await ch.latest_consent(db, c.source_record_id)).status.value == "withdrawn"

    await pol.attest_adult(db, admin=admin, user_id=owner.id, status="adult", method="synthetic_test_only", evidence_ref="SCRATCH-TEST", basis="restored")            # latest wins: a later `adult` attestation makes the (unchanged) consent effective again
    assert await svc.effective_consent_granted(db, a.source_record_id) is True
    assert await svc.effective_consent_granted(db, c.source_record_id) is False                           # but a withdrawn consent stays withdrawn


async def test_an_admin_account_is_not_eligible_by_role(db) -> None:
    admin = await ch.make_admin(db)
    assert await pol.adult_status(db, admin.id) == "unknown"
    with pytest.raises(DomainError) as e:                                        # Admin accounts cannot even be attested
        await pol.attest_adult(db, admin=admin, user_id=admin.id, status="adult", method="synthetic_test_only", evidence_ref="SCRATCH-TEST", basis="test")
    assert e.value.code == "not_found"
    sp = await ch.ensure_policy(db, admin, "staff")
    async with async_sessionmaker(db.bind, expire_on_commit=False)() as s2:      # staff consent belongs to a teacher account, whatever the attestation
        with pytest.raises(DBAPIError) as e2:
            await s2.execute(text("INSERT INTO training_staff_consents (user_id, status, policy_version, policy_text_sha256) VALUES (:u,'granted',:v,:h)"),
                             {"u": admin.id, "v": sp.version, "h": sp.text_sha256})
        assert "teacher account" in str(e2.value)
