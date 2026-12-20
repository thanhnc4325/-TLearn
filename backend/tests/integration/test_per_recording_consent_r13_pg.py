"""Round 13: EXPLICIT per-recording consent -> Teacher-review queue, on a scratch PostgreSQL, with the REAL `training_student_capture_time()` (a verified, sealed capture proof written through the real
capture triggers), the real policy / adult / consent services and the real database triggers. Synthetic users only. Automatic submission stays OFF in every test here.

What this proves: a recording reaches the Teacher queue only when the student explicitly acknowledged the CURRENT approved policy text (version + SHA-256) for THAT recording, the account is an attested adult, the
capture time is trusted, and it was recorded after the policy approval. A login-level "AI training" consent never routes anything by itself. It does NOT prove who is speaking (SPEAKER_UNVERIFIED)."""
import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest
from conftest import SCRATCH
from sqlalchemy import select, text

import consent_helpers as ch
from app.core import config
from app.models.enums import UserRole
from app.models.training_data import TrainingSample
from app.models.training_governance import SubmissionEvent
from app.services.capture import service as capsvc
from app.services.speaking.exact_scoring import build_breakdown
from app.services.storage_service import storage_service
from app.services.training_data import student_consent_service as consent
from app.services.training_data.domain import DomainError
from tests.integration.test_capture_sessions_pg import attest, blob, session

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
REF = "You may call me by my first name."
HYP = "you make call me by my foot lame"
RAW = {"content": 30, "grammar": 20, "vocabulary": 15, "fluency": 10}


@pytest.fixture(autouse=True)
async def _wire(db, tmp_path, monkeypatch):
    s = config.get_settings()
    monkeypatch.setattr(s, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(storage_service, "base_dir", tmp_path / "chunks")
    monkeypatch.setattr(s, "training_auto_submission_enabled", False)        # the explicit path must work (and be the only path) with automatic submission OFF
    if (await db.execute(text("select obj_description('training_student_capture_time(uuid)'::regprocedure)"))).scalar():
        pytest.skip("this scratch database carries the SCRATCH-ONLY stand-in function; these tests need the real D9 function")


async def world(db, make_user):
    admin = await ch.make_admin(db, make_user)
    await ch.revoke_all_approved(db, admin)
    return SimpleNamespace(admin=admin, student=await make_user(UserRole.STUDENT), other=await make_user(UserRole.STUDENT), teacher=await make_user(UserRole.TEACHER))


async def recording(db, student, *, capture=True):
    """A COMPLETED, scored recording; with `capture` a verified + SEALED capture proof exists (written through the real triggers), so the real D9 function returns a database time."""
    sub = ch.new_submission(db, student, transcript=HYP)
    b = build_breakdown(reference_text=REF, transcript_text=HYP, raw_rubric_scores=RAW)
    items = [{"category": c, "score": v, "max_score": m, "feedback": "ok"} for c, v, m in (("content", 30, 40), ("grammar", 20, 25), ("vocabulary", 15, 20), ("fluency", 10, 15))]
    sub.evaluation = {"overall_score": b.final_score, "max_score": 100, "rubric_breakdown": items, "overall_feedback": "ok", "grammar_notes": [], "vocabulary_notes": [],
                      "fluency_notes": [], "corrected_version": "x", "strengths": [], "suggestions": [], "scoring": json.loads(b.model_dump_json())}
    await db.commit()
    if capture:
        sid = await session(db, student)
        for seq in range(3):
            await capsvc.ingest_chunk(db, SimpleNamespace(id=student.id, role=student.role, is_active=True), sid, seq, blob(3000))
            await asyncio.sleep(0.15)
        await attest(db, sid, sub.id, student, ms=2000)
        await db.commit()
    return sub


async def ready(db, w, *, adult=True, standing=False):
    """Policy approved FIRST, then the recording is captured (a recording made before the approval can never be offered).
    standing=True: the approved policy also permits the STANDING (automatic) participation route (G-10, migration k9h4f6a8c0d2);
    only the test that exercises automatic submission needs it, the explicit per-recording route never does."""
    p = await ch.approve_policy(db, w.admin, standing=standing)
    if adult:
        await ch.ensure_adult(db, w.admin, w.student)
    return p


async def grant(db, user, sub, p, **kw):
    return await consent.grant(db, user=user, submission_id=sub.id, acknowledged=kw.get("ack", True), policy_version=kw.get("version", p.version), policy_sha256=kw.get("sha", p.text_sha256))


async def samples(db, sub):
    return (await db.scalars(select(TrainingSample).where(TrainingSample.source_record_id == sub.id))).all()


async def n_consents(db, sub):
    return (await db.execute(text("select count(*) from training_consents where source_record_id = :s"), {"s": sub.id})).scalar_one()


async def test_an_explicit_consent_puts_the_recording_in_the_teacher_queue_with_the_reference_answer_and_an_audit_event(db, make_user):
    w = await world(db, make_user)
    p = await ready(db, w)
    sub = await recording(db, w.student)
    before = await consent.status(db, user=w.student, submission_id=sub.id)
    assert before["consent"] == "none" and before["eligibility"]["can_consent"] is True and before["processing"]["state"] == "not_shared"
    assert before["policy"]["sha256"] == p.text_sha256 and before["policy"]["approved_for_use"] is True       # the exact text the student must see and acknowledge
    out = await grant(db, w.student, sub, p)
    assert out["consent"] == "granted" and out["consent_effective"] is True and out["processing"]["state"] == "awaiting_review"
    [s] = await samples(db, sub)
    assert s.status.value == "pending_teacher_review"
    assert s.context["reference_text"] == REF and s.context["scoring_version"] and s.context["policy_version"] == p.version     # the Teacher sees the reference answer
    assert s.ai_evaluation["overall_score"] == sub.evaluation["overall_score"]                                              # the AI result is copied unchanged, as an immutable original
    [ev] = (await db.scalars(select(SubmissionEvent).where(SubmissionEvent.source_record_id == sub.id, SubmissionEvent.event_type == "student_submitted"))).all()
    assert ev.actor_kind == "student" and ev.actor_user_id == w.student.id
    assert ev.detail["mode"] == "explicit_per_recording_consent" and ev.detail["policy_sha256"] == p.text_sha256 and ev.detail["capture_basis"] == "trusted_capture_time" and ev.detail["captured_at"]
    again = await grant(db, w.student, sub, p)                                                                             # a double click / retry: nothing new is created
    assert again["consent"] == "granted"
    assert len(await samples(db, sub)) == 1 and await n_consents(db, sub) == 1
    n_events = (await db.execute(text("select count(*) from training_submission_events where source_record_id = :s and event_type = 'student_submitted'"), {"s": sub.id})).scalar_one()
    assert n_events == 1


async def test_a_recording_is_not_offered_to_the_review_queue_without_both_account_consents(db, make_user):
    """Master brief 2026-12-10: the student sees WHY, nothing is stored, and nothing is granted on the student's behalf."""
    from app.services import consent_service as login

    w = await world(db, make_user)
    p = await ready(db, w)
    sub = await recording(db, w.student)
    for t, reason in ((login.TRAINING, "ai_training_consent_not_effective"), (login.SERVICE, "service_consent_not_effective")):
        await login.withdraw(db, w.student, t, "test")
        st = await consent.status(db, user=w.student, submission_id=sub.id)
        assert st["eligibility"] == {"can_consent": False, "reasons": [reason]}
        with pytest.raises(DomainError) as e:
            await grant(db, w.student, sub, p)
        assert e.value.code == "not_eligible" and reason in e.value.message
        assert await n_consents(db, sub) == 0 and await samples(db, sub) == []
        await login.record(db, w.student, t, "granted", "login")
        await db.commit()
    await grant(db, w.student, sub, p)
    assert len(await samples(db, sub)) == 1


async def test_nothing_is_routed_without_an_explicit_acknowledgement_of_the_exact_policy(db, make_user):
    w = await world(db, make_user)
    p = await ready(db, w)
    sub = await recording(db, w.student)
    for kw, code in (({"ack": False}, "policy_mismatch"), ({"version": "no-such-version"}, "policy_mismatch"), ({"sha": "0" * 64}, "policy_mismatch")):
        with pytest.raises(DomainError) as e:
            await grant(db, w.student, sub, p, **kw)
        assert e.value.code == code
    assert await n_consents(db, sub) == 0 and await samples(db, sub) == []
    st = await consent.status(db, user=w.student, submission_id=sub.id)
    assert st["consent"] == "none" and st["consent_effective"] is False


async def test_the_login_level_ai_training_consent_never_routes_a_recording(db, make_user):
    """service_processing / ai_training at login are a willingness, not a per-recording consent: with both effective and automatic submission OFF the recording stays out of the queue."""
    from app.services import consent_service as login

    w = await world(db, make_user)
    await ready(db, w)
    sub = await recording(db, w.student)
    for t in login.TYPES:
        await login.record(db, w.student, t, "granted", "login")
    await db.commit()
    assert (await login.state(db, w.student))["complete"] is True
    st = await consent.status(db, user=w.student, submission_id=sub.id)
    assert st["consent"] == "none" and st["consent_effective"] is False and st["processing"]["state"] == "not_shared"
    assert await samples(db, sub) == [] and await n_consents(db, sub) == 0
    from app.services.training_data import auto_submission_service as auto
    assert (await auto.submit_if_eligible(db, sub.id))["reason"] == "feature_off"


async def test_every_missing_requirement_fails_closed(db, make_user):
    w = await world(db, make_user)
    # no approved policy at all
    sub0 = await recording(db, w.student)
    with pytest.raises(DomainError) as e:
        await consent.grant(db, user=w.student, submission_id=sub0.id, acknowledged=True, policy_version="x", policy_sha256="0" * 64)
    assert e.value.code == "policy_not_approved"
    p = await ready(db, w, adult=False)
    # not an attested adult
    sub = await recording(db, w.student)
    with pytest.raises(DomainError) as e:
        await grant(db, w.student, sub, p)
    assert e.value.code == "adult_not_verified"
    await ch.ensure_adult(db, w.admin, w.student)
    # no trusted capture time (a classic upload: no verified, sealed proof)
    classic = await recording(db, w.student, capture=False)
    with pytest.raises(DomainError) as e:
        await grant(db, w.student, classic, p)
    assert e.value.code == "capture_time_untrusted"
    # recorded BEFORE the policy was approved (the capture belongs to a session issued before the approval)
    sub_old = await recording(db, w.student)
    p2 = await ch.approve_policy(db, w.admin)                          # a newer approval makes the earlier capture predate the approved policy
    with pytest.raises(DomainError) as e:
        await grant(db, w.student, sub_old, p2)
    assert e.value.code == "recorded_before_policy_approval"
    # another student's recording, a teacher
    sub_ok = await recording(db, w.student)
    with pytest.raises(DomainError) as e:
        await grant(db, w.other, sub_ok, p2)
    assert e.value.code == "not_found"
    with pytest.raises(DomainError) as e:
        await grant(db, w.teacher, sub_ok, p2)
    assert e.value.code == "forbidden"
    for s in (sub0, sub, classic, sub_old, sub_ok):
        assert await samples(db, s) == [] and await n_consents(db, s) == 0


async def test_a_granted_consent_without_a_sample_is_repaired_by_the_next_grant_not_ignored(db, make_user):
    """Earlier the consent was committed before the sample: a failure in between left it granted but never routed, and the 'already effective' shortcut never repaired it."""
    from app.models.enums import TrainingConsentStatus
    from app.services.training_data import service as svc

    w = await world(db, make_user)
    p = await ready(db, w)
    sub = await recording(db, w.student)
    await svc.record_consent(db, user=w.student, submission_id=sub.id, status=TrainingConsentStatus.GRANTED, policy_version=p.version, policy_text_sha256=p.text_sha256, owner_id=w.student.id)
    assert await samples(db, sub) == []
    await grant(db, w.student, sub, p)
    assert len(await samples(db, sub)) == 1 and await n_consents(db, sub) == 1


async def test_withdrawal_is_final_and_a_new_policy_version_requires_a_new_explicit_consent(db, make_user):
    w = await world(db, make_user)
    p = await ready(db, w)
    sub, sub2 = await recording(db, w.student), None
    await grant(db, w.student, sub, p)
    p2 = await ch.approve_policy(db, w.admin)                          # supersedes p: the consent given under p is no longer effective
    st = await consent.status(db, user=w.student, submission_id=sub.id)
    assert st["consent"] == "granted" and st["consent_effective"] is False and st["needs_reconfirmation"] is True
    out = await consent.withdraw(db, user=w.student, submission_id=sub.id)
    assert out["consent"] == "withdrawn" and out["sample_status"] == "withdrawn"
    with pytest.raises(DomainError) as e:
        await consent.grant(db, user=w.student, submission_id=sub.id, acknowledged=True, policy_version=p2.version, policy_sha256=p2.text_sha256)
    assert e.value.code == "already_withdrawn"
    assert len(await samples(db, sub)) == 1 and sub2 is None
    hist = await consent.history(db, user=w.student, submission_id=sub.id)
    assert [h["consent"] for h in hist] == ["granted", "withdrawn"]       # append-only history of both decisions


async def participation_check(db, sub):
    from app.services.training_data import ingestion_service as ing

    [s] = await samples(db, sub)
    res = await ing.evaluate(db, sample_id=s.id, version_id=None)
    return next(c for c in res["checks"] if c["id"] == "participation_effective")


async def test_ingestion_accepts_the_explicit_per_recording_route_and_still_refuses_every_other_case(db, make_user):
    """Found by the Round 13 browser run: ingestion demanded the STANDING participation, so a student who consented explicitly for one recording (and never joined the standing programme) could not be ingested.
    The gate now accepts the standing participation OR the explicit route (audit event by the owner), never when the standing decision was withdrawn, and never replaces the per-recording consent check itself."""
    from app.services.training_data import participation_service as part

    w = await world(db, make_user)
    p = await ready(db, w, standing=True)   # G-10: the automatic route below needs a policy that permits standing participation
    sub = await recording(db, w.student)
    await grant(db, w.student, sub, p)
    c = await participation_check(db, sub)
    assert c["ok"] is True and c["detail"] == "explicit per-recording consent"            # declined / never joined the standing programme, but explicit for THIS recording
    # a sample that entered WITHOUT the student's explicit event (e.g. rows written by something else) does not get the explicit route
    # the SAME student who never joined: a later "declined" standing decision does not block the explicit route
    await part.decline(db, user=w.student)
    assert (await participation_check(db, sub))["ok"] is True
    # a sample that entered through the AUTOMATIC route (no explicit event) keeps needing the standing participation: once that is withdrawn, ingestion is refused
    s2 = config.get_settings()
    s2.training_auto_submission_enabled = True
    try:
        from app.services.training_data import auto_submission_service as auto
        auto_sub = await recording(db, w.other)
        await ch.ensure_adult(db, w.admin, w.other)
        await part.grant(db, user=w.other, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="settings")
        await ch.grant_login_consents(db, w.other)   # E2E (2026-12-09): the automatic route also needs both of the student's own login consents
        assert (await auto.submit_if_eligible(db, auto_sub.id))["outcome"] == "submitted"
    finally:
        s2.training_auto_submission_enabled = False
    assert (await participation_check(db, auto_sub))["detail"] == "standing participation"
    await part.withdraw(db, user=w.other)
    assert (await participation_check(db, auto_sub))["ok"] is False
    # withdrawing the standing participation withdraws the per-recording consent too: the explicit route cannot outlive it
    third = await recording(db, w.student)
    await consent.grant(db, user=w.student, submission_id=third.id, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256)
    assert (await participation_check(db, third))["ok"] is True
    await part.grant(db, user=w.student, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256)
    await part.withdraw(db, user=w.student)
    other = third
    c2 = await participation_check(db, other)
    assert c2["ok"] is False
    from app.services.training_data import ingestion_service as ing
    [so] = await samples(db, other)
    res = await ing.evaluate(db, sample_id=so.id, version_id=None)
    assert "consent_effective" in res["failed"] and "participation_effective" in res["failed"] and res["eligible"] is False


async def pol_current(db):
    from app.services.training_data import policy_service as pol
    return await pol.current_policy(db, "student")


async def test_withdrawing_the_login_level_ai_training_consent_blocks_training_use_but_keeps_the_teacher_review_consent(db, make_user):
    """Round 14 (owner decisions A/C): purposes are SEPARATE. Round 13 cascaded an AI-training withdrawal into the per-recording Teacher-Review consents; that mixed the purposes and was
    reversed. Now the Teacher-Review consent stays in force and every TRAINING use is refused instead (ingestion check `ai_training_consent`). Withdrawing service processing touches
    neither; another student's consents are never touched."""
    from app.services import consent_service as login
    from app.services.training_data import ingestion_service as ing
    from app.services.training_data import service as svc

    w = await world(db, make_user)
    p = await ready(db, w)
    await ch.ensure_adult(db, w.admin, w.other)
    mine, theirs = await recording(db, w.student), await recording(db, w.other)
    for sub, who in ((mine, w.student), (theirs, w.other)):
        await grant(db, who, sub, p)
    for t in login.TYPES:
        await login.record(db, w.student, t, "granted", "login")
    await db.commit()
    [sm] = await samples(db, mine)
    assert "ai_training_consent" not in (await ing.evaluate(db, sample_id=sm.id, version_id=None))["failed"]
    await login.withdraw(db, w.student, login.SERVICE, "test")                         # a different purpose: nothing changes for the recordings
    assert await svc.effective_consent_granted(db, mine.id)
    out = await login.withdraw(db, w.student, login.TRAINING, "no longer wanted")
    assert [c for c in out["consents"] if c["type"] == login.TRAINING][0]["status"] == "withdrawn"
    assert (await ch.latest_consent(db, mine.id)).status.value == "granted" and await svc.effective_consent_granted(db, mine.id)   # Teacher review still consented
    [sm] = await samples(db, mine)
    assert sm.status.value == "pending_teacher_review"
    assert "ai_training_consent" in (await ing.evaluate(db, sample_id=sm.id, version_id=None))["failed"]                         # but never training
    assert await svc.effective_consent_granted(db, theirs.id)                          # someone else's consent is untouched
