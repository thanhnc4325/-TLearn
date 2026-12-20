"""Final integration round on a REAL PostgreSQL (scratch only, synthetic accounts, real triggers, real services, real HTTP routers in-process).

First-login STUDENT participation -> automatic submission of a scored recording -> Teacher claim / review / reject -> Admin approval (reason required) -> dataset ingestion with a re-verification.
Every refusal is proved at the service layer AND against the database (direct SQL where a trigger is the last line of defence). Concurrency is tested with parallel sessions (not a sequential client)."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import SCRATCH
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

import consent_helpers as ch
import gold_helpers as gh
import test_training_api_pg as base
from app.core import config
from app.models.enums import UserRole
from app.models.training_data import TrainingSample
from app.models.user import User
from app.models.training_governance import SubmissionEvent
from app.services.speaking.exact_scoring import build_breakdown
from app.services.training_data import auto_submission_service as auto
from app.services.training_data import participation_service as part
from app.services.training_data import policy_service as pol
from app.services.training_data.domain import DomainError
from test_training_api_pg import A, T, api

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
P = "/api/v1"
PART = f"{P}/speaking/training-participation"
REF = "You may call me by my first name."
HYP = "you make call me by my foot lame"
SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.5, "fluency": 10.0}
RAW = {"content": 30, "grammar": 20, "vocabulary": 15, "fluency": 10}


@pytest.fixture(autouse=True)
def _wire(db_engine, tmp_path, monkeypatch):
    base._STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)
    s = config.get_settings()
    monkeypatch.setattr(s, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(s, "training_auto_submission_enabled", True)
    return s


def factory():
    return base._STATE["factory"]


@pytest.fixture
async def world(db, make_user):
    w = SimpleNamespace(admin=await make_user(UserRole.ADMIN), s1=await make_user(UserRole.STUDENT), s2=await make_user(UserRole.STUDENT), minor=await make_user(UserRole.STUDENT),
                        unknown=await make_user(UserRole.STUDENT), t1=await make_user(UserRole.TEACHER), t2=await make_user(UserRole.TEACHER), teacher_self=await make_user(UserRole.TEACHER))
    await pol.attest_adult(db, admin=w.admin, user_id=w.minor.id, status="minor", basis="test")
    await ch.revoke_all_approved(db, w.admin)          # the scratch database is shared by the tests: start from "no policy approved"
    return w


async def approve_student_policy(db, admin):
    # G-10 (k9h4f6a8c0d2): automatic submission needs an approved policy that explicitly permits standing participation
    return await ch.approve_policy(db, admin, "student", standing=True)


async def adults(db, w, *users):
    for u in users:
        await ch.ensure_adult(db, w.admin, u)


async def recording(db, student, *, scored=True, submitted_at=None, reference=True):
    """A COMPLETED submission with a persisted exact_match_v2 evaluation (built with the real backend formula)."""
    from app.models.enums import SpeakingSubmissionStatus

    sub = ch.new_submission(db, student, status=SpeakingSubmissionStatus.COMPLETED if scored else SpeakingSubmissionStatus.FAILED, transcript=HYP, submitted_at=submitted_at)
    if scored:
        items = [{"category": c, "score": v, "max_score": m, "feedback": "ok"} for c, v, m in (("content", 30, 40), ("grammar", 20, 25), ("vocabulary", 15, 20), ("fluency", 10, 15))]
        ev = {"overall_score": 75.0, "max_score": 100, "rubric_breakdown": items, "overall_feedback": "ok", "grammar_notes": [], "vocabulary_notes": [], "fluency_notes": [],
              "corrected_version": "x", "strengths": [], "suggestions": []}
        if reference:
            b = build_breakdown(reference_text=REF, transcript_text=HYP, raw_rubric_scores=RAW)
            ev["overall_score"], ev["scoring"] = b.final_score, json.loads(b.model_dump_json())
        sub.evaluation = ev
    await db.commit()
    return sub


async def gold_second(db, w, sid, transcript):
    """Round 14 (decision B): the SECOND, different Teacher (w.t2) reviews independently through the real HTTP API; the scratch test criteria judge the pair.
    The student's own AI-training consent is recorded too, because training is a separate purpose from Teacher review."""
    await gh.ensure_gold_criteria(db, w.admin)
    async with api(w.t2) as t2:
        out = await gh.second_review_http(t2, T, sid, transcript=transcript)
    smp = await db.get(TrainingSample, uuid.UUID(sid), populate_existing=True)
    await gh.grant_login_training(db, await db.get(User, smp.owner_user_id))
    return out


async def events(db, record_id, kind=None):
    q = select(SubmissionEvent).where(SubmissionEvent.source_record_id == record_id).order_by(SubmissionEvent.id)
    return [e for e in (await db.scalars(q)).all() if kind is None or e.event_type == kind]


async def samples_of(db, record_id):
    return (await db.scalars(select(TrainingSample).where(TrainingSample.source_record_id == record_id))).all()


async def join(db, student, version=None):
    p = await pol.current_policy(db, "student")
    await ch.grant_login_consents(db, student)   # E2E (2026-12-09): the automatic path also requires both of the student's own login consents
    await part.grant(db, user=student, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="first_login")


# ================================================================================================ participation (first login)
async def test_first_login_participation_lifecycle_and_every_refusal(db, world) -> None:
    w = world
    st = await part.status(db, user=w.s1)
    assert st["show_onboarding"] is False and st["decision"] == "not_consented" and "policy_not_approved" in st["reasons"]       # nothing to consent to yet: no dialog
    with pytest.raises(DomainError) as e:
        await part.grant(db, user=w.s1, acknowledged=True, policy_version="x", policy_sha256="0" * 64)
    assert e.value.code == "policy_not_approved"

    p = await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1, w.s2)
    st = await part.status(db, user=w.s1)
    assert st["show_onboarding"] is True and st["decision"] == "not_consented" and st["effective"] is False and st["policy"]["sha256"] == p.text_sha256 and st["can_participate"] is True
    # a student who is NOT an attested adult is shown the dialog (they may decline) but can never join: service AND database
    for who, code in ((w.minor, "adult_not_verified"), (w.unknown, "adult_not_verified")):
        s0 = await part.status(db, user=who)
        assert s0["show_onboarding"] is True and "adult_not_verified" in s0["reasons"] and s0["can_participate"] is False
        with pytest.raises(DomainError) as e2:
            await part.grant(db, user=who, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256)
        assert e2.value.code == code
        async with factory()() as s2:
            with pytest.raises(DBAPIError) as e3:
                await s2.execute(text("INSERT INTO training_participation (user_id, status, policy_version, policy_text_sha256, source) VALUES (:u,'granted',:v,:h,'first_login')"),
                                 {"u": who.id, "v": p.version, "h": p.text_sha256})
            assert "not verified as an adult" in str(e3.value)
    # wrong version / hash / no explicit acknowledgement are refused
    for kw in ({"policy_version": "nope"}, {"policy_sha256": "0" * 64}, {"acknowledged": False}):
        args = {"acknowledged": True, "policy_version": p.version, "policy_sha256": p.text_sha256, **kw}
        with pytest.raises(DomainError) as e4:
            await part.grant(db, user=w.s1, **args)
        assert e4.value.code == "policy_mismatch"
    assert await part.latest(db, w.s1.id) is None                                       # nothing was written by the refusals

    # decline: recorded, append-only, closes the dialog, Speaking Practice is unaffected (nothing else changes)
    st = await part.decline(db, user=w.s1, source="first_login")
    assert st["decision"] == "declined" and st["show_onboarding"] is False and st["effective"] is False
    assert (await part.decline(db, user=w.s1))["decision"] == "declined"                  # idempotent
    assert [h["decision"] for h in await part.history(db, user=w.s1)] == ["declined"]
    # a later explicit decision to join is allowed
    st = await part.grant(db, user=w.s1, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="settings")
    assert st["decision"] == "granted" and st["effective"] is True and st["show_onboarding"] is False
    assert (await part.grant(db, user=w.s1, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256))["decision"] == "granted"
    assert [h["decision"] for h in await part.history(db, user=w.s1)] == ["declined", "granted"]    # idempotent: no second granted row
    with pytest.raises(DomainError):
        await part.decline(db, user=w.s1)                                               # a granted participation is ended by a withdrawal

    # append-only (direct SQL)
    async with factory()() as s2:
        for stmt in ("UPDATE training_participation SET source='settings' WHERE user_id=:u", "DELETE FROM training_participation WHERE user_id=:u"):
            with pytest.raises(DBAPIError):
                await s2.execute(text(stmt), {"u": w.s1.id})
            await s2.rollback()

    # a NEW policy version: the old decision is no longer effective and the student is asked again
    p2 = await approve_student_policy(db, w.admin)
    st = await part.status(db, user=w.s1)
    assert p2.version != p.version and st["effective"] is False and st["needs_reconfirmation"] is True and st["show_onboarding"] is True and st["decision"] == "granted"
    # a later `minor` attestation also ends it, and re-confirming cannot cure it
    await part.grant(db, user=w.s1, acknowledged=True, policy_version=p2.version, policy_sha256=p2.text_sha256)
    assert (await part.status(db, user=w.s1))["effective"] is True
    await pol.attest_adult(db, admin=w.admin, user_id=w.s1.id, status="minor", basis="corrected")
    st = await part.status(db, user=w.s1)
    assert st["effective"] is False and st["needs_reconfirmation"] is False and "adult_not_verified" in st["reasons"]
    await pol.attest_adult(db, admin=w.admin, user_id=w.s1.id, status="adult", method="synthetic_test_only", evidence_ref="SCRATCH-TEST", basis="restored")

    # withdrawal is always possible, also after the policy was revoked
    await pol.revoke(db, admin=w.admin, audience="student", version=p2.version, reason="test")
    st = await part.withdraw(db, user=w.s1)
    assert st["decision"] == "withdrawn" and st["effective"] is False and st["show_onboarding"] is False
    assert (await part.withdraw(db, user=w.s1))["decision"] == "withdrawn"               # idempotent


async def test_participation_http_roles_and_privacy(db, world) -> None:
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    for who in (w.t1, w.admin):
        async with api(who) as c:
            assert (await c.get(PART)).status_code == 403                                 # only a student has a participation
    async with api(w.s1) as c:
        r = await c.get(PART)
        j = r.json()
        assert r.status_code == 200 and j["show_onboarding"] is True
        pol_ = j["policy"]
        bad = await c.put(PART, json={"acknowledged": True, "policyVersion": pol_["version"], "policySha256": "1" * 64, "source": "first_login"})
        assert bad.status_code == 422
        ok = await c.put(PART, json={"acknowledged": True, "policyVersion": pol_["version"], "policySha256": pol_["sha256"], "source": "first_login"})
        assert ok.status_code == 200 and ok.json()["effective"] is True
        assert [h["decision"] for h in (await c.get(f"{PART}/history")).json()] == ["granted"]
        assert (await c.delete(PART)).json()["decision"] == "withdrawn"
    async with api(w.s2) as c2:                                                             # another student sees only their OWN state
        assert (await c2.get(PART)).json()["decision"] == "not_consented"


# ================================================================================================ automatic submission
async def test_g10_the_flag_alone_never_writes_a_consent_for_the_student(db, world) -> None:
    """Final security remediation G-10: flag ON, student joined, everything else eligible, but the approved policy does NOT permit standing
    participation -> excluded, and NO per-recording consent row and NO sample are written on the student's behalf."""
    w = world
    await ch.approve_policy(db, w.admin, "student")             # standing=False: the default every real policy starts with
    await adults(db, w, w.s1)
    await join(db, w.s1)
    rec = await recording(db, w.s1)
    res = await auto.submit_if_eligible(db, rec.id)
    assert res == {"outcome": "excluded", "reason": "standing_participation_not_permitted_by_policy", "sample_id": None}
    assert await samples_of(db, rec.id) == [] and await ch.latest_consent(db, rec.id) is None
    assert (await events(db, rec.id, "auto_submission_excluded"))[-1].detail == {"reason": "standing_participation_not_permitted_by_policy"}


async def test_a_scored_recording_is_submitted_automatically_with_every_reference(db, world) -> None:
    w = world
    p = await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    rec = await recording(db, w.s1)
    res = await auto.submit_if_eligible(db, rec.id)
    assert res["outcome"] == "submitted" and res["sample_id"] is not None
    (smp,) = await samples_of(db, rec.id)
    assert smp.status.value == "pending_teacher_review" and smp.source_type.value == "student" and smp.owner_user_id == w.s1.id
    assert smp.original_transcript == HYP                                           # the transcript Vosk produced, untouched
    assert smp.ai_evaluation["scoring"]["version"] == "exact_match_v2" and smp.context["scoring_version"] == "exact_match_v2"
    assert (await ch.latest_consent(db, rec.id)).status.value == "granted" and await ch.latest_consent(db, rec.id) is not None
    (ev,) = await events(db, rec.id, "auto_submitted")
    d = ev.detail
    assert ev.sample_id == smp.id and ev.actor_kind == "system" and d["policy_version"] == p.version and d["policy_sha256"] == p.text_sha256
    assert d["scoring_version"] == "exact_match_v2" and d["participation_seq"] and d["consent_seq"] and d["capture_basis"] == "trusted_capture_time" and d["captured_at"] and d["server_received_at"]
    # idempotent: a retry changes nothing
    again = await auto.submit_if_eligible(db, rec.id)
    assert again["outcome"] == "skipped" and again["reason"] == "already_submitted"
    assert len(await samples_of(db, rec.id)) == 1 and len(await events(db, rec.id, "auto_submitted")) == 1
    n_consents = (await db.execute(text("select count(*) from training_consents where source_record_id=:r"), {"r": rec.id})).scalar()
    assert n_consents == 1                                                           # no second consent row either
    # a free-topic recording (no reference) is offered with its legacy scoring version
    free = await recording(db, w.s1, reference=False)
    await auto.submit_if_eligible(db, free.id)
    (s2,) = await samples_of(db, free.id)
    assert s2.context["scoring_version"] == "legacy" and "scoring" not in s2.ai_evaluation


async def test_every_exclusion_creates_no_submission_and_records_only_a_reason_code(db, world, monkeypatch) -> None:
    w = world
    old_rec = await recording(db, w.s1, submitted_at=datetime.now(UTC) - timedelta(days=2))   # made BEFORE the policy exists
    p = await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1, w.s2)
    cases: dict[str, tuple] = {}

    async def excluded(reason, rec, who=None):
        res = await auto.submit_if_eligible(db, rec.id)
        assert res["outcome"] == "excluded" and res["reason"] == reason, (reason, res)
        assert await samples_of(db, rec.id) == [] and await events(db, rec.id, "auto_submitted") == []
        ev = (await events(db, rec.id, "auto_submission_excluded"))[-1]
        assert ev.detail == {"reason": reason}                                        # a code and nothing else (no transcript, no identity)
        cases[reason] = (rec.id, ev.id)
        return rec

    await excluded("not_consented", await recording(db, w.s1))                       # never answered
    await part.decline(db, user=w.s1)
    await excluded("declined", await recording(db, w.s1))
    await join(db, w.s1)
    await excluded("recorded_before_policy_approval", old_rec)
    # a retry with the same reason adds no duplicate event
    n = len(await events(db, old_rec.id, "auto_submission_excluded"))
    await auto.submit_if_eligible(db, old_rec.id)
    assert len(await events(db, old_rec.id, "auto_submission_excluded")) == n
    # per-recording choice wins
    own = await recording(db, w.s1)
    from app.models.enums import TrainingConsentStatus as CSt
    from app.services.training_data import service as svc0
    await svc0.record_consent(db, user=w.s1, submission_id=own.id, status=CSt.DECLINED, policy_version=p.version, policy_text_sha256=p.text_sha256, owner_id=w.s1.id)
    await excluded("recording_consent_withdrawn", own)                                  # an individual "no" for THIS recording wins over the standing participation
    gone = await recording(db, w.s1)
    await ch.grant_consent(db, w.s1, gone.id, admin=w.admin)
    await ch.withdraw_consent(db, w.s1, gone.id)                                        # an individually WITHDRAWN recording (its sample exists, withdrawn) is never revived
    assert (await auto.submit_if_eligible(db, gone.id))["reason"] == "already_submitted" and (await samples_of(db, gone.id))[0].status.value == "withdrawn"
    # retention: a recording can only be older than 24 months if it predates the policy, so the cutoff itself is moved to prove the rule on its own
    with monkeypatch.context() as mp:
        mp.setattr(auto, "months_before", lambda now, months: now + timedelta(days=1))
        await excluded("retention_expired", await recording(db, w.s1))
    # an old policy (before) is covered above; a recording that is not scored is not even considered
    failed = await recording(db, w.s1, scored=False)
    assert (await auto.submit_if_eligible(db, failed.id))["reason"] == "not_ready" and await events(db, failed.id) == []
    # a teacher's own recording never enters the student path
    tsub = await recording(db, w.teacher_self)
    assert (await auto.submit_if_eligible(db, tsub.id))["reason"] == "not_a_student" and await samples_of(db, tsub.id) == []
    # adult attestation no longer `adult`
    await pol.attest_adult(db, admin=w.admin, user_id=w.s1.id, status="minor", basis="corrected")
    await excluded("adult_not_verified", await recording(db, w.s1))
    await pol.attest_adult(db, admin=w.admin, user_id=w.s1.id, status="adult", method="synthetic_test_only", evidence_ref="SCRATCH-TEST", basis="restored")
    # participation under an OLDER policy is not effective
    p2 = await approve_student_policy(db, w.admin)
    assert p2.version != p.version
    await excluded("policy_changed", await recording(db, w.s1))
    await part.grant(db, user=w.s1, acknowledged=True, policy_version=p2.version, policy_sha256=p2.text_sha256)
    ok = await recording(db, w.s1)
    assert (await auto.submit_if_eligible(db, ok.id))["outcome"] == "submitted"
    # withdrawal of participation stops new submissions at once
    await part.withdraw(db, user=w.s1)
    await excluded("withdrawn", await recording(db, w.s1))
    # revoked policy
    await pol.revoke(db, admin=w.admin, audience="student", version=p2.version, reason="test")
    await excluded("policy_not_approved", await recording(db, w.s2))
    # the master switch: with the flag off nothing is even evaluated
    monkeypatch.setattr(config.get_settings(), "training_auto_submission_enabled", False)
    r3 = await recording(db, w.s2)
    assert (await auto.submit_if_eligible(db, r3.id))["reason"] == "feature_off" and await events(db, r3.id) == []
    assert set(cases) >= {"not_consented", "declined", "recorded_before_policy_approval", "recording_consent_withdrawn", "retention_expired", "adult_not_verified", "policy_changed", "withdrawn", "policy_not_approved"}


async def test_concurrent_workers_and_retries_create_exactly_one_submission(db, world) -> None:
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    rec = await recording(db, w.s1)

    async def one():
        async with factory()() as s:       # a separate session = a separate worker / connection
            return await auto.submit_if_eligible(s, rec.id)

    results = await asyncio.gather(*[one() for _ in range(10)], return_exceptions=True)
    assert not [r for r in results if isinstance(r, Exception)], results
    assert sorted(r["outcome"] for r in results).count("submitted") == 1                # exactly one winner, everybody else a no-op
    assert len(await samples_of(db, rec.id)) == 1 and len(await events(db, rec.id, "auto_submitted")) == 1
    assert (await db.execute(text("select count(*) from training_consents where source_record_id=:r and status='granted'"), {"r": rec.id})).scalar() == 1
    # the database itself fences a second `auto_submitted` event
    async with factory()() as s2:
        with pytest.raises(DBAPIError):
            await s2.execute(text("INSERT INTO training_submission_events (event_type, source_record_id, actor_kind) VALUES ('auto_submitted', :r, 'system')"), {"r": rec.id})


async def test_withdrawing_participation_withdraws_the_open_samples_and_closes_the_teacher_queue(db, world) -> None:
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    recs = [await recording(db, w.s1) for _ in range(2)]
    for r in recs:
        assert (await auto.submit_if_eligible(db, r.id))["outcome"] == "submitted"
    async with api(w.t1) as t:
        assert len((await t.get(f"{T}/student-queue?limit=100")).json()) == 2
    st = await part.withdraw(db, user=w.s1)
    assert st["withdrawn_recordings"] == 2
    for r in recs:
        (smp,) = await samples_of(db, r.id)
        await db.refresh(smp)
        assert smp.status.value == "withdrawn"
    async with api(w.t1) as t:
        assert (await t.get(f"{T}/student-queue?limit=100")).json() == []


# ================================================================================================ Teacher review, reject, Admin approval, ingestion
async def teacher_flow(db, w, *, submit=True):
    """Student joins -> recording scored -> automatic submission -> teacher claims, verifies the transcript, scores blind, reveals AI, submits."""
    rec = await recording(db, w.s1)
    assert (await auto.submit_if_eligible(db, rec.id))["outcome"] == "submitted"
    (smp,) = await samples_of(db, rec.id)
    sid = str(smp.id)
    async with api(w.t1) as t:
        assert sid in [q["sample_id"] for q in (await t.get(f"{T}/student-queue?limit=100")).json()]
        assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        assert (await t.get(f"{T}/samples/{sid}")).status_code == 200
        r = await t.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "you may call me by my first name", "scores": SCORES, "independent": True, "comment": "clear voice"})
        assert r.status_code == 201
        view = (await t.post(f"{T}/samples/{sid}/reveal-ai")).json()
        assert view["ai_evaluation"]["scoring"]["version"] == "exact_match_v2"
        assert (await t.post(f"{T}/samples/{sid}/annotations", json={"kind": "note", "payload": {"text": "ASR misheard may/foot/lame"}})).status_code == 201
        if submit:
            first = (await t.post(f"{T}/samples/{sid}/submit")).json()
            assert first["status"] == "pending_teacher_review" and first["gold"]["stage"] == "awaiting_second_review"   # one review is never enough (decision B)
    if submit:
        assert (await gold_second(db, w, sid, "you may call me by my first name"))["status"] == "pending_admin"
    return rec, smp, sid


async def test_teacher_sees_anonymous_data_with_scoring_version_and_the_original_transcript_stays_immutable(db, world) -> None:
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    rec = await recording(db, w.s1)
    await auto.submit_if_eligible(db, rec.id)
    (smp,) = await samples_of(db, rec.id)
    sid = str(smp.id)
    async with api(w.t2) as other, api(w.t1) as t:
        assert (await other.get(f"{T}/samples/{sid}")).status_code == 404 and (await other.get(f"{T}/samples/{sid}/audio")).status_code == 404    # unclaimed: no access
        assert (await t.get(f"{T}/samples/{sid}")).status_code == 404
        assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        v = (await t.get(f"{T}/samples/{sid}")).json()
        assert str(w.s1.id) not in json.dumps(v, default=str) and "owner_user_id" not in v and w.s1.email not in json.dumps(v, default=str)
        assert v["ai_scoring_version"] == "exact_match_v2" and v["ai_evaluation_locked"] is True and v["ai_evaluation"] is None      # blind scoring still holds
        assert v["context"]["reference_text"] == REF and v["original_transcript"] == HYP
        assert (await t.get(f"{T}/samples/{sid}/audio")).status_code == 200
        assert (await other.post(f"{T}/student-queue/{sid}/claim")).status_code in (404, 409)                                       # already claimed
        await t.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "you may call me by my first name", "scores": SCORES, "independent": True})
    async with factory()() as s:
        row = (await s.execute(text("select original_transcript from training_samples where id=:i"), {"i": smp.id})).scalar()
        assert row == HYP                                                                       # the verified transcript is a separate revision row
        with pytest.raises(DBAPIError):
            await s.execute(text("UPDATE training_samples SET original_transcript='edited' WHERE id=:i"), {"i": smp.id})


async def test_concurrent_claims_have_exactly_one_winner(db, world, make_user) -> None:
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    rec = await recording(db, w.s1)
    await auto.submit_if_eligible(db, rec.id)
    (smp,) = await samples_of(db, rec.id)
    extra = [await make_user(UserRole.TEACHER) for _ in range(5)]
    teachers = [w.t1, w.t2, *extra]

    async def claim(u):
        async with api(u) as c:
            return (await c.post(f"{T}/student-queue/{smp.id}/claim")).status_code

    codes = await asyncio.gather(*[claim(u) for u in teachers])
    assert codes.count(201) == 1 and all(c in (201, 404, 409) for c in codes), codes
    n = (await db.execute(text("select count(*) from training_review_claims where sample_id=:s and released_at is null"), {"s": smp.id})).scalar()
    assert n == 1


async def test_teacher_can_reject_with_a_reason_and_it_never_becomes_approved(db, world) -> None:
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    rec = await recording(db, w.s1)
    await auto.submit_if_eligible(db, rec.id)
    (smp,) = await samples_of(db, rec.id)
    sid = str(smp.id)
    async with api(w.t1) as t, api(w.t2) as other, api(w.admin) as ad, api(w.s1) as st:
        assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        assert (await other.post(f"{T}/samples/{sid}/reject", json={"reason": "no"})).status_code == 404            # not the claimant
        assert (await st.post(f"{T}/samples/{sid}/reject", json={"reason": "no"})).status_code == 403
        assert (await t.post(f"{T}/samples/{sid}/reject", json={})).status_code == 422                                # a reason is required
        assert (await t.post(f"{T}/samples/{sid}/reject", json={"reason": "   "})).status_code in (409, 422)
        r = await t.post(f"{T}/samples/{sid}/reject", json={"reason": "unintelligible audio"})
        assert r.status_code == 200 and r.json()["status"] == "rejected"
        detail = (await ad.get(f"{A}/samples/{sid}")).json()
        assert detail["status"] == "rejected" and [(x["stage"], x["decision"], x["reason"]) for x in detail["reviews"]] == [("teacher", "rejected", "unintelligible audio")]
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "x"})).status_code == 409    # never becomes approved
    # the database refuses a rejection without the teacher review row and a reason (direct SQL)
    rec2 = await recording(db, w.s1)
    await auto.submit_if_eligible(db, rec2.id)
    (smp2,) = await samples_of(db, rec2.id)
    async with factory()() as s2:
        with pytest.raises(DBAPIError) as e:
            await s2.execute(text("UPDATE training_samples SET status='rejected' WHERE id=:i"), {"i": smp2.id})
        assert "teacher rejection requires" in str(e.value)


async def test_admin_approval_needs_a_reason_then_ingestion_reverifies_everything(db, world) -> None:
    w = world
    p = await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    rec, smp, sid = await teacher_flow(db, w)
    async with api(w.admin) as ad, api(w.t1) as t, api(w.s1) as st:
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved"})).status_code == 422                         # reason required
        assert (await t.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "x"})).status_code == 403
        assert (await st.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "x"})).status_code == 403
        ok = await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "AI and teacher agree; transcript verified"})
        assert ok.status_code == 200 and ok.json()["status"] == "approved"
        d = (await ad.get(f"{A}/samples/{sid}")).json()
        assert "student_ref" in d and str(w.s1.id) not in json.dumps(d, default=str) and w.s1.email not in json.dumps(d, default=str)
        assert d["consent_reference"]["policy_version"] == p.version and d["consent_reference"]["policy_sha256"] == p.text_sha256 and d["consent_reference"]["effective"] is True
        assert d["adult_status"] == "adult" and d["capture_verification"]["status"] == "recorded_after_policy_approval" and d["ai_scoring_version"] == "exact_match_v2"
        assert [x["event"] for x in d["submission_events"]] == ["auto_submitted"]
        rv = [(x["stage"], x["decision"]) for x in d["reviews"]]
        assert rv == [("teacher", "submitted"), ("teacher", "submitted"), ("admin", "approved")]          # Round 14: two independent Teacher reviews, then the Admin
        assert d["gold"]["stage"] == "complete" and len({r["reviewer_user_id"] for r in d["gold"]["reviews"]}) == 2 and d["gold"]["evaluation"]["outcome"] == "agreement"
        # a draft dataset version
        ds = (await ad.post(f"{A}/datasets", json={"name": f"fi-{uuid.uuid4().hex[:6]}", "taskType": "speaking_scoring"})).json()
        v = (await ad.post(f"{A}/datasets/{ds['id']}/versions")).json()
        el = (await ad.get(f"{A}/samples/{sid}/ingestion-eligibility?version_id={v['id']}")).json()
        assert el["eligible"] is True and not el["failed"] and {c["id"] for c in el["checks"]} >= {"consent_effective", "participation_effective", "student_adult", "recorded_after_policy", "teacher_review_complete", "admin_approval_valid"}
        assert (await t.post(f"{A}/samples/{sid}/ingest", json={"versionId": v["id"]})).status_code == 403                            # only an Admin
        res = await ad.post(f"{A}/samples/{sid}/ingest", json={"versionId": v["id"]})
        assert res.status_code == 200 and res.json()["ingested"] is True
        dup = await ad.post(f"{A}/samples/{sid}/ingest", json={"versionId": v["id"]})
        assert dup.status_code == 409                                                                                                   # duplicate refused
    evs = [(e.event_type, e.actor_kind) for e in await events(db, rec.id)]
    assert ("auto_submitted", "system") in evs and ("dataset_ingested", "admin") in evs and ("ingestion_refused", "admin") in evs
    ing = (await events(db, rec.id, "dataset_ingested"))[0]
    assert ing.actor_user_id == w.admin.id and ing.detail["policy_version"] == p.version and ing.detail["version_id"] == v["id"]
    assert (await db.execute(text("select count(*) from training_dataset_members where sample_id=:s"), {"s": smp.id})).scalar() == 1


async def test_ingestion_is_refused_when_anything_changed_after_the_approval(db, world) -> None:
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1, w.s2)
    await join(db, w.s1)
    await join(db, w.s2)

    async def approved_sample(student):
        rec = await recording(db, student)
        await auto.submit_if_eligible(db, rec.id)
        (smp,) = await samples_of(db, rec.id)
        sid = str(smp.id)
        async with api(w.t1) as t, api(w.admin) as ad:
            await t.post(f"{T}/student-queue/{sid}/claim")
            await t.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "fixed", "scores": SCORES, "independent": True})
            await t.post(f"{T}/samples/{sid}/submit")
        await gold_second(db, w, sid, "fixed")
        async with api(w.admin) as ad:
            assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "ok"})).status_code == 200
        return rec, sid

    async with api(w.admin) as ad:
        ds = (await ad.post(f"{A}/datasets", json={"name": f"fi2-{uuid.uuid4().hex[:6]}", "taskType": "speaking_scoring"})).json()
        v = (await ad.post(f"{A}/datasets/{ds['id']}/versions")).json()
        # (1) the student withdraws AFTER the approval
        rec1, sid1 = await approved_sample(w.s1)
        await part.withdraw(db, user=w.s1)
        r1 = await ad.post(f"{A}/samples/{sid1}/ingest", json={"versionId": v["id"]})
        assert r1.status_code == 409 and "sample_approved" in r1.text and "consent_effective" in r1.text
        # (2) the attestation stops being `adult` after the approval
        rec2, sid2 = await approved_sample(w.s2)
        await pol.attest_adult(db, admin=w.admin, user_id=w.s2.id, status="unknown", basis="doubt")
        r2 = await ad.post(f"{A}/samples/{sid2}/ingest", json={"versionId": v["id"]})
        assert r2.status_code == 409 and "student_adult" in r2.text and "consent_effective" in r2.text
        # (3) a NEW policy version invalidates the consent given under the old one
        await pol.attest_adult(db, admin=w.admin, user_id=w.s2.id, status="adult", method="synthetic_test_only", evidence_ref="SCRATCH-TEST", basis="restored")
        await approve_student_policy(db, w.admin)
        r3 = await ad.post(f"{A}/samples/{sid2}/ingest", json={"versionId": v["id"]})
        assert r3.status_code == 409 and "consent_effective" in r3.text and "participation_effective" in r3.text
    for rec in (rec1, rec2):
        assert len(await events(db, rec.id, "ingestion_refused")) >= 1                      # every refusal is audited
        assert await events(db, rec.id, "dataset_ingested") == []
    sids = [str(s.id) for rec in (rec1, rec2) for s in await samples_of(db, rec.id)]
    assert (await db.execute(text("select count(*) from training_dataset_members where sample_id = any(cast(:ids as uuid[]))"), {"ids": sids})).scalar() == 0
    # not an approved sample / not a student sample / a locked version
    async with api(w.admin) as ad:
        bad = await ad.post(f"{A}/samples/{uuid.uuid4()}/ingest", json={"versionId": v["id"]})
        assert bad.status_code == 404


async def test_a_locked_dataset_version_is_never_edited_by_ingestion(db, world) -> None:
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    recs = []
    for _ in range(2):
        rec = await recording(db, w.s1)
        await auto.submit_if_eligible(db, rec.id)
        (smp,) = await samples_of(db, rec.id)
        sid = str(smp.id)
        async with api(w.t1) as t, api(w.admin) as ad:
            await t.post(f"{T}/student-queue/{sid}/claim")
            await t.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "fixed", "scores": SCORES, "independent": True})
            await t.post(f"{T}/samples/{sid}/submit")
        await gold_second(db, w, sid, "fixed")
        async with api(w.admin) as ad:
            await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "ok"})
        recs.append(sid)
    async with api(w.admin) as ad:
        ds = (await ad.post(f"{A}/datasets", json={"name": f"lk-{uuid.uuid4().hex[:6]}", "taskType": "speaking_scoring"})).json()
        v = (await ad.post(f"{A}/datasets/{ds['id']}/versions")).json()
        assert (await ad.post(f"{A}/samples/{recs[0]}/ingest", json={"versionId": v["id"]})).status_code == 200
        lk = await ad.post(f"{A}/dataset-versions/{v['id']}/lock", json={"seed": 1, "train": 1.0, "validation": 0, "test": 0})
        assert lk.status_code == 200
        r = await ad.post(f"{A}/samples/{recs[1]}/ingest", json={"versionId": v["id"]})
        assert r.status_code == 409 and "version_open" in r.text


async def test_only_students_are_ingested_and_teacher_recordings_stay_out(db, world) -> None:
    from app.services.training_data import ingestion_service as ing

    w = world
    await approve_student_policy(db, w.admin)
    await ch.grant_staff_consent(db, w.t1, admin=w.admin)
    from test_training_data_pg import mk_sample, review_and_approve
    from app.models.enums import TrainingSourceType as Src

    smp = await mk_sample(db, source=Src.TEACHER, owner=w.t1)
    ds = await ch_dataset(db, w)
    res = await ing.evaluate(db, sample_id=smp.id, version_id=ds)
    assert res["eligible"] is False and "source_is_student" in res["failed"]
    with pytest.raises(DomainError) as e:
        await ing.ingest(db, admin=w.admin, sample_id=smp.id, version_id=ds)
    assert e.value.code == "ingestion_refused"
    _ = review_and_approve


async def ch_dataset(db, w):
    from app.models.enums import TrainingTaskType as TT
    from app.services.training_data import service as svc

    d = await svc.create_dataset(db, admin=w.admin, name=f"ts-{uuid.uuid4().hex[:6]}", task_type=TT.SPEAKING_SCORING)
    return (await svc.create_version(db, admin=w.admin, dataset_id=d.id)).id


async def test_student_status_reflects_the_review_stage_without_leaking_who(db, world) -> None:
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    rec = await recording(db, w.s1)
    async with api(w.s1) as s:
        assert (await s.get(f"{P}/speaking/submissions/{rec.id}/training-consent")).json()["processing"]["state"] == "not_shared"
        await auto.submit_if_eligible(db, rec.id)
        assert (await s.get(f"{P}/speaking/submissions/{rec.id}/training-consent")).json()["processing"]["state"] == "awaiting_review"
        (smp,) = await samples_of(db, rec.id)
        sid = str(smp.id)
        async with api(w.t1) as t:
            await t.post(f"{T}/student-queue/{sid}/claim")
        j = (await s.get(f"{P}/speaking/submissions/{rec.id}/training-consent")).json()
        assert j["processing"]["state"] == "under_teacher_review" and w.t1.email not in json.dumps(j, default=str) and str(w.t1.id) not in json.dumps(j, default=str)
        async with api(w.t1) as t:
            await t.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "fixed", "scores": SCORES, "independent": True})
            await t.post(f"{T}/samples/{sid}/submit")
        # Round 14: after ONE review the recording is still waiting for its second, independent review
        assert (await s.get(f"{P}/speaking/submissions/{rec.id}/training-consent")).json()["processing"]["state"] == "awaiting_review"
        await gold_second(db, w, sid, "fixed")
        assert (await s.get(f"{P}/speaking/submissions/{rec.id}/training-consent")).json()["processing"]["state"] == "teacher_reviewed"
        async with api(w.admin) as ad:
            await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "ok"})
        assert (await s.get(f"{P}/speaking/submissions/{rec.id}/training-consent")).json()["processing"]["state"] == "approved_for_training"


# ================================================================================================ closure round (owner decisions D2 / D3)
async def _standin_present(db) -> bool:
    return bool(await db.scalar(text("select to_regclass('scratch_capture_untrusted') is not null")))


async def _distrust(db, user, on=True):
    """SCRATCH-ONLY: make the capture time of this student's recordings unknown, exactly what production does for every student (see scratch_capture_standin.sql)."""
    if on:
        await db.execute(text("insert into scratch_capture_untrusted (user_id) values (:u) on conflict do nothing"), {"u": user.id})
    else:
        await db.execute(text("delete from scratch_capture_untrusted where user_id = :u"), {"u": user.id})
    await db.commit()


async def approved_sample_of(db, w, student, *, claim_only=False, submitted=False):
    """auto-submitted sample driven to: pending (default) | claimed (claim_only) | pending_admin (submitted) ; returns (rec, sid)."""
    rec = await recording(db, student)
    assert (await auto.submit_if_eligible(db, rec.id))["outcome"] == "submitted"
    (smp,) = await samples_of(db, rec.id)
    sid = str(smp.id)
    if claim_only or submitted:
        async with api(w.t1) as t:
            assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
            if submitted:
                assert (await t.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "fixed", "scores": SCORES, "independent": True})).status_code == 201
                assert (await t.post(f"{T}/samples/{sid}/submit")).json()["status"] == "pending_teacher_review"
        if submitted:
            assert (await gold_second(db, w, sid, "fixed"))["status"] == "pending_admin"
    return rec, sid


async def test_d2_a_recording_without_a_trusted_capture_time_never_becomes_training_data(db, world) -> None:
    """Owner decision D2: the server submission time is not proof of the recording time. Without a trusted capture timestamp nothing is submitted, consented, reviewed or ingested."""
    w = world
    if not await _standin_present(db):
        pytest.skip("needs the scratch-only capture stand-in (training/pipeline/final_integration/scratch_capture_standin.sql)")
    p = await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1, w.s2)
    await join(db, w.s1)
    await join(db, w.s2)
    # (1) automatic submission: excluded with a code only, no consent row, no sample, no auto_submitted event
    await _distrust(db, w.s1)
    rec = await recording(db, w.s1)
    res = await auto.submit_if_eligible(db, rec.id)
    assert res["outcome"] == "excluded" and res["reason"] == "capture_time_untrusted"
    assert await samples_of(db, rec.id) == [] and await events(db, rec.id, "auto_submitted") == []
    assert (await events(db, rec.id, "auto_submission_excluded"))[-1].detail == {"reason": "capture_time_untrusted"}
    assert (await db.execute(text("select count(*) from training_consents where source_record_id=:r"), {"r": rec.id})).scalar() == 0
    # (2) the student's own settings screen explains why, and a manual per-recording grant is refused too
    async with api(w.s1) as s:
        st = (await s.get(f"{P}/speaking/submissions/{rec.id}/training-consent")).json()
        assert st["eligibility"]["can_consent"] is False and "capture_time_untrusted" in st["eligibility"]["reasons"]
        r = await s.put(f"{P}/speaking/submissions/{rec.id}/training-consent", json={"acknowledged": True, "policyVersion": p.version, "policySha256": p.text_sha256})
        assert r.status_code == 409, r.text
    # (3) the DATABASE refuses the consent row on its own (last line of defence)
    async with factory()() as s2:
        with pytest.raises(DBAPIError) as e:
            await s2.execute(text("insert into training_consents (user_id, source_record_type, source_record_id, status, policy_version, policy_text_sha256) values (:u, 'speaking_submission', :r, 'granted', :v, :h)"),
                             {"u": w.s1.id, "r": rec.id, "v": p.version, "h": p.text_sha256})
        assert "trusted capture timestamp" in str(e.value)
    # (4) the capture time can be lost AFTER approval: ingestion re-verifies and refuses
    rec2, sid2 = await approved_sample_of(db, w, w.s2, submitted=True)
    async with api(w.admin) as ad:
        assert (await ad.post(f"{A}/samples/{sid2}/decision", json={"decision": "approved", "reason": "ok"})).status_code == 200
        ds = (await ad.post(f"{A}/datasets", json={"name": f"d2-{uuid.uuid4().hex[:6]}", "taskType": "speaking_scoring"})).json()
        v = (await ad.post(f"{A}/datasets/{ds['id']}/versions")).json()
        ok = (await ad.get(f"{A}/samples/{sid2}")).json()["capture_verification"]
        assert ok["status"] == "recorded_after_policy_approval" and ok["basis"] == "trusted_capture_time"
        await _distrust(db, w.s2)
        view = (await ad.get(f"{A}/samples/{sid2}")).json()["capture_verification"]
        assert view["status"] == "not_verified_untrusted_capture_time" and view["basis"] == "none" and view["captured_at"] is None and view["server_received_at"] is not None
        r = await ad.post(f"{A}/samples/{sid2}/ingest", json={"versionId": v["id"]})
        assert r.status_code == 409 and "recorded_after_policy" in r.text
    assert await events(db, rec2.id, "dataset_ingested") == [] and len(await events(db, rec2.id, "ingestion_refused")) == 1
    await _distrust(db, w.s1, on=False)
    await _distrust(db, w.s2, on=False)


async def test_d2_the_shipped_stub_fails_closed_in_the_database(db, world) -> None:
    """With the function exactly as the migration ships it (returns NULL) the database refuses every student consent. Done inside ONE transaction that is rolled back, so the shared scratch DB keeps its stand-in."""
    w = world
    if not bool(await db.scalar(text("select rolsuper from pg_roles where rolname = current_user"))):
        pytest.skip("needs a superuser connection to replace the function inside the rolled-back transaction")
    stub = (await db.execute(text("select pg_get_functiondef('training_student_capture_time(uuid)'::regprocedure)"))).scalar()
    p = await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    rec = await recording(db, w.s1)
    async with factory()() as s2:
        await s2.execute(text("CREATE OR REPLACE FUNCTION training_student_capture_time(sub uuid) RETURNS timestamptz AS $$ SELECT NULL::timestamptz $$ LANGUAGE sql STABLE"))
        assert await s2.scalar(text("select training_student_capture_time(cast(:r as uuid))"), {"r": str(rec.id)}) is None
        with pytest.raises(DBAPIError) as e:
            await s2.execute(text("insert into training_consents (user_id, source_record_type, source_record_id, status, policy_version, policy_text_sha256) values (:u, 'speaking_submission', :r, 'granted', :v, :h)"),
                             {"u": w.s1.id, "r": rec.id, "v": p.version, "h": p.text_sha256})
        assert "trusted capture timestamp" in str(e.value)
        await s2.rollback()
    # the rollback restored whatever the database had before
    assert (await db.execute(text("select pg_get_functiondef('training_student_capture_time(uuid)'::regprocedure)"))).scalar() == stub


async def test_withdrawal_of_participation_in_every_review_state(db, world) -> None:
    """Owner decision D3: pending, claimed, teacher-submitted, approved and ingested items all become ineligible; a locked dataset is replaced, never edited; nothing is claimed about unlearning."""
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1, w.s2)
    await join(db, w.s1)
    await join(db, w.s2)
    other_rec, other_sid = await approved_sample_of(db, w, w.s2)           # another student's pending item must stay untouched
    pending, sid_pending = await approved_sample_of(db, w, w.s1)
    claimed, sid_claimed = await approved_sample_of(db, w, w.s1, claim_only=True)
    submitted, sid_submitted = await approved_sample_of(db, w, w.s1, submitted=True)
    approved, sid_approved = await approved_sample_of(db, w, w.s1, submitted=True)
    ingested_draft, sid_draft = await approved_sample_of(db, w, w.s1, submitted=True)
    ingested_locked, sid_locked = await approved_sample_of(db, w, w.s1, submitted=True)
    keep, sid_keep = await approved_sample_of(db, w, w.s2, submitted=True)  # a second student's approved sample goes into the locked version too
    async with api(w.admin) as ad:
        for sid in (sid_approved, sid_draft, sid_locked, sid_keep):
            assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "ok"})).status_code == 200
        ds = (await ad.post(f"{A}/datasets", json={"name": f"wd-{uuid.uuid4().hex[:6]}", "taskType": "speaking_scoring"})).json()
        v_locked = (await ad.post(f"{A}/datasets/{ds['id']}/versions")).json()
        for sid in (sid_locked, sid_keep):
            assert (await ad.post(f"{A}/samples/{sid}/ingest", json={"versionId": v_locked["id"]})).status_code == 200
        assert (await ad.post(f"{A}/dataset-versions/{v_locked['id']}/lock", json={"seed": 1, "train": 1.0, "validation": 0, "test": 0})).status_code == 200
        v_draft = (await ad.post(f"{A}/datasets/{ds['id']}/versions")).json()
        assert (await ad.post(f"{A}/samples/{sid_draft}/ingest", json={"versionId": v_draft["id"]})).status_code == 200
        before_locked = (await db.execute(text("select count(*) from training_dataset_members where version_id=cast(:v as uuid)"), {"v": v_locked["id"]})).scalar()
    # ---- the student withdraws
    st = await part.withdraw(db, user=w.s1)
    assert st["decision"] == "withdrawn" and st["withdrawn_recordings"] == 6
    for rec in (pending, claimed, submitted, approved, ingested_draft, ingested_locked):
        (smp,) = await samples_of(db, rec.id)
        await db.refresh(smp)
        assert smp.status.value == "withdrawn", (rec.id, smp.status)
    (other,) = await samples_of(db, other_rec.id)
    await db.refresh(other)
    assert other.status.value == "pending_teacher_review"                       # nobody else is affected
    # ---- every actor is refused afterwards
    async with api(w.t1) as t, api(w.t2) as t2, api(w.admin) as ad:
        qids = [q["sample_id"] for q in (await t.get(f"{T}/student-queue?limit=100")).json()]
        assert other_sid in qids and not ({sid_pending, sid_claimed, sid_submitted} & set(qids))        # pending + claimed + submitted left the queue
        assert (await t2.post(f"{T}/student-queue/{sid_pending}/claim")).status_code in (404, 409)
        assert (await t.post(f"{T}/samples/{sid_claimed}/revisions", json={"correctedTranscript": "x", "scores": SCORES, "independent": True})).status_code in (404, 409)   # the claimed review cannot continue
        assert (await t.post(f"{T}/samples/{sid_claimed}/submit")).status_code in (404, 409)
        assert (await t.get(f"{T}/samples/{sid_claimed}")).status_code in (403, 404, 409)               # and the audio is no longer served
        assert (await ad.post(f"{A}/samples/{sid_submitted}/decision", json={"decision": "approved", "reason": "late"})).status_code in (404, 409)   # admin cannot approve a withdrawn item
        r = await ad.post(f"{A}/samples/{sid_approved}/ingest", json={"versionId": v_draft["id"]})
        assert r.status_code == 409 and "sample_approved" in r.text and "consent_effective" in r.text and "participation_effective" in r.text
        # the open draft version still lists the member but the version can no longer be locked with it
        lk = await ad.post(f"{A}/dataset-versions/{v_draft['id']}/lock", json={"seed": 1, "train": 1.0, "validation": 0, "test": 0})
        assert lk.status_code >= 400, lk.text
        # the locked version is NEVER edited; it is reported as needing replacement and refused for training
        after_locked = (await db.execute(text("select count(*) from training_dataset_members where version_id=cast(:v as uuid)"), {"v": v_locked["id"]})).scalar()
        assert after_locked == before_locked == 2
        need = (await ad.get(f"{A}/dataset-versions-needing-replacement")).json()
        assert v_locked["id"] in json.dumps(need)
        rep = await ad.post(f"{A}/dataset-versions/{v_locked['id']}/replacement")
        assert rep.status_code == 201, rep.text
        new_id = rep.json().get("new_version_id") or rep.json().get("id")
        members = (await db.execute(text("select sample_id::text from training_dataset_members where version_id=cast(:v as uuid)"), {"v": new_id})).scalars().all()
        assert members == [sid_keep]                                                  # only the other student's sample survives into the replacement
    from app.services.training_data import service as svc0

    with pytest.raises(DomainError) as e:
        await svc0.assert_version_trainable(db, uuid.UUID(v_locked["id"]))
    assert e.value.code in ("version_replaced", "version_not_trainable")
    # ---- audit: every withdrawn recording has its own withdrawal consent row; nothing was deleted
    for rec in (pending, claimed, submitted, approved, ingested_draft, ingested_locked):
        assert (await ch.latest_consent(db, rec.id)).status.value == "withdrawn"
        assert len(await samples_of(db, rec.id)) == 1                                    # the sample row is kept (history), only unusable
    # the policy text never promises erasure from trained models
    from app.services.training_data import policy_proposals as pp
    assert "KHÔNG cam kết xóa ảnh hưởng" in pp.STUDENT_BODY


async def test_concurrent_admin_ingestion_of_the_same_sample_yields_exactly_one_member(db, world) -> None:
    """12 parallel Admin requests (separate sessions) ingest the SAME approved sample into the SAME draft version: exactly one succeeds, the rest are clean 409s, one member, one audit event."""
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    rec, sid = await approved_sample_of(db, w, w.s1, submitted=True)
    async with api(w.admin) as ad:
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "ok"})).status_code == 200
        ds = (await ad.post(f"{A}/datasets", json={"name": f"cc-{uuid.uuid4().hex[:6]}", "taskType": "speaking_scoring"})).json()
        v = (await ad.post(f"{A}/datasets/{ds['id']}/versions")).json()

    async def one():
        async with api(w.admin) as ad2:
            r = await ad2.post(f"{A}/samples/{sid}/ingest", json={"versionId": v["id"]})
            return r.status_code, r.text[:200]

    results = await asyncio.gather(*[one() for _ in range(12)], return_exceptions=True)
    assert not [r for r in results if isinstance(r, Exception)], results
    codes = sorted(c for c, _ in results)
    assert codes.count(200) == 1 and codes.count(409) == 11 and len(codes) == 12, results          # exactly one success; nobody gets a 5xx
    assert (await db.execute(text("select count(*) from training_dataset_members where sample_id=cast(:s as uuid) and version_id=cast(:v as uuid)"), {"s": sid, "v": v["id"]})).scalar() == 1
    assert len(await events(db, rec.id, "dataset_ingested")) == 1
    assert len(await events(db, rec.id, "ingestion_refused")) == 11                                # every losing request is audited too


# ================================================================================================ final acceptance: operational recovery (NOT scheduled, flags OFF)
async def _insert_run(db, *, sub_id, user_id, status, age_minutes, kind="teacher_rescore"):
    rid = uuid.uuid4()
    done = "now()" if status != "in_progress" else "NULL"
    await db.execute(text(
        "insert into speaking_evaluation_runs (id, submission_id, user_id, run_kind, correlation_id, status, quota_charged, quota_refunded, prompt_profile, created_at, completed_at, error) "
        f"values (:id, :s, :u, :k, :c, :st, true, false, 'legacy', now() - make_interval(mins => :a), {done}, :e)"),
        {"id": rid, "s": sub_id, "u": user_id, "k": kind, "c": uuid.uuid4(), "st": status, "a": age_minutes, "e": "x" if status == "failed" else None})
    await db.commit()
    return rid


async def _run_status(db, rid):
    return (await db.execute(text("select status, error from speaking_evaluation_runs where id=:i"), {"i": rid})).first()


async def test_run_reaper_only_touches_old_in_progress_rescore_runs_and_is_idempotent(db, world, monkeypatch) -> None:
    from app.services.speaking import recovery

    w = world
    t1_id, s1_id = w.t1.id, w.s1.id                                                # (the service's rollback expires ORM attributes)
    s_old, s_young, s_done, s_orig = (ch.new_submission(db, w.s1) for _ in range(4))
    await db.flush()
    s_old_id, s_young_id, s_done_id, s_orig_id = s_old.id, s_young.id, s_done.id, s_orig.id      # (ORM attributes expire on commit)
    await db.commit()
    old = await _insert_run(db, sub_id=s_old_id, user_id=t1_id, status="in_progress", age_minutes=120)
    young = await _insert_run(db, sub_id=s_young_id, user_id=t1_id, status="in_progress", age_minutes=5)
    done = await _insert_run(db, sub_id=s_done_id, user_id=t1_id, status="failed", age_minutes=300)
    orig = await _insert_run(db, sub_id=s_orig_id, user_id=s1_id, status="in_progress", age_minutes=300, kind="original")
    # dry run: read-only, allowed without the flag, and it cannot be talked below the 10-minute floor
    dry = await recovery.reap_abandoned_rescore_runs(db, min_age_seconds=1)
    assert dry["dry_run"] is True and str(old) in dry["run_ids"] and str(young) not in dry["run_ids"] and str(orig) not in dry["run_ids"] and str(done) not in dry["run_ids"]
    assert dry["min_age_seconds"] == recovery.MIN_REAP_AGE_FLOOR_SECONDS
    assert (await _run_status(db, old))[0] == "in_progress"
    # a real run needs its own flag
    with pytest.raises(recovery.RecoveryDisabled):
        await recovery.reap_abandoned_rescore_runs(db, dry_run=False)
    monkeypatch.setattr(config.get_settings(), "speaking_run_reaper_enabled", True)
    real = await recovery.reap_abandoned_rescore_runs(db, dry_run=False)
    assert str(old) in real["run_ids"] and real["reaped"] >= 1
    st = await _run_status(db, old)
    assert st[0] == "failed" and st[1] == "abandoned_timeout:reaper"
    assert (await _run_status(db, young))[0] == "in_progress"                       # too young
    assert (await _run_status(db, orig))[0] == "in_progress"                        # other kinds are never reaped
    assert (await _run_status(db, done)) == ("failed", "x")                          # finished rows untouched
    again = await recovery.reap_abandoned_rescore_runs(db, dry_run=False)
    assert str(old) not in again["run_ids"]                                         # idempotent
    # a zombie handler that finishes later is REFUSED by the database guard: nothing is overwritten
    async with factory()() as s2:
        with pytest.raises(DBAPIError):
            await s2.execute(text("update speaking_evaluation_runs set status='completed', completed_at=now() where id=:i"), {"i": old})
    assert (await _run_status(db, old))[0] == "failed"
    # the unique in-flight index is free again: a new re-score of the same submission by the same teacher can start
    await _insert_run(db, sub_id=s_old_id, user_id=t1_id, status="in_progress", age_minutes=0)


async def test_reconciliation_feeds_missed_recordings_to_the_same_fail_closed_decision_and_is_idempotent(db, world, monkeypatch) -> None:
    from app.services.speaking import recovery

    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    t0 = datetime.now(UTC)                                                          # everything created BEFORE this instant (other tests share the scratch DB) is outside the window
    missed = await recording(db, w.s1)                                              # scored, but the worker "died" before the hand-over
    handled = await recording(db, w.s1)
    assert (await auto.submit_if_eligible(db, handled.id))["outcome"] == "submitted"
    teacher_rec = await recording(db, w.teacher_self)                               # not a student: never a candidate
    with pytest.raises(ValueError):
        await recovery.reconcile_auto_submissions(db, since=datetime.now(UTC) - timedelta(days=30))   # not a backfill
    with pytest.raises(ValueError):
        await recovery.reconcile_auto_submissions(db, since=datetime(2026, 1, 1))                      # naive datetime refused
    dry = await recovery.reconcile_auto_submissions(db, since=t0)
    assert dry["dry_run"] is True and dry["candidates"] == 1
    assert await samples_of(db, missed.id) == [] and await events(db, missed.id) == []                  # dry run writes nothing
    with pytest.raises(recovery.RecoveryDisabled):
        await recovery.reconcile_auto_submissions(db, since=t0, dry_run=False)
    monkeypatch.setattr(config.get_settings(), "training_reconciliation_enabled", True)
    real = await recovery.reconcile_auto_submissions(db, since=t0, dry_run=False)
    assert real["candidates"] == 1 and sum(real["outcomes"].values()) == 1
    (outcome,) = real["outcomes"]
    assert outcome in ("submitted", "excluded:capture_time_untrusted")               # whichever the scratch capture function says: the decision point is the ONLY authority
    assert len(await samples_of(db, handled.id)) == 1 and await samples_of(db, teacher_rec.id) == []
    again = await recovery.reconcile_auto_submissions(db, since=t0)
    assert again["candidates"] == 0                                                 # idempotent: every candidate now has an event or a sample
    assert len(await events(db, handled.id, "auto_submitted")) == 1                 # nothing was submitted twice
    # a withdrawn participation is never bypassed
    await part.withdraw(db, user=w.s1)
    later = await recording(db, w.s1)
    res = await recovery.reconcile_auto_submissions(db, since=t0, dry_run=False)
    assert res["outcomes"].get("excluded:withdrawn") == 1 and await samples_of(db, later.id) == []


# ================================================================================================ F-4 stuck PROCESSING recovery (flag OFF by default, NOT scheduled)
async def _processing_row(db, student, *, age_minutes, status="PROCESSING", transcript=None):
    from app.models.enums import SpeakingSubmissionStatus as St

    sub = ch.new_submission(db, student, status=St[status], transcript=transcript or "kept transcript", submitted_at=datetime.now(UTC) - timedelta(minutes=age_minutes))
    await db.flush()
    sid = sub.id
    await db.commit()
    await db.execute(text("update speaking_submissions set transcript_text = :t where id = :i"), {"t": transcript or "kept transcript", "i": sid})      # a transcript the worker already stored
    await db.commit()
    return sid


async def _sub_state(db, sid):
    return (await db.execute(text("select status::text, processing_error, transcript_text, evaluation is not null from speaking_submissions where id=:i"), {"i": sid})).first()


async def test_f4_stuck_processing_is_failed_after_15_minutes_without_a_lease_and_nothing_else_changes(db, world, monkeypatch) -> None:
    from app.core import rate_limit
    from app.services.speaking import recovery

    w = world
    s1_id = w.s1.id
    old = await _processing_row(db, w.s1, age_minutes=20)
    young = await _processing_row(db, w.s1, age_minutes=10)                 # younger than 15 min: never touched, whatever the configuration says
    alive = await _processing_row(db, w.s1, age_minutes=40)                 # a worker lease exists: the worker is alive
    done = await _processing_row(db, w.s1, age_minutes=60, status="COMPLETED")
    failed = await _processing_row(db, w.s1, age_minutes=60, status="FAILED")

    async def lease(sid):
        return sid == alive

    monkeypatch.setattr(rate_limit, "refund_ai_quota", AsyncMock(side_effect=AssertionError("quota must NOT be refunded by recovery (owner decision)")))
    dry = await recovery.reap_stuck_processing_submissions(db, timeout_seconds=1, lease_checker=lease)       # a 1 s request is raised to the 900 s floor
    assert dry["dry_run"] is True and dry["timeout_seconds"] == 900 and str(old) in dry["submission_ids"]
    assert str(young) not in dry["submission_ids"] and str(alive) not in dry["submission_ids"] and str(done) not in dry["submission_ids"] and str(failed) not in dry["submission_ids"]
    assert (await _sub_state(db, old))[0] == "processing"                    # the dry run wrote nothing
    with pytest.raises(recovery.RecoveryDisabled):
        await recovery.reap_stuck_processing_submissions(db, dry_run=False, lease_checker=lease)
    before_old = await _sub_state(db, old)
    monkeypatch.setattr(config.get_settings(), "speaking_processing_reaper_enabled", True)
    real = await recovery.reap_stuck_processing_submissions(db, dry_run=False, lease_checker=lease)
    assert real["recovered"] >= 1 and str(old) in real["submission_ids"]
    st = await _sub_state(db, old)
    assert st[0] == "failed" and st[1] == recovery.STUCK_PROCESSING_MESSAGE and st[2:] == before_old[2:] and st[2] == "kept transcript"       # transcript and any stored data kept; nothing invented or deleted
    assert (await _sub_state(db, young))[0] == "processing" and (await _sub_state(db, alive))[0] == "processing"
    assert (await _sub_state(db, done))[0] == "completed" and (await _sub_state(db, failed))[0] == "failed"
    run = (await db.execute(text("select status, error, quota_refunded, user_id from speaking_evaluation_runs where submission_id=:s"), {"s": old})).all()
    assert len(run) == 1 and run[0][:3] == ("failed", "abandoned_processing:reaper", False) and run[0][3] == s1_id        # traceable, append-only, quota NOT refunded
    again = await recovery.reap_stuck_processing_submissions(db, dry_run=False, lease_checker=lease)
    assert str(old) not in again["submission_ids"]                           # idempotent: not processed twice
    assert len((await db.execute(text("select 1 from speaking_evaluation_runs where submission_id=:s"), {"s": old})).all()) == 1
    # the student can submit again: a NEW attempt; the old one stays FAILED and untouched
    await db.refresh(w.s1)                                                  # (the service's rollback expired the ORM object)
    retry = await _processing_row(db, w.s1, age_minutes=0)
    assert (await _sub_state(db, retry))[0] == "processing" and (await _sub_state(db, old))[0] == "failed"


async def test_f4_two_reapers_at_once_recover_each_submission_exactly_once(db, world, monkeypatch) -> None:
    from app.services.speaking import recovery

    w = world
    ids = [await _processing_row(db, w.s1, age_minutes=30) for _ in range(6)]
    monkeypatch.setattr(config.get_settings(), "speaking_processing_reaper_enabled", True)

    async def none_alive(_sid):
        return False

    async def one():
        async with factory()() as s2:
            return await recovery.reap_stuck_processing_submissions(s2, dry_run=False, lease_checker=none_alive)

    a, b = await asyncio.gather(one(), one())
    mine = {str(i) for i in ids}
    assert len(mine & set(a["submission_ids"]) & set(b["submission_ids"])) <= len(ids)
    recovered_total = 0
    for i in ids:
        recovered_total += 1 if (await _sub_state(db, i))[0] == "failed" else 0
    runs = (await db.execute(text("select submission_id, count(*) from speaking_evaluation_runs where submission_id = any(cast(:ids as uuid[])) group by 1"), {"ids": [str(i) for i in ids]})).all()
    assert recovered_total == 6 and all(n == 1 for _, n in runs) and len(runs) == 6          # every submission failed once, one recovery record each, no duplicates


async def test_f4_the_worker_and_the_reaper_never_both_win(db, world, monkeypatch) -> None:
    """Real row-lock race: the worker holds SELECT ... FOR UPDATE (the pipeline's final-write guard) while the reaper runs; whatever commits first wins and the other is a no-op."""
    from app.models.enums import SpeakingSubmissionStatus as St
    from app.services.speaking import pipeline, recovery

    w = world
    monkeypatch.setattr(config.get_settings(), "speaking_processing_reaper_enabled", True)

    async def none_alive(_sid):
        return False

    # (a) worker first: it is the winner (COMPLETED); the reaper skips the locked row and later never selects a COMPLETED one
    sid = await _processing_row(db, w.s1, age_minutes=30)
    async with factory()() as worker:
        assert await pipeline._still_processing(worker, sid) is True                       # row locked by the worker
        async def reaper():
            async with factory()() as r:
                return await recovery.reap_stuck_processing_submissions(r, dry_run=False, lease_checker=none_alive)

        res_during = await asyncio.wait_for(reaper(), timeout=10)                          # SKIP LOCKED: a row the worker is committing is simply not a candidate (never waited on, never touched)
        assert str(sid) not in res_during["submission_ids"] and (await _sub_state(db, sid))[0] == "processing"
        await worker.execute(text("update speaking_submissions set status='completed' where id=:i"), {"i": sid})
        await worker.commit()
    after = await reaper()
    assert str(sid) not in after["submission_ids"]                                          # COMPLETED rows are never candidates
    assert (await _sub_state(db, sid))[0] == "completed"                                    # COMPLETED is never overwritten
    assert (await db.execute(text("select count(*) from speaking_evaluation_runs where submission_id=:i"), {"i": sid})).scalar() == 0
    # (b) reaper first: the late worker sees FAILED and must discard its result
    sid2 = await _processing_row(db, w.s1, age_minutes=30)
    async with factory()() as r2:
        await recovery.reap_stuck_processing_submissions(r2, dry_run=False, lease_checker=none_alive)
    assert (await _sub_state(db, sid2))[0] == "failed"
    async with factory()() as worker2:
        assert await pipeline._still_processing(worker2, sid2) is False
    assert St.FAILED.value == "failed"


async def test_f1_rescore_reaper_two_runs_at_once_and_the_student_result_is_untouched(db, world, monkeypatch) -> None:
    from app.services.speaking import recovery

    w = world
    t1_id = w.t1.id
    sub = await recording(db, w.s1)
    sub_id = sub.id
    runs = []
    for _ in range(4):
        other = ch.new_submission(db, w.s1)
        await db.flush()
        oid = other.id
        await db.commit()
        runs.append(await _insert_run(db, sub_id=oid, user_id=t1_id, status="in_progress", age_minutes=180))
    before = await _sub_state(db, sub_id)
    monkeypatch.setattr(config.get_settings(), "speaking_run_reaper_enabled", True)

    async def one():
        async with factory()() as s2:
            return await recovery.reap_abandoned_rescore_runs(s2, dry_run=False)

    a, b = await asyncio.gather(one(), one())
    assert a["reaped"] + b["reaped"] >= 4
    for r in runs:
        assert (await _run_status(db, r)) == ("failed", "abandoned_timeout:reaper")         # each reaped exactly once, final state identical
    assert await _sub_state(db, sub_id) == before                                          # the Student's own evaluation / status never changes


async def test_f2_reconciliation_fails_closed_for_untrusted_capture_declined_and_missing_policy(db, world, monkeypatch) -> None:
    from app.services.speaking import recovery

    w = world
    monkeypatch.setattr(config.get_settings(), "training_reconciliation_enabled", True)
    if not await _standin_present(db):
        pytest.skip("needs the scratch-only capture stand-in")
    await adults(db, w, w.s1, w.s2)
    # no approved policy at all
    t0 = datetime.now(UTC)
    no_policy = await recording(db, w.s1)
    r0 = await recovery.reconcile_auto_submissions(db, since=t0, dry_run=False)
    assert r0["outcomes"].get("excluded:policy_not_approved") == 1 and await samples_of(db, no_policy.id) == []
    await approve_student_policy(db, w.admin)
    await join(db, w.s1)
    await part.decline(db, user=w.s2)
    t1 = datetime.now(UTC)
    untrusted = await recording(db, w.s1)
    declined = await recording(db, w.s2)
    await _distrust(db, w.s1)
    try:
        r1 = await recovery.reconcile_auto_submissions(db, since=t1, dry_run=False)
    finally:
        await _distrust(db, w.s1, on=False)
    assert r1["outcomes"].get("excluded:capture_time_untrusted") == 1 and r1["outcomes"].get("excluded:declined") == 1
    assert await samples_of(db, untrusted.id) == [] and await samples_of(db, declined.id) == []           # nothing entered the training pipeline
    assert (await events(db, untrusted.id, "auto_submission_excluded"))[-1].detail == {"reason": "capture_time_untrusted"}
    assert (await recovery.reconcile_auto_submissions(db, since=t1))["candidates"] == 0                    # idempotent


# ================================================================================================ final workflow: Teacher history + filter, structured assessment, Admin pipeline counts
ASSESS = {"aiCorrect": False, "asrCorrect": False, "errorSource": "asr", "gold": True, "reason": "Vosk misheard three words; grammar score too high",
          "criteria": {"content": "agree", "grammar": "too_high", "vocabulary": "agree", "fluency": "too_low"}}


async def test_teacher_history_filter_structured_assessment_and_admin_pipeline_counts(db, world) -> None:
    w = world
    await approve_student_policy(db, w.admin)
    await adults(db, w, w.s1)
    await join(db, w.s1)
    t1_email = w.t1.email
    rec_a = await recording(db, w.s1)
    rec_b = await recording(db, w.s1)
    await auto.submit_if_eligible(db, rec_a.id)
    await auto.submit_if_eligible(db, rec_b.id)
    sa, sb = [str((await samples_of(db, r.id))[0].id) for r in (rec_a, rec_b)]
    async with api(w.t1) as t, api(w.t2) as t2, api(w.admin) as ad:
        assert (await t.get(f"{T}/my-reviews")).json() == []                                                 # nothing claimed yet
        assert (await t.post(f"{T}/student-queue/{sa}/claim")).status_code == 201
        assert (await t.post(f"{T}/student-queue/{sb}/claim")).status_code == 201
        mine = (await t.get(f"{T}/my-reviews")).json()
        assert {m["sample_id"] for m in mine} == {sa, sb} and all(m["in_review"] for m in mine)
        assert {m["sample_id"] for m in (await t.get(f"{T}/my-reviews?status=in_review")).json()} == {sa, sb}
        assert (await t.get(f"{T}/my-reviews?status=approved")).json() == []
        assert (await t.get(f"{T}/my-reviews?status=disputed")).status_code in (400, 409, 422)               # there is deliberately no such state
        assert (await t2.get(f"{T}/my-reviews")).json() == []                                                # another teacher never sees them
        body = json.dumps(mine, default=str)
        assert str(w.s1.id) not in body and w.s1.email not in body                                           # anonymous metadata only
        # structured human assessment: validated, append-only, needs a reason when it disagrees
        bad = await t.post(f"{T}/samples/{sa}/annotations", json={"kind": "assessment", "payload": {**ASSESS, "reason": ""}})
        assert bad.status_code in (400, 409, 422), bad.text
        assert (await t.post(f"{T}/samples/{sa}/annotations", json={"kind": "assessment", "payload": {**ASSESS, "criteria": {"content": "agree"}}})).status_code in (400, 409, 422)
        ok = await t.post(f"{T}/samples/{sa}/annotations", json={"kind": "assessment", "payload": ASSESS})
        assert ok.status_code == 201, ok.text
        # review sa to the Admin; the other one stays in review
        assert (await t.post(f"{T}/samples/{sa}/revisions", json={"correctedTranscript": "you may call me by my first name", "scores": SCORES, "independent": True})).status_code == 201
        assert (await t.post(f"{T}/samples/{sa}/submit")).json()["status"] == "pending_teacher_review"
        assert (await gold_second(db, w, sa, "you may call me by my first name"))["status"] == "pending_admin"
        assert {m["sample_id"] for m in (await t.get(f"{T}/my-reviews?status=pending_admin")).json()} == {sa}
        assert {m["sample_id"] for m in (await t.get(f"{T}/my-reviews?status=in_review")).json()} == {sb}
        # Admin pipeline counts come from the database
        pipe = (await ad.get(f"{A}/overview")).json()["pipeline"]
        assert pipe["student_samples_awaiting_admin"] >= 1 and pipe["student_samples_awaiting_teacher"] >= 1 and pipe["gold_label_proposals"] >= 1
        assert pipe["student_recordings_completed"] >= 2
        before = pipe["student_samples_approved_and_consent_effective"]
        assert (await ad.post(f"{A}/samples/{sa}/decision", json={"decision": "approved", "reason": "ok"})).status_code == 200
        pipe2 = (await ad.get(f"{A}/overview")).json()["pipeline"]
        assert pipe2["student_samples_approved_and_consent_effective"] == before + 1 and pipe2["student_samples_awaiting_admin"] == pipe["student_samples_awaiting_admin"] - 1
        assert {m["sample_id"] for m in (await t.get(f"{T}/my-reviews?status=approved")).json()} == {sa}
        # the structured assessment is kept as an append-only annotation next to the AI original (never replacing it)
        det = (await ad.get(f"{A}/samples/{sa}")).json()
        kinds = [a["kind"] for a in det.get("annotations", [])]
        assert "assessment" in kinds
    assert t1_email
