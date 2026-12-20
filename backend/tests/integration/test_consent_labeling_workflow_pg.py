"""Consent & labeling workflow (2026-12-14) on a REAL PostgreSQL (scratch only, synthetic accounts, real triggers, services and HTTP routers in-process).

Student  : the Speaking-entry dialog decision (GRANTED / DECLINED, source STUDENT_SPEAKING_ENTRY, audit event), never asked again, RECONSENT_REQUIRED, withdrawal.
Teacher  : participation states, the queue overview and its distinct empty-queue reasons, withdrawal releases claims, no automatic reassignment.
Workflow : the eligibility reason codes agree with the automatic submission, every Student reason code, read-only diagnostics, the per-recording path still works.
Security : RBAC of the new routes, append-only history (no UPDATE / DELETE / TRUNCATE for tl_app), no e-mail in the diagnostics, the two decisions stay independent.
The automatic-submission flag is OFF here unless a test switches it on (DEV has it OFF)."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import SCRATCH
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

import consent_helpers as ch
import gold_helpers as gh
import test_training_api_pg as base
from app.core import config
from app.models.enums import SpeakingSubmissionStatus, UserRole
from app.models.training_governance import SubmissionEvent, TrainingParticipation
from app.services.training_data import auto_submission_service as auto
from app.services.training_data import consent_states as cst
from app.services.training_data import labeling_consent_service as lab
from app.services.training_data import labeling_eligibility as le
from app.services.training_data import participation_service as part
from app.services.training_data import policy_service as pol
from app.services.training_data import teacher_queue
from app.services.training_data.domain import DomainError
from test_final_integration_pg import approve_student_policy, recording
from test_training_api_pg import A, T, api

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
PART = "/api/v1/speaking/training-participation"


@pytest.fixture(autouse=True)
def _wire(db_engine, tmp_path, monkeypatch):
    base._STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)
    s = config.get_settings()
    monkeypatch.setattr(s, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(s, "training_auto_submission_enabled", False)      # = DEV
    return s


def factory():
    return base._STATE["factory"]


@pytest.fixture
async def world(db, make_user):
    w = SimpleNamespace(admin=await make_user(UserRole.ADMIN), s1=await make_user(UserRole.STUDENT), s2=await make_user(UserRole.STUDENT),
                        minor=await make_user(UserRole.STUDENT), t1=await make_user(UserRole.TEACHER, labeling=False),
                        t2=await make_user(UserRole.TEACHER, labeling=False), t3=await make_user(UserRole.TEACHER, labeling=False))
    await pol.attest_adult(db, admin=w.admin, user_id=w.minor.id, status="minor", basis="test")
    await ch.revoke_all_approved(db, w.admin)          # shared scratch database: start from "no policy approved" (old consents stop being effective)
    return w


async def audit(db, user_id, prefix):
    rows = (await db.scalars(select(SubmissionEvent).where(SubmissionEvent.actor_user_id == user_id, SubmissionEvent.event_type.like(f"{prefix}%"))
                             .order_by(SubmissionEvent.id))).all()
    return [(e.event_type, e.detail) for e in rows]


async def rows_of(db, user_id):
    return (await db.scalars(select(TrainingParticipation).where(TrainingParticipation.user_id == user_id).order_by(TrainingParticipation.seq))).all()


async def join_entry(c, st):
    return await c.put(PART, json={"acknowledged": True, "policyVersion": st["policy"]["version"], "policySha256": st["policy"]["sha256"], "source": "STUDENT_SPEAKING_ENTRY"})


# ======================================================================================== Student
async def test_student_dialog_is_never_shown_while_only_a_draft_policy_exists(db, world) -> None:
    w = world
    await ch.ensure_adult(db, w.admin, w.s1)
    await pol.create_draft(db, admin=w.admin, audience="student", version=f"draft-{uuid.uuid4().hex[:6]}", title="Draft", body="Draft text, not approved.")
    st = await part.status(db, user=w.s1)
    assert st["state"] == cst.NOT_DECIDED and st["program_open"] is False and st["show_speaking_entry_prompt"] is False
    assert st["actions"] == {"can_join": False, "can_decline": False, "can_withdraw": False, "can_view_text": True}
    with pytest.raises(DomainError) as e:
        await part.grant(db, user=w.s1, acknowledged=True, policy_version="x", policy_sha256="0" * 64, source="student_speaking_entry")
    assert e.value.code == "policy_not_approved"
    with pytest.raises(DomainError) as e:
        await part.decline(db, user=w.s1, source="student_speaking_entry")
    assert e.value.code == "policy_not_approved"
    assert await rows_of(db, w.s1.id) == [] and await audit(db, w.s1.id, "participation_") == []


async def test_student_grant_from_the_speaking_entry_dialog_is_stored_with_source_hash_time_and_audit(db, world) -> None:
    w = world
    p = await approve_student_policy(db, w.admin)
    await ch.ensure_adult(db, w.admin, w.s1)
    # m3d6f8h0j2l4 applied -> the column holds the new source; at the DEV head it falls back to first_login (the real entry point stays in the audit event)
    stored = "student_speaking_entry" if await part.entry_source_supported(db) else "first_login"
    async with api(w.s1) as c:
        st = (await c.get(PART)).json()
        assert st["state"] == "NOT_DECIDED" and st["show_speaking_entry_prompt"] is True and st["policy"]["approved_for_use"] is True
        r = await join_entry(c, st)
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["state"] == "GRANTED" and j["effective"] is True and j["show_speaking_entry_prompt"] is False and j["decision_source"] == stored
        assert (await join_entry(c, st)).status_code == 200                                 # double click / refresh: idempotent
        assert (await c.get(PART)).json()["show_speaking_entry_prompt"] is False            # never asked again once decided
    rows = await rows_of(db, w.s1.id)
    assert len(rows) == 1 and rows[0].status.value == "granted" and rows[0].source == stored
    assert rows[0].policy_version == p.version and rows[0].policy_text_sha256 == p.text_sha256 and rows[0].created_at is not None
    ev = await audit(db, w.s1.id, "participation_")
    assert ev == [("participation_granted", {"policy_version": p.version, "policy_sha256": p.text_sha256, "source": stored, "entry_point": "student_speaking_entry"})]


async def test_student_decline_from_the_dialog_keeps_speaking_and_is_not_asked_again(db, world) -> None:
    w = world
    await approve_student_policy(db, w.admin)
    await ch.ensure_adult(db, w.admin, w.s1)
    sub = await recording(db, w.s1)                                                         # an ordinary scored Speaking result
    before = (await db.execute(text("select status::text, evaluation::text from speaking_submissions where id = :i"), {"i": sub.id})).one()
    async with api(w.s1) as c:
        r = await c.post(f"{PART}/decline", json={"source": "STUDENT_SPEAKING_ENTRY"})
        assert r.status_code == 200 and r.json()["state"] == "DECLINED" and r.json()["show_speaking_entry_prompt"] is False
        assert r.json()["actions"]["can_join"] is True                                      # may join later from the management area
    after = (await db.execute(text("select status::text, evaluation::text from speaking_submissions where id = :i"), {"i": sub.id})).one()
    assert before == after                                                                   # Speaking untouched
    assert [e[0] for e in await audit(db, w.s1.id, "participation_")] == ["participation_declined"]
    # later decision from the management area: join
    st = await part.status(db, user=w.s1)
    out = await part.grant(db, user=w.s1, acknowledged=True, policy_version=st["policy"]["version"], policy_sha256=st["policy"]["sha256"], source="settings")
    assert out["state"] == cst.GRANTED and [r.status.value for r in await rows_of(db, w.s1.id)] == ["declined", "granted"]


async def test_student_not_verified_as_adult_is_not_prompted_and_cannot_join(db, world) -> None:
    w = world
    p = await approve_student_policy(db, w.admin)
    for who in (w.minor, w.s2):        # minor attestation / no attestation at all
        st = await part.status(db, user=who)
        assert st["program_open"] is True and st["show_speaking_entry_prompt"] is False and "adult_not_verified" in st["reasons"]
        with pytest.raises(DomainError) as e:
            await part.grant(db, user=who, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="student_speaking_entry")
        assert e.value.code == "adult_not_verified"
        assert await rows_of(db, who.id) == []


async def test_student_withdrawal_reconsent_and_append_only_history(db, world) -> None:
    w = world
    p = await approve_student_policy(db, w.admin)
    await ch.ensure_adult(db, w.admin, w.s1)
    await part.grant(db, user=w.s1, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="student_speaking_entry")
    # a new approved text -> RECONSENT_REQUIRED and the dialog comes back
    p2 = await approve_student_policy(db, w.admin)
    st = await part.status(db, user=w.s1)
    assert st["state"] == cst.RECONSENT_REQUIRED and st["effective"] is False and st["show_speaking_entry_prompt"] is True
    assert st["actions"]["can_withdraw"] is True and st["actions"]["can_join"] is True
    # "Tôi không tham gia lúc này" on the RECONSENT dialog ends the old grant by an append-only withdrawal
    out = await part.decline(db, user=w.s1, source="student_speaking_entry")
    assert out["state"] == cst.WITHDRAWN and out["show_speaking_entry_prompt"] is False
    assert [(r.status.value, r.policy_version) for r in await rows_of(db, w.s1.id)] == [("granted", p.version), ("withdrawn", p.version)]
    # join again under the new text, then withdraw from the management area
    await part.grant(db, user=w.s1, acknowledged=True, policy_version=p2.version, policy_sha256=p2.text_sha256, source="settings")
    async with api(w.s1) as c:
        r = await c.delete(PART)
        assert r.status_code == 200 and r.json()["state"] == "WITHDRAWN" and r.json()["actions"]["can_join"] is True
    assert [e[0] for e in await audit(db, w.s1.id, "participation_")] == ["participation_granted", "participation_withdrawn", "participation_granted", "participation_withdrawn"]
    async with factory()() as s2:                                                                   # tl_app: never UPDATE / DELETE history
        for stmt in ("UPDATE training_participation SET source='settings' WHERE user_id=:u", "DELETE FROM training_participation WHERE user_id=:u",
                     "UPDATE training_submission_events SET detail='{}'::jsonb WHERE actor_user_id=:u", "DELETE FROM training_submission_events WHERE actor_user_id=:u"):
            with pytest.raises(DBAPIError):
                await s2.execute(text(stmt), {"u": w.s1.id})
            await s2.rollback()
    assert len(await rows_of(db, w.s1.id)) == 4


async def test_unknown_source_is_refused(db, world) -> None:
    w = world
    p = await approve_student_policy(db, w.admin)
    await ch.ensure_adult(db, w.admin, w.s1)
    with pytest.raises(DomainError) as e:
        await part.grant(db, user=w.s1, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="popup_somewhere")
    assert e.value.code == "fields_required" and await rows_of(db, w.s1.id) == []


# ======================================================================================== Teacher
async def test_teacher_states_and_queue_overview_reasons(db, world) -> None:
    w = world
    for t in (w.t1, w.t2):
        ov = await teacher_queue.overview(db, teacher=t)
        assert ov["participation"]["state"] == cst.NOT_DECIDED and ov["empty_reason"] == "NOT_PARTICIPATING" and ov["available_to_claim"] == 0
        assert ov["auto_assignment"] is False
    async with api(w.t1) as c:
        r = await c.get(f"{T}/queue-overview")
        assert r.status_code == 200 and r.json()["empty_reason"] == "NOT_PARTICIPATING"
        assert (await c.get(f"{T}/labeling-consent")).json()["state"] == "NOT_DECIDED"
        r = await c.post(f"{T}/labeling-consent/decline")
        assert r.status_code == 200 and r.json()["state"] == "DECLINED" and r.json()["should_prompt"] is False   # a "no" is not asked again
    assert (await teacher_queue.overview(db, teacher=w.t1))["empty_reason"] == "NOT_PARTICIPATING"
    await ch.grant_labeling(db, w.t1)
    await ch.grant_labeling(db, w.t2)
    p = await approve_student_policy(db, w.admin)                                            # fresh policy: no old sample counts
    assert (await teacher_queue.overview(db, teacher=w.t1))["empty_reason"] == "NO_PENDING_SAMPLES"
    # one consented Student recording -> visible to both
    sub = await recording(db, w.s1)
    await ch.grant_consent(db, w.s1, sub.id, admin=w.admin)
    sid = (await db.execute(text("select id from training_samples where source_record_id = :r"), {"r": sub.id})).scalar()
    assert (await teacher_queue.overview(db, teacher=w.t1))["available_to_claim"] == 1 and (await teacher_queue.overview(db, teacher=w.t1))["empty_reason"] is None
    # t1 claims it -> t2: ALL_PENDING_CLAIMED; t1: 1 active claim
    async with api(w.t1) as c:
        assert (await c.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
    assert (await teacher_queue.overview(db, teacher=w.t2))["empty_reason"] == "ALL_PENDING_CLAIMED"
    assert (await teacher_queue.overview(db, teacher=w.t1))["my_active_claims"] == 1
    # t1 withdraws -> claim released, sample back in the queue, NO automatic reassignment to t2
    async with api(w.t1) as c:
        r = await c.delete(f"{T}/labeling-consent")
        assert r.status_code == 200 and r.json()["state"] == "WITHDRAWN"
        assert (await c.post(f"{T}/student-queue/{sid}/claim")).status_code == 403            # no new work after withdrawal
    live = (await db.execute(text("select count(*) from training_review_claims where sample_id = :s and released_at is null"), {"s": sid})).scalar()
    assert live == 0
    ov2 = await teacher_queue.overview(db, teacher=w.t2)
    assert ov2["available_to_claim"] == 1 and ov2["my_active_claims"] == 0                  # offered, never assigned
    # t2 reviews it (review #1) -> t2 has nothing assignable (the second review must be someone else), t3 (joined) sees it
    await gh.second_review(db, sid, w.t2, admin=w.admin)
    assert (await teacher_queue.overview(db, teacher=w.t2))["empty_reason"] == "NOTHING_ASSIGNABLE_TO_YOU"
    await ch.grant_labeling(db, w.t3)
    assert (await teacher_queue.overview(db, teacher=w.t3))["available_to_claim"] == 1
    assert (await teacher_queue.overview(db, teacher=w.t1))["participation"]["state"] == cst.WITHDRAWN
    assert [e[0] for e in await audit(db, w.t1.id, "labeling_consent_")] == ["labeling_consent_declined", "labeling_consent_granted", "labeling_consent_withdrawn"]
    assert p is not None


async def test_teacher_and_student_decisions_are_independent(db, world) -> None:
    w = world
    p = await approve_student_policy(db, w.admin)
    await ch.ensure_adult(db, w.admin, w.s1)
    # the Student joins the programme; a Teacher WITHOUT participation still sees nothing
    await part.grant(db, user=w.s1, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="student_speaking_entry")
    sub = await recording(db, w.s1)
    await ch.grant_consent(db, w.s1, sub.id, admin=w.admin)
    assert (await teacher_queue.overview(db, teacher=w.t1))["empty_reason"] == "NOT_PARTICIPATING"
    async with api(w.t1) as c:
        assert (await c.get(f"{T}/student-queue")).json() == []
    # a Teacher joining never creates a Student consent nor a participation row
    await ch.grant_labeling(db, w.t1)
    assert await rows_of(db, w.t1.id) == [] and await part.latest(db, w.s2.id) is None
    async with api(w.t1) as c:
        assert len((await c.get(f"{T}/student-queue")).json()) >= 1
        assert (await c.get(PART)).status_code == 403                                         # a Teacher has no Student participation
    async with api(w.s1) as c:
        assert (await c.get(f"{T}/labeling-consent")).status_code == 403                      # a Student has no Teacher participation


# ======================================================================================== Workflow / eligibility
def codes(r):
    return [x["code"] for x in r["reasons"]]


async def test_eligibility_with_the_dev_flags_explains_why_a_joined_students_recording_is_not_queued(db, world, monkeypatch) -> None:
    w = world
    p = await approve_student_policy(db, w.admin)                     # standing participation permitted by THIS scratch policy
    await ch.ensure_adult(db, w.admin, w.s1)
    await part.grant(db, user=w.s1, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="student_speaking_entry")
    sub = await recording(db, w.s1)
    r = await le.evaluate(db, sub.id)
    assert codes(r) == ["AUTO_SUBMISSION_DISABLED"] and r["blocks_only_automatic_path"] is True and r["facts"]["student_participation_state"] == "GRANTED"
    assert (await auto.submit_if_eligible(db, sub.id))["reason"] == "feature_off"
    # flag ON (owner decision D-25, NOT taken on DEV) -> the same recording becomes a candidate through the unchanged automatic path
    monkeypatch.setattr(config.get_settings(), "training_auto_submission_enabled", True)
    assert (await le.evaluate(db, sub.id))["eligible"] is True
    out = await auto.submit_if_eligible(db, sub.id)
    assert out["outcome"] == "submitted"
    r = await le.evaluate(db, sub.id)
    assert codes(r) == ["DUPLICATE_SUBMISSION"] and r["already_candidate"] is True and r["facts"]["recording_consent_effective"] is True


async def test_g10_policy_lock_is_reported(db, world, monkeypatch) -> None:
    w = world
    p = await ch.approve_policy(db, w.admin, "student", standing=False)
    await ch.ensure_adult(db, w.admin, w.s1)
    await part.grant(db, user=w.s1, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="settings")
    sub = await recording(db, w.s1)
    monkeypatch.setattr(config.get_settings(), "training_auto_submission_enabled", True)
    r = await le.evaluate(db, sub.id)
    assert codes(r) == ["STANDING_PARTICIPATION_NOT_PERMITTED"] and r["blocks_only_automatic_path"] is True
    assert (await auto.submit_if_eligible(db, sub.id))["reason"] == "standing_participation_not_permitted_by_policy"
    # the per-recording path is still open to the Student
    await ch.grant_consent(db, w.s1, sub.id, admin=w.admin)
    assert codes(await le.evaluate(db, sub.id)) == ["DUPLICATE_SUBMISSION"]


async def test_every_student_and_submission_reason_code_matches_the_automatic_path(db, world, monkeypatch) -> None:
    """Each scenario: the eligibility report contains the code that the (unchanged) automatic submission maps to, with the flag ON and a policy that permits it."""
    w = world
    monkeypatch.setattr(config.get_settings(), "training_auto_submission_enabled", True)
    p = await approve_student_policy(db, w.admin)

    async def student(decision=None):
        u = await world_student(db, w)
        if decision in ("granted", "declined", "withdrawn"):
            if decision == "declined":
                await part.decline(db, user=u, source="student_speaking_entry")
            else:
                await part.grant(db, user=u, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="student_speaking_entry")
            if decision == "withdrawn":
                await part.withdraw(db, user=u)
        return u

    cases = []
    u = await student()
    cases.append(("STUDENT_AI_TRAINING_CONSENT_MISSING", await recording(db, u)))
    u = await student("declined")
    cases.append(("STUDENT_AI_TRAINING_CONSENT_DECLINED", await recording(db, u)))
    u = await student("withdrawn")
    cases.append(("STUDENT_CONSENT_WITHDRAWN", await recording(db, u)))
    u = await student("granted")
    cases.append(("SUBMISSION_NOT_COMPLETED", await recording(db, u, scored=False)))
    u = await student("granted")
    old = await recording(db, u, submitted_at=datetime.now(UTC) - timedelta(days=2))          # recorded before this policy was approved
    cases.append(("LEGACY_SCORING_NOT_ELIGIBLE", old))
    u = await student("granted")
    gone = await recording(db, u)
    Path(config.get_settings().upload_dir, gone.audio_file_path).unlink()
    cases.append(("AUDIO_UNAVAILABLE", gone))
    u = await student("granted")
    rec_w = await recording(db, u)
    await ch.grant_consent(db, u, rec_w.id, admin=w.admin)
    await ch.withdraw_consent(db, u, rec_w.id)
    cases.append(("STUDENT_CONSENT_WITHDRAWN", rec_w))
    for expected, sub in cases:
        r = await le.evaluate(db, sub.id)
        assert expected in codes(r), (expected, codes(r))
        assert r["eligible"] is False
        if expected == "STUDENT_CONSENT_WITHDRAWN" and sub is rec_w:
            continue    # already a (withdrawn) sample: the automatic path answers already_submitted
        res = await auto.submit_if_eligible(db, sub.id)
        assert res["outcome"] in ("excluded", "skipped") and le.AUTO_REASON_TO_CODE[res["reason"]] in codes(r), (expected, res, codes(r))
    # RECONSENT_REQUIRED: granted under an older text
    u = await student("granted")
    p2 = await approve_student_policy(db, w.admin)
    sub = await recording(db, u)
    r = await le.evaluate(db, sub.id)
    assert "CONSENT_VERSION_NOT_ACCEPTED" in codes(r)
    assert le.AUTO_REASON_TO_CODE[(await auto.submit_if_eligible(db, sub.id))["reason"]] in codes(r)
    # retention: older than the retention period (also older than the policy -> both codes)
    await part.grant(db, user=u, acknowledged=True, policy_version=p2.version, policy_sha256=p2.text_sha256, source="settings")
    very_old = await recording(db, u, submitted_at=datetime.now(UTC) - timedelta(days=800))
    r = await le.evaluate(db, very_old.id)
    assert {"RETENTION_POLICY_BLOCKED", "LEGACY_SCORING_NOT_ELIGIBLE"} <= set(codes(r))
    # untrusted capture time (scratch stand-in) -> CAPTURE_TIME_UNTRUSTED
    if await db.scalar(text("select to_regclass('scratch_capture_untrusted') is not null")):
        fresh = await recording(db, u)
        await db.execute(text("insert into scratch_capture_untrusted (user_id) values (:u) on conflict do nothing"), {"u": u.id})
        await db.commit()
        try:
            assert "CAPTURE_TIME_UNTRUSTED" in codes(await le.evaluate(db, fresh.id))
        finally:
            await db.execute(text("delete from scratch_capture_untrusted where user_id = :u"), {"u": u.id})
            await db.commit()
    # no approved policy -> POLICY_NOT_APPROVED (+ nothing recorded while no policy was approved is ever included)
    await ch.revoke_all_approved(db, w.admin)
    r = await le.evaluate(db, very_old.id)
    assert "POLICY_NOT_APPROVED" in codes(r)
    # a minor -> ADULT_NOT_VERIFIED
    r = await le.evaluate(db, (await recording(db, w.minor)).id)
    assert "ADULT_NOT_VERIFIED" in codes(r)


async def world_student(db, w):
    from app.core.security import hash_password
    from app.models.user import User

    u = User(email=f"student-{uuid.uuid4().hex[:8]}@example.com", hashed_password=hash_password("pw-scratch-1"), full_name="student", role=UserRole.STUDENT)
    db.add(u)
    await db.commit()
    await ch.ensure_adult(db, w.admin, u)
    return u


TABLES = ("training_participation", "user_consents", "training_consents", "training_samples", "training_submission_events", "training_review_claims", "speaking_submissions")


async def test_eligibility_and_diagnostics_are_read_only_and_admin_only_and_carry_no_email(db, world) -> None:
    w = world
    p = await approve_student_policy(db, w.admin)
    await ch.ensure_adult(db, w.admin, w.s1)
    await part.grant(db, user=w.s1, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="student_speaking_entry")
    sub = await recording(db, w.s1)
    await ch.grant_labeling(db, w.t1)
    before = await ch.counts(db, *TABLES)
    async with api(w.admin) as c:
        r1 = await c.get(f"{A}/diagnostics/submissions/{sub.id}/eligibility")
        r2 = await c.get(f"{A}/diagnostics/labeling-pipeline")
        r3 = await c.get(f"{A}/consent-status/summary")
        r4 = await c.get(f"{A}/consent-status/users/{w.s1.id}")
        r5 = await c.get(f"{A}/consent-status/users/{w.t1.id}")
        r6 = await c.get(f"{A}/diagnostics/submissions/{uuid.uuid4()}/eligibility")
    assert [r.status_code for r in (r1, r2, r3, r4, r5, r6)] == [200] * 6
    assert await ch.counts(db, *TABLES) == before                                                        # nothing was written
    assert codes(r1.json()) == ["AUTO_SUBMISSION_DISABLED"] and codes(r6.json()) == ["SUBMISSION_NOT_FOUND"]
    d = r2.json()
    assert d["flags"]["training_auto_submission_enabled"] is False and d["program"]["student_policy_approved"] is True
    assert d["recent_completed_student_submissions"]["evaluated"] >= 1 and "AUTO_SUBMISSION_DISABLED" in d["recent_completed_student_submissions"]["reason_counts"]
    assert set(r3.json()["student"]) == set(cst.STATES) and r3.json()["student"]["GRANTED"] >= 1 and r3.json()["teacher"]["GRANTED"] >= 1
    s = r4.json()
    assert s["student"]["state"] == "GRANTED" and s["teacher"] is None and [h["decision"] for h in s["history"]] == ["granted"]
    assert [e["event"] for e in s["audit_events"]] == ["participation_granted"]
    t = r5.json()
    assert t["teacher"]["state"] == "GRANTED" and t["student"] is None and [e["event"] for e in t["audit_events"]] == ["labeling_consent_granted"]
    for r in (r1, r2, r3, r4, r5):
        assert "@" not in json.dumps(r.json()), "no e-mail address in diagnostics"
        assert "hello" not in json.dumps(r.json()).lower() and "transcript_text" not in json.dumps(r.json())
    for who in (w.t1, w.s1):
        async with api(who) as c:
            for path in (f"/diagnostics/submissions/{sub.id}/eligibility", "/diagnostics/labeling-pipeline", "/consent-status/summary", f"/consent-status/users/{w.s1.id}"):
                assert (await c.get(f"{A}{path}")).status_code == 403
    async with api(w.s1) as c:
        assert (await c.get(f"{T}/queue-overview")).status_code == 403
    async with api() as c:
        assert (await c.get(f"{A}/consent-status/summary")).status_code in (401, 403)


async def test_tl_app_cannot_truncate_or_delete_consent_history(db, world) -> None:
    for t in ("training_participation", "user_consents", "training_submission_events", "training_consents"):
        priv = (await db.execute(text("select has_table_privilege(current_user, :t, 'TRUNCATE'), has_table_privilege(current_user, :t, 'DELETE')"), {"t": t})).one()
        assert priv == (False, False), (t, priv)


async def test_per_recording_path_gold_and_ingestion_consent_recheck_still_hold(db, world) -> None:
    """The unchanged chain: Student per-recording consent -> two independent Teacher reviews -> Admin approval -> ingestion re-checks the Student consent;
    a Student withdrawal after approval blocks ingestion."""
    w = world
    await approve_student_policy(db, w.admin)
    await ch.grant_labeling(db, w.t1)
    await ch.grant_labeling(db, w.t2)
    sub = await recording(db, w.s1)
    await ch.grant_consent(db, w.s1, sub.id, admin=w.admin)
    sid = (await db.execute(text("select id from training_samples where source_record_id = :r"), {"r": sub.id})).scalar()
    await gh.second_review(db, sid, w.t1, admin=w.admin)
    with pytest.raises(DomainError):
        await gh.second_review(db, sid, w.t1)                                   # the same Teacher can never give the second review
    smp = await gh.second_review(db, sid, w.t2)
    assert smp.status.value == "pending_admin"
    await gh.grant_login_training(db, w.s1)
    from app.services.training_data import service as svc

    from app.models.enums import TrainingReviewDecision
    from app.services.training_data import ingestion_service as ing

    await svc.admin_decide(db, sample_id=sid, admin=w.admin, decision=TrainingReviewDecision.APPROVED, reason="scratch test approval")
    consent_checks = ("consent_effective", "ai_training_consent", "student_adult", "teacher_labeling_consent", "two_teacher_gold_review", "admin_approval_valid")
    ok = {c["id"]: c["ok"] for c in (await ing.evaluate(db, sample_id=sid, version_id=None))["checks"]}
    assert all(ok[c] for c in consent_checks), ok
    await ch.withdraw_consent(db, w.s1, sub.id)                                  # the Student withdraws AFTER the Admin approval
    after = {c["id"]: c["ok"] for c in (await ing.evaluate(db, sample_id=sid, version_id=None))["checks"]}
    assert after["consent_effective"] is False
