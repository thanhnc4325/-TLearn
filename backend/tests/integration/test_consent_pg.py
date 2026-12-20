"""Master 4.2 - consent governance on a REAL PostgreSQL (scratch only, synthetic data, real triggers). Replaces the retired env-variable policy tests.

Covers the owner decisions D1-D12 and the audit findings G1-G3: policy lifecycle and Admin approval, student consent (none / declined / granted / withdrawn), old-version invalidation,
recordings made before approval, adult attestation, withdrawal before/after a dataset lock, replacement versions, retention and erasure of audio, teacher staff consent."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import SCRATCH
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

import consent_helpers as ch
import gold_helpers as gh
import test_training_api_pg as base
from app.core import config
from app.models.enums import SpeakingSubmissionStatus, UserRole
from app.services.training_data import policy_service as pol
from app.services.training_data import retention_service as retention
from app.services.training_data import service as svc
from app.services.training_data.domain import DomainError
from test_training_api_pg import A, S, T, api

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.5, "fluency": 10.0}
CP = f"{A}/consent-policies"


async def rb(db) -> None:
    """Roll back after an EXPECTED database refusal without expiring the objects the test still holds (expunge first: a rollback would otherwise force implicit lazy loads)."""
    db.expunge_all()
    await db.rollback()


async def direct_grant_must_fail(user_id, sub_id, policy) -> None:
    """Try to write a granted consent straight through the service on a THROW-AWAY session: the database trigger must refuse it."""
    from app.models.enums import TrainingConsentStatus
    from app.models.user import User

    async with base._STATE["factory"]() as s2:
        u = await s2.get(User, user_id)
        with pytest.raises(DBAPIError):
            await svc.record_consent(s2, user=u, submission_id=sub_id, status=TrainingConsentStatus.GRANTED,
                                     policy_version=policy.version, policy_text_sha256=policy.text_sha256, owner_id=u.id)


@pytest.fixture(autouse=True)
def _wire(db_engine, tmp_path, monkeypatch):
    base._STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)
    s = config.get_settings()
    monkeypatch.setattr(s, "upload_dir", str(tmp_path / "uploads"))
    return s


@pytest.fixture
async def world(db, make_user):
    w = SimpleNamespace(admin=await make_user(UserRole.ADMIN), s1=await make_user(UserRole.STUDENT), s2=await make_user(UserRole.STUDENT),
                        minor=await make_user(UserRole.STUDENT), unknown=await make_user(UserRole.STUDENT),
                        t1=await make_user(UserRole.TEACHER), t2=await make_user(UserRole.TEACHER))
    await ch.ensure_adult(db, w.admin, w.s1)
    await ch.ensure_adult(db, w.admin, w.s2)
    await pol.attest_adult(db, admin=w.admin, user_id=w.minor.id, status="minor", basis="test")
    return w


@pytest.fixture
async def policy(db, world):
    """A freshly approved student policy (the previous one becomes `superseded`) - approved BEFORE the test's recordings exist."""
    return await ch.approve_policy(db, world.admin, "student")


async def grant(c, db, sub_id, **override):
    return await c.put(f"{S}/{sub_id}/training-consent", json=await ch.consent_json(db, **override))


async def sid_of(db, sub_id) -> str | None:
    return (await db.execute(text("SELECT id::text FROM training_samples WHERE source_record_id=:i"), {"i": sub_id})).scalar()


async def queue(t) -> set[str]:
    return {r["sample_id"] for r in (await t.get(f"{T}/student-queue?limit=100")).json()}


async def approve_sample(t, ad, sid, *, db, world):
    assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
    assert (await t.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "hello this is my answer", "scores": SCORES, "independent": True})).status_code == 201
    assert (await t.post(f"{T}/samples/{sid}/submit")).status_code == 200
    # Round 14 (decision B): a second, different Teacher reviews independently; the scratch test criteria judge the pair
    await gh.ensure_gold_criteria(db, world.admin)
    async with api(world.t2) as t2:
        assert (await gh.second_review_http(t2, T, sid, transcript="hello this is my answer"))["status"] == "pending_admin"
    await gh.grant_login_training(db, world.s1)        # training is a separate purpose: the student's own AI-training consent
    assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "test approval"})).status_code == 200


# =============================================================== G1 / D12: policy lifecycle and Admin approval

async def test_approval_is_an_admin_action_with_exact_version_hash_reason_and_legal_reference(db, world) -> None:
    ver = f"v-{uuid.uuid4().hex[:6]}"
    d = await pol.create_draft(db, admin=world.admin, audience="student", version=ver, title="T", body="Policy text")
    kw = dict(audience="student", version=ver, confirm_version=ver, confirm_sha256=d.text_sha256, reason="ok", legal_review_reference="REF-1")
    with pytest.raises(DomainError) as e:
        await pol.approve(db, admin=world.s1, **kw)
    assert e.value.code == "admin_required"
    for bad, code in (({"confirm_version": "other"}, "confirmation_mismatch"), ({"confirm_sha256": "0" * 64}, "confirmation_mismatch"),
                      ({"reason": " "}, "reason_required"), ({"legal_review_reference": ""}, "legal_review_required")):
        with pytest.raises(DomainError) as e:
            await pol.approve(db, admin=world.admin, **{**kw, **bad})
        assert e.value.code == code, (bad, e.value.code)
    assert (await pol.get_policy(db, "student", ver)).status == "draft"          # nothing was approved by the failed attempts
    p = await pol.approve(db, admin=world.admin, **kw)
    assert p.status == "approved" and p.approved_by == world.admin.id and p.approved_at is not None and p.approval_reason == "ok" and p.legal_review_reference == "REF-1"
    ev = await pol.policy_events(db, "student", ver)
    assert [e["event"] for e in ev] == ["created", "approved"] and ev[1]["actor_user_id"] == str(world.admin.id)
    assert ev[1]["detail"]["text_sha256"] == p.text_sha256 and ev[1]["detail"]["legal_review_reference"] == "REF-1"


async def test_a_placeholder_blocks_activation_and_an_approved_text_is_immutable(db, world) -> None:
    ver = f"v-{uuid.uuid4().hex[:6]}"
    d = await pol.create_draft(db, admin=world.admin, audience="student", version=ver, title="T", body="Erase via [[ERASURE_CHANNEL_REQUIRED]] please")
    with pytest.raises(DomainError) as e:
        await pol.approve(db, admin=world.admin, audience="student", version=ver, confirm_version=ver, confirm_sha256=d.text_sha256, reason="r", legal_review_reference="L")
    assert e.value.code == "blocked_for_activation"
    # the draft can be edited (new hash), then approved; afterwards neither the API nor the database allows any change to the text
    d = await pol.update_draft(db, admin=world.admin, audience="student", version=ver, title="T", body="Erase via privacy@example.invalid please")
    p = await pol.approve(db, admin=world.admin, audience="student", version=ver, confirm_version=ver, confirm_sha256=d.text_sha256, reason="r", legal_review_reference="L")
    with pytest.raises(DomainError) as e:
        await pol.update_draft(db, admin=world.admin, audience="student", version=ver, title="T", body="changed")
    assert e.value.code == "policy_not_draft"
    for sql in ("UPDATE training_consent_policy_versions SET body='x', text_sha256=encode(sha256(convert_to('x','UTF8')),'hex') WHERE version=:v",
                "UPDATE training_consent_policy_versions SET approved_by=NULL WHERE version=:v", "DELETE FROM training_consent_policy_versions WHERE version=:v"):
        with pytest.raises(DBAPIError):
            await db.execute(text(sql), {"v": ver})
        await rb(db)
    with pytest.raises(DBAPIError):                                                # a hash that is not the SHA-256 of the text is refused
        await db.execute(text("UPDATE training_consent_policy_versions SET text_sha256=:h WHERE version=:v"), {"h": "a" * 64, "v": ver})
    await rb(db)
    with pytest.raises(DBAPIError):                                                # the event log is append-only
        await db.execute(text("UPDATE training_consent_policy_events SET event_type='x' WHERE version=:v"), {"v": ver})
    await rb(db)
    assert p.status == "approved"                                                  # (a detached copy: nothing was reloaded)


async def test_a_new_version_supersedes_the_old_and_a_revoked_version_can_never_be_approved(db, world) -> None:
    v1 = await ch.approve_policy(db, world.admin, "student")
    v2 = await ch.approve_policy(db, world.admin, "student")
    await db.refresh(v1)
    assert v1.status == "superseded" and (await pol.current_policy(db, "student")).version == v2.version
    assert [e["event"] for e in await pol.policy_events(db, "student", v1.version)] == ["created", "approved", "superseded"]
    r = await pol.revoke(db, admin=world.admin, audience="student", version=v2.version, reason="withdrawn by owner")
    assert r.status == "revoked" and await pol.current_policy(db, "student") is None
    with pytest.raises(DomainError):
        await pol.approve(db, admin=world.admin, audience="student", version=v2.version, confirm_version=v2.version, confirm_sha256=v2.text_sha256, reason="r", legal_review_reference="L")
    with pytest.raises(DBAPIError):
        await db.execute(text("UPDATE training_consent_policy_versions SET status='approved' WHERE version=:v"), {"v": v2.version})
    await rb(db)


async def test_policy_http_endpoints_enforce_roles_and_the_typed_confirmation(db, world) -> None:
    ver = f"v-{uuid.uuid4().hex[:6]}"
    async with api(world.admin) as ad, api(world.t1) as t, api(world.s1) as s:
        for c in (t, s):
            assert (await c.get(CP)).status_code == 403
            assert (await c.post(CP, json={"audience": "student", "version": ver, "title": "T", "text": "x"})).status_code == 403
        r = await ad.post(CP, json={"audience": "student", "version": ver, "title": "T", "text": "Plain policy text"})
        assert r.status_code == 201 and r.json()["status"] == "draft" and len(r.json()["sha256"]) == 64
        sha = r.json()["sha256"]
        base_url = f"{CP}/student/{ver}/approve"
        ok = {"confirmVersion": ver, "confirmSha256": sha, "reason": "approved by the owner", "legalReviewReference": "REF-9"}
        for bad in ({"confirmSha256": "f" * 64}, {"confirmVersion": "x"}, {"legalReviewReference": " "}, {"reason": " "}):
            assert (await ad.post(base_url, json={**ok, **bad})).status_code in (422, 409), bad
        assert (await t.post(base_url, json=ok)).status_code == 403
        r = await ad.post(base_url, json=ok)
        assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["approved_by"] == str(world.admin.id)
        detail = (await ad.get(f"{CP}/student/{ver}")).json()
        assert [e["event"] for e in detail["events"]] == ["created", "approved"] and detail["text"] == "Plain policy text"
        prop = await ad.post(f"{CP}/from-proposal", json={"audience": "student", "version": "2026-12-v2"})
        assert prop.status_code in (201, 409)


# =============================================================== student consent: none / declined / granted / withdrawn, D6, D9, D11

async def test_without_consent_nothing_enters_the_queue_and_backend_refuses(db, world, policy) -> None:
    sub = ch.new_submission(db, world.s1)
    await db.commit()
    async with api(world.s1) as s, api(world.t1) as t:
        st = (await s.get(f"{S}/{sub.id}/training-consent")).json()
        assert st["consent"] == "none" and st["eligible"] and st["policy"]["approved_for_use"] and st["policy"]["sha256"] == policy.text_sha256
        assert st["sample_status"] is None and st["processing"]["state"] == "not_shared"
        assert await sid_of(db, sub.id) is None and not await queue(t)
        assert (await t.post(f"{T}/student-queue/{uuid.uuid4()}/claim")).status_code == 404
    with pytest.raises(DBAPIError):                      # not even a direct database write can create a sample without consent
        await db.execute(text("INSERT INTO training_samples (id, source_type, task_type, source_record_id, owner_user_id, source_group, language, audio_ref, audio_sha256, original_sha256, status) "
                              "VALUES (gen_random_uuid(),'student','speaking_scoring',:r,:o,'g','en','uploads:x',:h,:h,'pending_teacher_review')"),
                         {"r": sub.id, "o": world.s1.id, "h": "b" * 64})
    await rb(db)


async def test_policy_not_approved_means_no_grant_no_decline_and_no_rows(db, world) -> None:
    await ch.revoke_all_approved(db, world.admin)
    sub = ch.new_submission(db, world.s1)
    await db.commit()
    async with api(world.s1) as s:
        st = (await s.get(f"{S}/{sub.id}/training-consent")).json()
        assert st["policy"]["approved_for_use"] is False and "policy_not_approved" in st["eligibility"]["reasons"] and st["policy"]["version"] is None
        assert (await s.put(f"{S}/{sub.id}/training-consent", json={"acknowledged": True, "policyVersion": "x", "policySha256": "0" * 64})).status_code == 409
        assert (await s.post(f"{S}/{sub.id}/training-consent/decline")).status_code == 409
    assert (await db.execute(text("SELECT count(*) FROM training_consents WHERE source_record_id=:i"), {"i": sub.id})).scalar() == 0


async def test_decline_is_recorded_append_only_changes_nothing_else_and_can_be_followed_by_a_grant(db, world, policy) -> None:
    sub = ch.new_submission(db, world.s1)
    await db.commit()
    async with api(world.s1) as s, api(world.t1) as t:
        r = await s.post(f"{S}/{sub.id}/training-consent/decline")
        assert r.status_code == 200 and r.json()["consent"] == "declined" and r.json()["consent_effective"] is False
        assert (await s.post(f"{S}/{sub.id}/training-consent/decline")).json()["consent"] == "declined"
        assert (await db.execute(text("SELECT count(*) FROM training_consents WHERE source_record_id=:i"), {"i": sub.id})).scalar() == 1   # idempotent: one row
        assert await sid_of(db, sub.id) is None and not await queue(t)
        assert [h["consent"] for h in (await s.get(f"{S}/{sub.id}/training-consent/history")).json()] == ["declined"]
        g = await grant(s, db, sub.id)                    # changing one's mind is allowed (no grant had happened)
        assert g.status_code == 200 and g.json()["consent"] == "granted" and g.json()["sample_status"] == "pending_teacher_review"
        assert (await s.post(f"{S}/{sub.id}/training-consent/decline")).status_code == 409   # after a grant: withdraw instead
        assert [h["consent"] for h in (await s.get(f"{S}/{sub.id}/training-consent/history")).json()] == ["declined", "granted"]
    with pytest.raises(DBAPIError):
        await db.execute(text("UPDATE training_consents SET status='granted' WHERE source_record_id=:i"), {"i": sub.id})
    await rb(db)


async def test_grant_records_version_and_hash_and_requires_the_exact_text(db, world, policy) -> None:
    sub = ch.new_submission(db, world.s1)
    await db.commit()
    async with api(world.s1) as s, api(world.s2) as s2, api(world.t1) as t, api(world.admin) as ad:
        for bad in ({"acknowledged": False}, {"policyVersion": "old"}, {"policySha256": "0" * 64}):
            assert (await grant(s, db, sub.id, **bad)).status_code == 422, bad
        assert (await grant(s2, db, sub.id)).status_code == 404                       # someone else's recording
        for c in (t, ad):
            assert (await c.put(f"{S}/{sub.id}/training-consent", json=await ch.consent_json(db))).status_code == 403
        assert (await db.execute(text("SELECT count(*) FROM training_consents WHERE source_record_id=:i"), {"i": sub.id})).scalar() == 0
        g = await grant(s, db, sub.id)
        assert g.status_code == 200 and g.json()["consent_policy_version"] == policy.version and g.json()["consent_policy_sha256"] == policy.text_sha256
        assert g.json()["consent_effective"] is True
        sid = await sid_of(db, sub.id)
        assert sid in await queue(t)
        assert (await grant(s, db, sub.id)).status_code == 200                       # idempotent, no second row
        assert (await db.execute(text("SELECT count(*) FROM training_consents WHERE source_record_id=:i"), {"i": sub.id})).scalar() == 1


async def test_only_verified_adults_can_consent_unknown_and_minor_are_refused_by_service_and_database(db, world, policy) -> None:
    subs = {u: ch.new_submission(db, getattr(world, u)) for u in ("minor", "unknown")}
    await db.commit()
    sub_ids = {u: x.id for u, x in subs.items()}
    user_ids = {u: getattr(world, u).id for u in subs}
    for name in subs:
        async with api(getattr(world, name)) as s:
            st = (await s.get(f"{S}/{sub_ids[name]}/training-consent")).json()
            assert "adult_not_verified" in st["eligibility"]["reasons"]
            assert (await grant(s, db, sub_ids[name])).status_code == 409
        assert await sid_of(db, sub_ids[name]) is None
        await direct_grant_must_fail(user_ids[name], sub_ids[name], policy)
    # an Admin attestation (append-only, latest wins) makes the account eligible; a later `minor` attestation takes it away again
    await pol.attest_adult(db, admin=world.admin, user_id=world.unknown.id, status="adult", method="synthetic_test_only", evidence_ref="SCRATCH-TEST", basis="admin_verified")
    await ch.grant_login_consents(db, world.unknown)
    async with api(world.unknown) as s:
        assert (await grant(s, db, sub_ids["unknown"])).status_code == 200
    await pol.attest_adult(db, admin=world.admin, user_id=world.s2.id, status="minor", basis="correction")
    assert await pol.adult_status(db, world.s2.id) == "minor"
    with pytest.raises(DBAPIError):
        await db.execute(text("UPDATE training_adult_attestations SET status='adult'"))
    await rb(db)


async def test_recordings_made_before_the_policy_approval_are_never_eligible(db, world) -> None:
    await ch.revoke_all_approved(db, world.admin)
    old = ch.new_submission(db, world.s1)                       # made BEFORE the policy exists
    await db.commit()
    old_id = old.id
    await asyncio_sleep(0.05)
    p = await ch.approve_policy(db, world.admin, "student")
    new = ch.new_submission(db, world.s1)                       # made AFTER the approval
    await db.commit()
    async with api(world.s1) as s, api(world.t1) as t:
        st = (await s.get(f"{S}/{old.id}/training-consent")).json()
        assert "recorded_before_policy_approval" in st["eligibility"]["reasons"] and st["eligibility"]["can_consent"] is False
        assert (await grant(s, db, old.id)).status_code == 409
        assert await sid_of(db, old.id) is None and not await queue(t)
        assert (await grant(s, db, new.id)).status_code == 200
    await direct_grant_must_fail(world.s1.id, old_id, p)           # the database refuses it as well


async def asyncio_sleep(sec: float) -> None:
    import asyncio

    await asyncio.sleep(sec)


async def test_withdrawal_is_final_removes_the_sample_from_every_path_and_keeps_history(db, world, policy) -> None:
    sub = ch.new_submission(db, world.s1)
    await db.commit()
    async with api(world.s1) as s, api(world.t1) as t, api(world.admin) as ad:
        assert (await grant(s, db, sub.id)).status_code == 200
        sid = await sid_of(db, sub.id)
        assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        w = await s.delete(f"{S}/{sub.id}/training-consent")
        assert w.status_code == 200 and w.json()["consent"] == "withdrawn" and w.json()["processing"]["state"] == "withdrawn_removed"
        assert sid not in await queue(t)
        assert (await t.get(f"{T}/samples/{sid}")).status_code == 404 and (await t.get(f"{T}/samples/{sid}/audio")).status_code == 404
        assert (await ad.get(f"{A}/samples/{sid}/audio")).status_code == 404
        assert (await ad.get(f"{A}/samples/{sid}")).json()["status"] == "withdrawn"             # metadata/audit stay
        assert (await grant(s, db, sub.id)).status_code == 409                                    # final for that recording
        assert [h["consent"] for h in (await s.get(f"{S}/{sub.id}/training-consent/history")).json()] == ["granted", "withdrawn"]
        assert (await s.delete(f"{S}/{sub.id}/training-consent")).status_code == 200              # idempotent


# =============================================================== G2 / D8: an older policy version invalidates consent

async def test_a_new_policy_version_makes_the_old_consent_ineffective_everywhere_and_old_recordings_cannot_re_consent(db, world, policy) -> None:
    a, b = ch.new_submission(db, world.s1), ch.new_submission(db, world.s1)
    await db.commit()
    async with api(world.s1) as s, api(world.t1) as t, api(world.t2) as t2, api(world.admin) as ad:
        for x in (a, b):
            assert (await grant(s, db, x.id)).status_code == 200
        sa, sb = await sid_of(db, a.id), await sid_of(db, b.id)
        assert (await t.post(f"{T}/student-queue/{sa}/claim")).status_code == 201          # a is claimed and in progress; b is still in the queue
        assert sb in await queue(t2)
        v2 = await ch.approve_policy(db, world.admin, "student")                              # D8: the owner publishes a new version
        st = (await s.get(f"{S}/{a.id}/training-consent")).json()
        assert st["consent"] == "granted" and st["consent_effective"] is False and st["needs_reconfirmation"] is True and st["consent_policy_version"] == policy.version
        assert sb not in await queue(t2)                                                      # cannot be listed
        assert (await t2.post(f"{T}/student-queue/{sb}/claim")).status_code == 404            # cannot be claimed
        assert (await t.post(f"{T}/samples/{sa}/revisions", json={"correctedTranscript": "x", "scores": SCORES, "independent": True})).status_code == 404   # cannot be reviewed
        assert (await t.get(f"{T}/samples/{sa}/audio")).status_code == 404 and (await ad.get(f"{A}/samples/{sa}/audio")).status_code == 404
        assert (await ad.post(f"{A}/samples/{sa}/decision", json={"decision": "approved", "reason": "test approval"})).status_code in (404, 409, 422)   # cannot be approved
        d = (await ad.post(f"{A}/datasets", json={"name": f"g2-{uuid.uuid4().hex[:6]}", "taskType": "speaking_scoring"})).json()
        v = (await ad.post(f"{A}/datasets/{d['id']}/versions")).json()
        out = (await ad.post(f"{A}/dataset-versions/{v['id']}/members", json={"sampleIds": [sa]})).json()
        assert out["added"] == 0                                                              # cannot enter a dataset
        # re-consent: the recordings predate the NEW policy's approval, so they can never be offered again (D9)
        assert "recorded_before_policy_approval" in st["eligibility"]["reasons"]
        assert (await grant(s, db, a.id)).status_code in (409, 422)
        # a recording made after v2 is eligible and works end to end under v2
        c = ch.new_submission(db, world.s1)
        await db.commit()
        g = await grant(s, db, c.id)
        assert g.status_code == 200 and g.json()["consent_policy_version"] == v2.version and sid_of and (await sid_of(db, c.id)) in await queue(t2)
        # withdrawal of an ineffective consent still works
        assert (await s.delete(f"{S}/{a.id}/training-consent")).json()["consent"] == "withdrawn"


async def test_revoking_the_policy_blocks_new_grants_and_withdrawal_still_works(db, world, policy) -> None:
    a, b = ch.new_submission(db, world.s1), ch.new_submission(db, world.s1)
    await db.commit()
    async with api(world.s1) as s, api(world.t1) as t:
        assert (await grant(s, db, a.id)).status_code == 200
        await pol.revoke(db, admin=world.admin, audience="student", version=policy.version, reason="owner decision")
        assert await sid_of(db, a.id) not in await queue(t)
        assert (await s.put(f"{S}/{b.id}/training-consent", json={"acknowledged": True, "policyVersion": policy.version, "policySha256": policy.text_sha256})).status_code == 409
        assert (await s.delete(f"{S}/{a.id}/training-consent")).json()["consent"] == "withdrawn"


# =============================================================== G3 / D3: withdrawal and dataset locking, replacement

async def _approved_pair(db, world, s, t, ad):
    subs = [ch.new_submission(db, world.s1) for _ in range(2)]
    await db.commit()
    sids = []
    for x in subs:
        assert (await grant(s, db, x.id)).status_code == 200
        sid = await sid_of(db, x.id)
        await approve_sample(t, ad, sid, db=db, world=world)
        sids.append(sid)
    d = (await ad.post(f"{A}/datasets", json={"name": f"g3-{uuid.uuid4().hex[:6]}", "taskType": "speaking_scoring"})).json()
    v = (await ad.post(f"{A}/datasets/{d['id']}/versions")).json()
    assert (await ad.post(f"{A}/dataset-versions/{v['id']}/members", json={"sampleIds": sids})).json()["added"] == 2
    return subs, sids, d, v


async def test_withdrawal_before_the_lock_blocks_the_lock_in_the_service_and_in_the_database(db, world, policy) -> None:
    async with api(world.s1) as s, api(world.t1) as t, api(world.admin) as ad:
        subs, sids, d, v = await _approved_pair(db, world, s, t, ad)
        assert (await s.delete(f"{S}/{subs[0].id}/training-consent")).status_code == 200            # withdrawn BEFORE the version is locked
        lk = await ad.post(f"{A}/dataset-versions/{v['id']}/lock", json={"seed": 1, "train": 1.0, "validation": 0, "test": 0})
        assert lk.status_code == 409 and "cannot lock" in lk.text
        assert (await ad.get(f"{A}/dataset-versions/{v['id']}")).json()["status"] == "draft"
    with pytest.raises(DBAPIError):                                                                  # and the database refuses the status change itself
        await db.execute(text("UPDATE training_dataset_versions SET status='locked', content_sha256='x', member_count=2, locked_at=now() WHERE id=:v"), {"v": uuid.UUID(v["id"])})
    await rb(db)


async def test_withdrawal_after_the_lock_flags_the_version_blocks_training_and_a_replacement_is_created_without_touching_the_locked_one(db, world, policy) -> None:
    async with api(world.s1) as s, api(world.t1) as t, api(world.admin) as ad:
        subs, sids, d, v = await _approved_pair(db, world, s, t, ad)
        lk = (await ad.post(f"{A}/dataset-versions/{v['id']}/lock", json={"seed": 1, "train": 1.0, "validation": 0, "test": 0})).json()
        before = (await db.execute(text("SELECT status, content_sha256, member_count FROM training_dataset_versions WHERE id=:v"), {"v": uuid.UUID(v["id"])})).one()
        assert (await ad.get(f"{A}/dataset-versions/{v['id']}/training-eligibility")).json()["trainable"] is True
        assert (await s.delete(f"{S}/{subs[0].id}/training-consent")).status_code == 200
        el = (await ad.get(f"{A}/dataset-versions/{v['id']}/training-eligibility")).json()
        assert el["trainable"] is False and [b["reason"] for b in el["blockers"]] == ["withdrawn"] and el["blockers"][0]["sample_id"] == sids[0]
        assert v["id"] in (await ad.get(f"{A}/dataset-versions-needing-replacement")).json()["version_ids"]
        with pytest.raises(DomainError) as e:
            await svc.assert_version_trainable(db, uuid.UUID(v["id"]))                               # training-input resolution refuses it
        assert e.value.code == "version_not_trainable"
        r = await ad.post(f"{A}/dataset-versions/{v['id']}/replacement")
        assert r.status_code == 201 and r.json()["kept_members"] == 1 and r.json()["removed_members"] == 1
        new_id = r.json()["new_version_id"]
        after = (await db.execute(text("SELECT status, content_sha256, member_count FROM training_dataset_versions WHERE id=:v"), {"v": uuid.UUID(v["id"])})).one()
        assert tuple(after) == tuple(before) and after[0] == "locked"                                # the locked version is untouched
        assert (await ad.post(f"{A}/dataset-versions/{v['id']}/replacement")).status_code == 409    # one replacement only
        assert v["id"] not in (await ad.get(f"{A}/dataset-versions-needing-replacement")).json()["version_ids"]
        with pytest.raises(DomainError) as e2:
            await svc.assert_version_trainable(db, uuid.UUID(v["id"]))
        assert e2.value.code == "version_replaced"
        assert (await ad.post(f"{A}/dataset-versions/{new_id}/lock", json={"seed": 2, "train": 1.0, "validation": 0, "test": 0})).status_code == 200
        await svc.assert_version_trainable(db, uuid.UUID(new_id))                                    # the replacement is usable
    with pytest.raises(DBAPIError):
        await db.execute(text("UPDATE training_dataset_version_replacements SET reason='x'"))
    await rb(db)


# =============================================================== D1 / D2: retention and erasure of audio

class _AudioFile:
    def __init__(self, ref: str) -> None:
        from app.services.training_data.audio_store import training_root, uploads_root, UPLOADS_PREFIX

        self.path = (uploads_root() / ref[len(UPLOADS_PREFIX):]) if ref.startswith(UPLOADS_PREFIX) else (training_root() / ref)

    def exists(self) -> bool:
        return self.path.is_file()


def _sample_audio(ref: str) -> _AudioFile:
    return _AudioFile(ref)


async def test_retention_removes_audio_after_24_months_idempotently_and_keeps_the_history(db, world, policy) -> None:
    recent, old, edge = (ch.new_submission(db, world.s1) for _ in range(3))
    await db.commit()
    async with api(world.s1) as s, api(world.admin) as ad:
        for x in (recent, old, edge):
            assert (await grant(s, db, x.id)).status_code == 200
        ids = {k: await sid_of(db, x.id) for k, x in (("recent", recent), ("old", old), ("edge", edge))}
        # age the recordings (scratch superuser): 25 months, 23 months
        await db.execute(text("UPDATE speaking_submissions SET submitted_at=now() - interval '25 months' WHERE id=:i"), {"i": old.id})
        await db.execute(text("UPDATE speaking_submissions SET submitted_at=now() - interval '23 months' WHERE id=:i"), {"i": edge.id})
        await db.commit()
        refs = {k: (await db.execute(text("SELECT audio_ref FROM training_samples WHERE id=:i"), {"i": uuid.UUID(v)})).scalar() for k, v in ids.items()}
        assert all(_sample_audio(r).exists() for r in refs.values())
        dry = (await ad.post(f"{A}/retention/run?dry_run=true")).json()
        assert dry["dry_run"] is True and ids["old"] in dry["candidates"] and ids["recent"] not in dry["candidates"] and ids["edge"] not in dry["candidates"]
        assert _sample_audio(refs["old"]).exists()                                                                  # a dry run touches nothing
        run = (await ad.post(f"{A}/retention/run?dry_run=false")).json()
        assert run["outcomes"].get("deleted", 0) >= 1 and "failed" not in run["outcomes"]
        assert not _sample_audio(refs["old"]).exists() and _sample_audio(refs["recent"]).exists() and _sample_audio(refs["edge"]).exists()
        row = (await db.execute(text("SELECT status FROM training_samples WHERE id=:i"), {"i": uuid.UUID(ids["old"])})).scalar()
        assert row == "audio_deleted"
        dels = (await ad.get(f"{A}/samples/{ids['old']}/audio-deletions")).json()
        assert [(d["reason"], d["outcome"]) for d in dels] == [("retention", "deleted")]
        again = (await ad.post(f"{A}/retention/run?dry_run=false")).json()                          # idempotent
        assert ids["old"] not in [x for x in (await retention.run_expiry(db, dry_run=True))["candidates"]] and len((await ad.get(f"{A}/samples/{ids['old']}/audio-deletions")).json()) == 1
        assert (await ad.get(f"{A}/samples/{ids['old']}/audio")).status_code == 404
        st = (await s.get(f"{S}/{old.id}/training-consent")).json()
        assert st["processing"]["state"] == "audio_deleted" and st["consent"] == "granted"          # the consent history is untouched
        assert (await db.execute(text("SELECT count(*) FROM training_consents WHERE source_record_id=:i"), {"i": old.id})).scalar() == 1
    with pytest.raises(DBAPIError):
        await db.execute(text("DELETE FROM training_audio_deletions"))
    await rb(db)


async def test_a_failed_removal_is_recorded_changes_nothing_else_and_is_retried(db, world, policy, monkeypatch) -> None:
    sub = ch.new_submission(db, world.s1)
    await db.commit()
    async with api(world.s1) as s:
        assert (await grant(s, db, sub.id)).status_code == 200
    await db.execute(text("UPDATE speaking_submissions SET submitted_at=now() - interval '30 months' WHERE id=:i"), {"i": sub.id})
    await db.commit()
    sid = uuid.UUID(await sid_of(db, sub.id))
    real_unlink = Path.unlink

    def boom(self, *a, **k):
        raise PermissionError("simulated")

    monkeypatch.setattr(Path, "unlink", boom)
    res = await retention.run_expiry(db)
    assert res["outcomes"].get("failed", 0) >= 1
    assert (await db.execute(text("SELECT status FROM training_samples WHERE id=:i"), {"i": sid})).scalar() == "pending_teacher_review"   # unchanged
    monkeypatch.setattr(Path, "unlink", real_unlink)
    res = await retention.run_expiry(db)                                                                                                   # retried
    assert res["outcomes"].get("deleted", 0) >= 1 and "failed" not in res["outcomes"]
    assert [(d["outcome"]) for d in await retention.deletion_history(db, sid)] == ["failed", "deleted"]


async def test_an_erasure_request_is_executed_by_an_admin_with_a_reference_and_audited(db, world, policy) -> None:
    sub = ch.new_submission(db, world.s1)
    await db.commit()
    async with api(world.s1) as s, api(world.admin) as ad, api(world.t1) as t:
        assert (await grant(s, db, sub.id)).status_code == 200
        sid = await sid_of(db, sub.id)
        ref = (await db.execute(text("SELECT audio_ref FROM training_samples WHERE id=:i"), {"i": uuid.UUID(sid)})).scalar()
        assert (await t.post(f"{A}/samples/{sid}/erase", json={"reason": "REQ-1"})).status_code == 403
        assert (await ad.post(f"{A}/samples/{sid}/erase", json={"reason": " "})).status_code in (409, 422)
        r = await ad.post(f"{A}/samples/{sid}/erase", json={"reason": "REQ-2026-001"})
        assert r.status_code == 200 and r.json()["outcome"] == "deleted" and not _sample_audio(ref).exists()
        assert [(d["reason"], d["outcome"]) for d in (await ad.get(f"{A}/samples/{sid}/audio-deletions")).json()] == [("erasure_request", "deleted")]
        assert sid not in await queue(t)


async def test_a_locked_version_with_an_audio_deleted_member_is_flagged_not_modified(db, world, policy) -> None:
    async with api(world.s1) as s, api(world.t1) as t, api(world.admin) as ad:
        subs, sids, d, v = await _approved_pair(db, world, s, t, ad)
        assert (await ad.post(f"{A}/dataset-versions/{v['id']}/lock", json={"seed": 1, "train": 1.0, "validation": 0, "test": 0})).status_code == 200
        assert (await ad.post(f"{A}/samples/{sids[1]}/erase", json={"reason": "REQ-9"})).status_code == 200
        el = (await ad.get(f"{A}/dataset-versions/{v['id']}/training-eligibility")).json()
        assert el["trainable"] is False and [b["reason"] for b in el["blockers"]] == ["audio_deleted"]
        assert (await db.execute(text("SELECT status FROM training_dataset_versions WHERE id=:v"), {"v": uuid.UUID(v["id"])})).scalar() == "locked"


# =============================================================== D10: teacher staff consent

async def test_a_teacher_recording_needs_the_teachers_own_staff_consent_and_a_students_consent_never_counts(db, world, policy, tmp_path) -> None:
    from test_training_editability_pg import published_task, rec, wav_bytes

    staff = await ch.approve_policy(db, world.admin, "staff")
    async with api(world.admin) as ad, api(world.t1) as c1, api(world.t2) as c2, api(world.s1) as s:
        tid = await published_task(ad, [world.t1, world.t2], requiredRecordings=2)
        r = await rec(c1, tid, wav_bytes(tmp_path))
        assert r.status_code == 409 and "staff" in r.text.lower()                                      # no consent yet
        st = (await c1.get(f"{T}/staff-consent")).json()
        assert st["consent"] == "none" and st["policy"]["approved_for_use"] and st["can_record_for_training"] is False
        assert (await s.get(f"{T}/staff-consent")).status_code == 403                                  # a student cannot use the staff endpoints
        assert (await c1.put(f"{T}/staff-consent", json=await ch.consent_json(db, "staff", policySha256="0" * 64))).status_code == 422
        assert (await c1.post(f"{T}/staff-consent/decline")).json()["consent"] == "declined"
        assert (await rec(c1, tid, wav_bytes(tmp_path))).status_code == 409                            # declined = still no recording
        refused = await c1.put(f"{T}/staff-consent", json=await ch.consent_json(db, "staff"))
        assert refused.status_code == 409 and "adult" in refused.text.lower()                          # D6: no adult attestation yet = not eligible
        assert (await c1.get(f"{T}/staff-consent")).json()["eligible"] is False
        await ch.ensure_adult(db, world.admin, world.t1)
        g = await c1.put(f"{T}/staff-consent", json=await ch.consent_json(db, "staff"))
        assert g.status_code == 200 and g.json()["consent_effective"] is True and g.json()["consent_policy_sha256"] == staff.text_sha256
        ok = await rec(c1, tid, wav_bytes(tmp_path))
        assert ok.status_code == 201
        assert (await rec(c2, tid, wav_bytes(tmp_path))).status_code == 409                            # t2 gave no consent: t1's consent does not transfer
        sid = ok.json()["sample_id"]
        # the teacher sample cannot enter a dataset once the consent is withdrawn
        assert (await c1.delete(f"{T}/staff-consent")).json()["consent"] == "withdrawn"
        assert (await rec(c1, tid, wav_bytes(tmp_path))).status_code == 409
        assert [h["consent"] for h in (await c1.get(f"{T}/staff-consent/history")).json()] == ["declined", "granted", "withdrawn"]
    with pytest.raises(DBAPIError):                                                                    # database-level: no sample without an effective staff consent
        await db.execute(text("INSERT INTO training_samples (id, source_type, task_type, source_record_id, owner_user_id, source_group, language, audio_ref, audio_sha256, original_sha256, status) "
                              "VALUES (gen_random_uuid(),'teacher','asr',gen_random_uuid(),:o,'g','en','x.wav',:h,:h,'pending_teacher_review')"), {"o": world.t2.id, "h": "c" * 64})
    await rb(db)
    assert sid


async def test_staff_consent_policy_gate_and_scoring_is_not_consent(db, world) -> None:
    await ch.revoke_all_approved(db, world.admin)
    async with api(world.t1) as c1:
        assert (await c1.put(f"{T}/staff-consent", json={"acknowledged": True, "policyVersion": "x", "policySha256": "0" * 64})).status_code == 409
        assert (await c1.post(f"{T}/staff-consent/decline")).status_code == 409
    assert (await db.execute(text("SELECT count(*) FROM training_staff_consents WHERE user_id=:u"), {"u": world.t1.id})).scalar() == 0
    assert await pol.staff_consent_effective(db, world.t1.id) is False


# =============================================================== historical data is never touched

async def test_historical_recordings_never_enter_training_data_by_themselves(db, world, policy) -> None:
    before = await ch.counts(db, "training_samples", "training_consents", "training_review_claims")
    old = [ch.new_submission(db, world.s1, submitted_at=datetime.now(UTC) - timedelta(days=200)) for _ in range(3)]
    await db.commit()
    async with api(world.s1) as s, api(world.t1) as t:
        for x in old:
            assert (await s.get(f"{S}/{x.id}/training-consent")).json()["consent"] == "none"
        assert not await queue(t)
        rows = (await s.get("/api/v1/speaking/training-consents")).json()
        assert all(r["consent"] == "none" and r["can_consent"] is False and "recorded_before_policy_approval" in r["reasons"] for r in rows if r["submission_id"] in {str(x.id) for x in old})
    assert await ch.counts(db, "training_samples", "training_consents", "training_review_claims") == before
