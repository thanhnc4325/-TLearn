"""E2E (2026-12-09): STUDENT SPEAKING -> ELIGIBILITY -> TEACHER PARTICIPATION CONSENT -> TEACHER QUEUE -> TRANSCRIPT CORRECTION + SCORING -> ADMIN QUEUE -> APPROVAL -> INGESTION.

REAL PostgreSQL (scratch only, synthetic accounts, real triggers), real services and the real HTTP routers in-process. The 20 scenarios of the owner's brief (section IX), one test each.
Owner decision B (Round 14) stays in force: a student sample reaches the Admin only after TWO independent Teacher reviews in agreement (scratch TEST criteria) or an adjudication.
Requires migration j8g3e5f7b9c1 (Teacher participation consent) and the scratch capture stand-in, exactly like the other consent / claims suites."""

import asyncio
import json
import uuid

import pytest
from app.core import config
from app.core.deps import get_current_user
from app.models.enums import UserRole
from app.models.training_data import TrainingSample
from app.models.training_governance import SubmissionEvent, UserConsent
from app.services import consent_service
from app.services.training_data import auto_submission_service as auto
from app.services.training_data import labeling_consent_service as lab
from app.services.training_data import student_consent_service as per_recording
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

import gold_helpers as gh
from conftest import SCRATCH
from test_final_integration_pg import (  # noqa: F401  (fixtures)
    _wire,
    adults,
    approve_student_policy,
    events,
    factory,
    join,
    recording,
    samples_of,
    world,
)
from test_training_api_pg import A, T, api

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
LC = f"{T}/labeling-consent"
SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.5, "fluency": 10.0}
FIXED = "you may call me by my first name"


async def candidate(db, w, student=None):
    """A real scored recording of a student who holds every student-side consent -> the automatic path puts it in the Teacher queue."""
    student = student or w.s1
    rec = await recording(db, student)
    res = await auto.submit_if_eligible(db, rec.id)
    assert res["outcome"] == "submitted", res
    (smp,) = await samples_of(db, rec.id)
    return rec, smp, str(smp.id)


async def ready_world(db, w, *students):
    await approve_student_policy(db, w.admin)
    await adults(db, w, *(students or (w.s1,)))
    for s in students or (w.s1,):
        await join(db, s)


async def to_admin(db, w, sid, transcript=FIXED):
    """t1 claims, corrects, scores blind, submits; t2 (independent) does the same -> pending_admin (decision B)."""
    async with api(w.t1) as t:
        assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        assert (await t.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": transcript, "scores": SCORES, "independent": True, "comment": "note"})).status_code == 201
        first = (await t.post(f"{T}/samples/{sid}/submit")).json()
        assert first["status"] == "pending_teacher_review" and first["gold"]["stage"] == "awaiting_second_review"
    await gh.ensure_gold_criteria(db, w.admin)
    async with api(w.t2) as t2:
        out = await gh.second_review_http(t2, T, sid, transcript=transcript)
    assert out["status"] == "pending_admin"
    return out


async def draft_version(ad):
    ds = (await ad.post(f"{A}/datasets", json={"name": f"e2e-{uuid.uuid4().hex[:6]}", "taskType": "speaking_scoring"})).json()
    return (await ad.post(f"{A}/datasets/{ds['id']}/versions")).json()


# ===================================================================================================== student side
async def test_01_valid_student_speaking_creates_exactly_one_review_candidate(db, world) -> None:
    w = world
    await ready_world(db, w)
    rec, smp, sid = await candidate(db, w)
    assert smp.status.value == "pending_teacher_review" and smp.source_type.value == "student" and smp.original_transcript == rec.transcript_text
    assert (await auto.submit_if_eligible(db, rec.id))["reason"] == "already_submitted" and len(await samples_of(db, rec.id)) == 1
    (ev,) = await events(db, rec.id, "auto_submitted")
    assert ev.sample_id == smp.id and ev.detail["policy_version"]
    async with api(w.t1) as t:
        assert sid in [q["sample_id"] for q in (await t.get(f"{T}/student-queue?limit=100")).json()]


async def test_02_missing_ai_training_consent_creates_no_candidate(db, world) -> None:
    w = world
    await ready_world(db, w)
    await consent_service.withdraw(db, w.s1, consent_service.TRAINING, "test")     # the student's OWN withdrawal (this also ends the standing participation)
    rec = await recording(db, w.s1)
    res = await auto.submit_if_eligible(db, rec.id)
    assert res["outcome"] == "excluded" and await samples_of(db, rec.id) == []
    # even with the standing participation granted again, the missing account-level AI-training consent alone keeps it out
    from app.services.training_data import participation_service as part
    from app.services.training_data import policy_service as pol

    p = await pol.current_policy(db, "student")
    await part.grant(db, user=w.s1, acknowledged=True, policy_version=p.version, policy_sha256=p.text_sha256, source="settings")
    rec2 = await recording(db, w.s1)
    res2 = await auto.submit_if_eligible(db, rec2.id)
    assert res2 == {"outcome": "excluded", "reason": "ai_training_consent_not_effective", "sample_id": None} and await samples_of(db, rec2.id) == []
    assert not await consent_service.training_consent_effective(db, w.s1.id)        # nothing was granted on the student's behalf


async def test_03_missing_service_processing_consent_is_not_processed_beyond_its_scope(db, world, monkeypatch) -> None:
    w = world
    await ready_world(db, w)
    await consent_service.withdraw(db, w.s1, consent_service.SERVICE, "test")
    rec = await recording(db, w.s1)
    res = await auto.submit_if_eligible(db, rec.id)
    assert res == {"outcome": "excluded", "reason": "service_consent_not_effective", "sample_id": None} and await samples_of(db, rec.id) == []
    # and the Speaking API itself refuses the student (403 consent_required) while enforcement is on: no processing outside the consented scope
    monkeypatch.setattr(config.get_settings(), "consent_enforcement_enabled", True)
    with pytest.raises(Exception) as e:
        await get_current_user(user=w.s1, db=db)
    assert getattr(e.value, "status_code", None) == 403 and e.value.detail["code"] == "consent_required" and "service_processing" in e.value.detail["missing"]
    assert not await consent_service.service_consent_effective(db, w.s1.id)


# ===================================================================================================== Teacher participation consent
async def test_04_teacher_without_consent_sees_no_queue_and_hears_no_audio(db, world, make_user) -> None:
    w = world
    await ready_world(db, w)
    _, _, sid = await candidate(db, w)
    newbie = await make_user(UserRole.TEACHER, labeling=False)
    async with api(newbie) as t:
        st = (await t.get(LC)).json()
        assert st["consent"] == "none" and st["should_prompt"] is True and st["consent_effective"] is False and st["document"]["title"] == lab.TITLE
        assert (await t.get(f"{T}/student-queue?limit=100")).json() == []                        # not even anonymous metadata
        assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 403
        assert (await t.get(f"{T}/samples/{sid}")).status_code == 404 and (await t.get(f"{T}/samples/{sid}/audio")).status_code == 404
    assert (await db.execute(text("select count(*) from training_review_claims where sample_id=:s"), {"s": uuid.UUID(sid)})).scalar() == 0


async def test_05_first_consent_is_stored_with_identity_version_time_and_audit_then_opens_access(db, world, make_user) -> None:
    w = world
    await ready_world(db, w)
    _, _, sid = await candidate(db, w)
    t3 = await make_user(UserRole.TEACHER, labeling=False)
    async with api(t3) as t:
        doc = (await t.get(LC)).json()["document"]
        assert (await t.put(LC, json={"acknowledged": True, "version": doc["version"], "sha256": "0" * 64})).status_code == 422     # exact text hash required
        assert (await t.put(LC, json={"acknowledged": False, "version": doc["version"], "sha256": doc["sha256"]})).status_code == 422
        r = await t.put(LC, json={"acknowledged": True, "version": doc["version"], "sha256": doc["sha256"]})
        assert r.status_code == 200 and r.json()["consent_effective"] is True and r.json()["should_prompt"] is False
        assert sid in [q["sample_id"] for q in (await t.get(f"{T}/student-queue?limit=100")).json()]
    (row,) = (await db.scalars(select(UserConsent).where(UserConsent.user_id == t3.id, UserConsent.consent_type == "teacher_labeling"))).all()
    assert row.status == "granted" and row.document_version == lab.VERSION and row.document_sha256 == lab.SHA256 and row.source == "training_data_page" and row.created_at
    (ev,) = (await db.scalars(select(SubmissionEvent).where(SubmissionEvent.actor_user_id == t3.id, SubmissionEvent.event_type.like("labeling_consent_%")))).all()
    assert ev.event_type == "labeling_consent_granted" and ev.actor_kind == "teacher" and ev.detail["version"] == lab.VERSION


async def test_06_refresh_or_new_sign_in_does_not_ask_again(db, world, make_user) -> None:
    w = world
    t3 = await make_user(UserRole.TEACHER, labeling=False)
    async with api(t3) as t:
        doc = (await t.get(LC)).json()["document"]
        assert (await t.put(LC, json={"acknowledged": True, "version": doc["version"], "sha256": doc["sha256"]})).status_code == 200
    for _ in range(3):                                                                             # every new client = a new sign-in / a page refresh
        async with api(t3) as t:
            st = (await t.get(LC)).json()
            assert st["should_prompt"] is False and st["consent_effective"] is True
            assert (await t.put(LC, json={"acknowledged": True, "version": doc["version"], "sha256": doc["sha256"]})).status_code == 200   # a double click: idempotent
    async with api(t3) as t:
        assert [h["consent"] for h in (await t.get(f"{LC}/history")).json()] == ["granted"]       # exactly one decision recorded
    assert w is not None


async def test_07_teacher_who_declines_sees_no_student_data(db, world, make_user) -> None:
    w = world
    await ready_world(db, w)
    _, _, sid = await candidate(db, w)
    t3 = await make_user(UserRole.TEACHER, labeling=False)
    async with api(t3) as t:
        r = await t.post(f"{LC}/decline")
        assert r.status_code == 200 and r.json()["consent"] == "declined" and r.json()["should_prompt"] is False    # not asked again on every visit
        assert (await t.post(f"{LC}/decline")).status_code == 200                                                   # idempotent
        assert (await t.get(f"{T}/student-queue?limit=100")).json() == []
        assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 403
        assert (await t.get(f"{T}/samples/{sid}")).status_code == 404
        assert [h["consent"] for h in (await t.get(f"{LC}/history")).json()] == ["declined"]
        # a later, explicit decision to join is still possible
        doc = (await t.get(LC)).json()["document"]
        assert (await t.put(LC, json={"acknowledged": True, "version": doc["version"], "sha256": doc["sha256"]})).json()["consent_effective"] is True
        assert (await t.post(f"{LC}/decline")).status_code == 409                                                   # a granted consent is ended by a withdrawal


async def test_08_withdrawn_teacher_gets_no_new_work_and_history_is_kept(db, world) -> None:
    w = world
    await ready_world(db, w)
    _, _, sid = await candidate(db, w)
    _, _, sid2 = await candidate(db, w)
    async with api(w.t1) as t:
        assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        r = await t.delete(LC)
        assert r.status_code == 200 and r.json()["consent"] == "withdrawn" and r.json()["consent_effective"] is False
        assert (await t.post(f"{T}/student-queue/{sid2}/claim")).status_code == 403                      # no new task
        assert (await t.get(f"{T}/samples/{sid}")).status_code == 404 and (await t.get(f"{T}/samples/{sid}/audio")).status_code == 404
        assert (await t.get(f"{T}/student-queue?limit=100")).json() == []
        assert [h["consent"] for h in (await t.get(f"{LC}/history")).json()] == ["granted", "withdrawn"]
    # the open claim went back to the queue for another (consenting) Teacher
    assert (await db.execute(text("select count(*) from training_review_claims where sample_id=:s and released_at is null"), {"s": uuid.UUID(sid)})).scalar() == 0
    async with api(w.t2) as t2:
        assert sid in [q["sample_id"] for q in (await t2.get(f"{T}/student-queue?limit=100")).json()]
    ev = (await db.scalars(select(SubmissionEvent).where(SubmissionEvent.actor_user_id == w.t1.id, SubmissionEvent.event_type == "labeling_consent_withdrawn"))).one()
    assert ev.detail["released_claims"] == 1
    # the history is append-only in the database (direct SQL)
    async with factory()() as s:
        for stmt in ("UPDATE user_consents SET status='granted' WHERE user_id=:u", "DELETE FROM user_consents WHERE user_id=:u"):
            with pytest.raises(DBAPIError):
                await s.execute(text(stmt), {"u": w.t1.id})
            await s.rollback()


# ===================================================================================================== Teacher review
async def test_09_two_teachers_can_never_hold_the_same_assignment(db, world, make_user) -> None:
    w = world
    await ready_world(db, w)
    _, smp, sid = await candidate(db, w)
    teachers = [w.t1, w.t2, *[await make_user(UserRole.TEACHER) for _ in range(4)]]

    async def claim(u):
        async with api(u) as c:
            return (await c.post(f"{T}/student-queue/{sid}/claim")).status_code

    codes = await asyncio.gather(*[claim(u) for u in teachers])
    assert codes.count(201) == 1 and all(c in (201, 404, 409) for c in codes), codes
    assert (await db.execute(text("select count(*) from training_review_claims where sample_id=:s and released_at is null"), {"s": smp.id})).scalar() == 1


async def test_10_teacher_hears_the_audio_and_corrects_the_transcript_without_touching_the_original(db, world) -> None:
    w = world
    await ready_world(db, w)
    rec, smp, sid = await candidate(db, w)
    async with api(w.t1) as t:
        assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
        v = (await t.get(f"{T}/samples/{sid}")).json()
        assert v["original_transcript"] == rec.transcript_text and v["ai_evaluation"] is None and v["ai_evaluation_locked"] is True   # blind scoring
        assert str(w.s1.id) not in json.dumps(v, default=str) and w.s1.email not in json.dumps(v, default=str)                         # anonymous
        audio = await t.get(f"{T}/samples/{sid}/audio")
        assert audio.status_code == 200 and len(audio.content) > 1000
        assert (await t.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": FIXED, "independent": False})).status_code == 201   # a draft (transcript only)
        assert (await t.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": FIXED, "scores": SCORES, "independent": True, "comment": "clear"})).status_code == 201
        ai = (await t.post(f"{T}/samples/{sid}/reveal-ai")).json()["ai_evaluation"]
        assert ai is not None                                                                                         # the AI result only AFTER independent scores
        assert (await t.post(f"{T}/samples/{sid}/annotations", json={"kind": "note", "payload": {"text": "ASR misheard may/foot/lame"}})).status_code == 201
    assert (await db.execute(text("select original_transcript from training_samples where id=:i"), {"i": smp.id})).scalar() == rec.transcript_text


async def test_11_submit_moves_the_sample_to_admin_review_and_locks_it(db, world) -> None:
    w = world
    await ready_world(db, w)
    _, smp, sid = await candidate(db, w)
    await to_admin(db, w, sid)
    async with api(w.t1) as t, api(w.admin) as ad:
        locked = await t.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "changed later", "scores": SCORES, "independent": True})
        assert locked.status_code in (404, 409)                                                                # submitted work is locked
        queue = (await ad.get(f"{A}/samples?status=pending_admin&source=student&page_size=100")).json()
        assert sid in [x["id"] for x in queue["items"]]                                                         # the Admin queue shows it (newest first)
        assert all("owner_user_id" not in x and x["student_ref"] for x in queue["items"])
        d = (await ad.get(f"{A}/samples/{sid}")).json()
        assert [(x["stage"], x["decision"]) for x in d["reviews"]] == [("teacher", "submitted"), ("teacher", "submitted")]
        assert {x["reviewer_user_id"] for x in d["reviews"]} == {str(w.t1.id), str(w.t2.id)} and all(x["created_at"] for x in d["reviews"])
        assert str(w.s1.id) not in json.dumps(d, default=str)


async def test_12_a_teacher_can_never_approve(db, world) -> None:
    w = world
    await ready_world(db, w)
    _, _, sid = await candidate(db, w)
    await to_admin(db, w, sid)
    async with api(w.t1) as t:
        for body in ({"decision": "approved", "reason": "mine"}, {"decision": "needs_correction", "reason": "x"}):
            assert (await t.post(f"{A}/samples/{sid}/decision", json=body)).status_code == 403
    assert (await db.get(TrainingSample, uuid.UUID(sid), populate_existing=True)).status.value == "pending_admin"


# ===================================================================================================== Admin
async def test_13_admin_approves_with_a_reason(db, world) -> None:
    w = world
    await ready_world(db, w)
    _, _, sid = await candidate(db, w)
    await to_admin(db, w, sid)
    async with api(w.admin) as ad:
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved"})).status_code == 422
        r = await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "transcript and scores verified"})
        assert r.status_code == 200 and r.json()["status"] == "approved"
        d = (await ad.get(f"{A}/samples/{sid}")).json()
        last = d["reviews"][-1]
        assert (last["stage"], last["decision"], last["reviewer_user_id"]) == ("admin", "approved", str(w.admin.id))


async def test_14_admin_requests_a_revision_and_the_teacher_can_resubmit(db, world) -> None:
    w = world
    await ready_world(db, w)
    _, _, sid = await candidate(db, w)
    await to_admin(db, w, sid)
    async with api(w.admin) as ad:
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "needs_correction"})).status_code == 422          # a reason is required
        r = await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "needs_correction", "reason": "check the second sentence"})
        assert r.status_code == 200 and r.json()["status"] == "needs_correction"
    async with api(w.t1) as t:
        r = await t.post(f"{T}/samples/{sid}/resume")
        assert r.status_code == 200 and r.json()["status"] == "pending_teacher_review"                                           # editable again (a new review round)
    async with api(w.admin) as ad:
        d = (await ad.get(f"{A}/samples/{sid}")).json()
        assert (d["reviews"][-1]["stage"], d["reviews"][-1]["decision"], d["reviews"][-1]["reason"]) == ("admin", "needs_correction", "check the second sentence")


async def test_15_admin_rejects_with_a_reason_and_it_never_enters_a_dataset(db, world) -> None:
    w = world
    await ready_world(db, w)
    _, smp, sid = await candidate(db, w)
    await to_admin(db, w, sid)
    async with api(w.admin) as ad:
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "rejected"})).status_code == 422
        r = await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "rejected", "reason": "background noise"})
        assert r.status_code == 200 and r.json()["status"] == "rejected"
        v = await draft_version(ad)
        res = await ad.post(f"{A}/samples/{sid}/ingest", json={"versionId": v["id"]})
        assert res.status_code == 409 and "sample_approved" in res.text
    assert (await db.execute(text("select count(*) from training_dataset_members where sample_id=:s"), {"s": smp.id})).scalar() == 0


# ===================================================================================================== ingestion
async def test_16_only_an_approved_record_is_ingested(db, world) -> None:
    w = world
    await ready_world(db, w)
    _, smp, sid = await candidate(db, w)
    await to_admin(db, w, sid)
    async with api(w.admin) as ad:
        v = await draft_version(ad)
        early = await ad.post(f"{A}/samples/{sid}/ingest", json={"versionId": v["id"]})
        assert early.status_code == 409 and "sample_approved" in early.text                                                      # pending_admin: refused
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "ok"})).status_code == 200
        el = (await ad.get(f"{A}/samples/{sid}/ingestion-eligibility?version_id={v['id']}")).json()
        assert el["eligible"] is True and {c["id"] for c in el["checks"] if c["ok"]} >= {
            "sample_approved", "admin_approval_valid", "consent_effective", "ai_training_consent", "teacher_labeling_consent", "two_teacher_gold_review", "recorded_after_policy"}
        ok = await ad.post(f"{A}/samples/{sid}/ingest", json={"versionId": v["id"]})
        assert ok.status_code == 200 and ok.json()["ingested"] is True
    (ing,) = await events(db, smp.source_record_id, "dataset_ingested")
    assert ing.actor_user_id == w.admin.id and ing.detail["version_id"] == v["id"] and ing.detail["member_id"]


async def test_17_ingestion_can_never_run_twice(db, world) -> None:
    w = world
    await ready_world(db, w)
    _, smp, sid = await candidate(db, w)
    await to_admin(db, w, sid)
    async with api(w.admin) as ad:
        assert (await ad.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "ok"})).status_code == 200
        v = await draft_version(ad)

    async def ingest():
        async with api(w.admin) as c:
            return (await c.post(f"{A}/samples/{sid}/ingest", json={"versionId": v["id"]})).status_code

    codes = await asyncio.gather(*[ingest() for _ in range(4)])
    assert codes.count(200) == 1 and codes.count(409) == 3, codes
    assert (await db.execute(text("select count(*) from training_dataset_members where sample_id=:s"), {"s": smp.id})).scalar() == 1


async def test_18_a_consent_revoked_before_ingestion_blocks_it(db, world) -> None:
    w = world
    await ready_world(db, w, w.s1, w.s2)
    _, s1, sid1 = await candidate(db, w, w.s1)
    await to_admin(db, w, sid1)
    async with api(w.admin) as ad:
        assert (await ad.post(f"{A}/samples/{sid1}/decision", json={"decision": "approved", "reason": "ok"})).status_code == 200
        v = await draft_version(ad)
        await consent_service.withdraw(db, w.s1, consent_service.TRAINING, "changed my mind")                 # the student's AI-training consent, AFTER the approval
        r = await ad.post(f"{A}/samples/{sid1}/ingest", json={"versionId": v["id"]})
        assert r.status_code == 409 and "ai_training_consent" in r.text
    # a Teacher who withdraws AFTER submitting does not invalidate the review made under consent (policy: consent at the time of the work)
    _, s2, sid2 = await candidate(db, w, w.s2)
    await to_admin(db, w, sid2)
    async with api(w.t1) as t:
        assert (await t.delete(LC)).status_code == 200
    async with api(w.admin) as ad:
        assert (await ad.post(f"{A}/samples/{sid2}/decision", json={"decision": "approved", "reason": "ok"})).status_code == 200
        el = (await ad.get(f"{A}/samples/{sid2}/ingestion-eligibility?version_id={v['id']}")).json()
        chk = {c["id"]: c for c in el["checks"]}
        assert chk["teacher_labeling_consent"]["ok"] is True and el["eligible"] is True
    assert len(await events(db, s1.source_record_id, "ingestion_refused")) == 1 and await events(db, s1.source_record_id, "dataset_ingested") == []


async def test_19_the_api_cannot_be_used_to_bypass_permissions(db, world, make_user) -> None:
    w = world
    await ready_world(db, w)
    _, _, sid = await candidate(db, w)
    async with api(w.t1) as t:
        assert (await t.post(f"{T}/student-queue/{sid}/claim")).status_code == 201
    outsider = await make_user(UserRole.TEACHER)                                                    # a consenting Teacher who did NOT claim it (IDOR)
    async with api(outsider) as o, api(w.s1) as st, api(w.admin) as ad:
        for path in (f"{T}/samples/{sid}", f"{T}/samples/{sid}/audio"):
            assert (await o.get(path)).status_code == 404
        assert (await o.post(f"{T}/samples/{sid}/revisions", json={"correctedTranscript": "x", "independent": False})).status_code == 404
        assert (await o.post(f"{T}/samples/{sid}/submit")).status_code == 404
        assert (await o.post(f"{T}/samples/{sid}/release")).status_code == 404
        assert (await o.post(f"{A}/samples/{sid}/decision", json={"decision": "approved", "reason": "x"})).status_code == 403
        assert (await o.post(f"{A}/samples/{sid}/ingest", json={"versionId": str(uuid.uuid4())})).status_code == 403
        for c in (st, ad):                                                                         # only a Teacher has a participation consent / the Teacher queue
            assert (await c.get(LC)).status_code == 403 and (await c.put(LC, json={"acknowledged": True, "version": lab.VERSION, "sha256": lab.SHA256})).status_code == 403
            assert (await c.get(f"{T}/student-queue")).status_code == 403
        assert (await st.get(f"{A}/samples")).status_code == 403
    # the participation consent itself cannot be forged for another user: the body carries no user id and the database refuses edits
    async with factory()() as s:
        with pytest.raises(DBAPIError):
            await s.execute(text("UPDATE user_consents SET user_id=:o WHERE user_id=:u"), {"o": outsider.id, "u": w.t1.id})


async def test_20_the_existing_student_speaking_workflow_is_unchanged(db, world, monkeypatch) -> None:
    w = world
    await ready_world(db, w)
    # (a) feature flag OFF (the DEV default): nothing is submitted automatically, the scored submission is untouched
    monkeypatch.setattr(config.get_settings(), "training_auto_submission_enabled", False)
    rec = await recording(db, w.s1)
    assert (await auto.submit_if_eligible(db, rec.id)) == {"outcome": "skipped", "reason": "feature_off", "sample_id": None}
    assert await samples_of(db, rec.id) == [] and rec.evaluation and rec.transcript_text
    # (b) the student's explicit per-recording consent (Round 13/14 path) still routes the recording to the Teacher queue
    st = await per_recording.status(db, user=w.s1, submission_id=rec.id)
    assert st["eligibility"]["can_consent"] is True
    p = st["policy"]
    out = await per_recording.grant(db, user=w.s1, submission_id=rec.id, acknowledged=True, policy_version=p["version"], policy_sha256=p["sha256"])
    assert out["consent_effective"] is True and out["sample_status"] == "pending_teacher_review"
    # (c) a Teacher's participation consent never stands in for a student consent: withdraw the student's consent -> gone from every queue
    (smp,) = await samples_of(db, rec.id)
    await per_recording.withdraw(db, user=w.s1, submission_id=rec.id)
    async with api(w.t1) as t:
        assert str(smp.id) not in [q["sample_id"] for q in (await t.get(f"{T}/student-queue?limit=100")).json()]
