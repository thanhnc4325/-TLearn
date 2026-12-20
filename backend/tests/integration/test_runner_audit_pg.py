"""Runner audit integrity (migration p7l2h4j6e8g0) against a REAL scratch PostgreSQL: every transition of the evaluation / resume queues has an append-only event with a stable actor,
request/job/model identity, digest, attempt and timestamp; duplicates, retries, crashes (lease expiry), concurrent workers and forged or missing actors are covered.
Skipped unless TLEARN_SCRATCH_DB_TEST=1 (conftest guard)."""
import asyncio
import types
import uuid

import pytest
from conftest import SCRATCH
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_runner_service_pg import (  # noqa: F401  (fixtures and helpers shared with the runner suite)
    baseline_id,
    cancel_all_live,
    candidate,
    factory,
    failed_parent,
    locked_dataset,
    new_request,
)

from app.models.enums import UserRole
from app.services.ai import center_service as center
from app.services.ai import eval_analysis, runner_service as rs

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")


async def events(db, request_id):
    rows = (await db.execute(text("select id, actor, instance, queue, event_type, from_status, to_status, phase, attempt, job_id, child_job_id, model_version_id, baseline_version_id, "
                                  "model_fingerprint, digest, digest_kind, payload from ai_runner_audit_events where request_id = :r order by id"), {"r": request_id})).mappings().all()
    return [dict(r) for r in rows]


@pytest.mark.asyncio
async def test_every_transition_of_an_evaluation_has_an_attributed_event_with_model_identity(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    cand = await candidate(db, admin, sha="c" * 64)
    rid = await new_request(db, admin, await locked_dataset(db), cand=cand)
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "audit-runner-1")
        await rs.heartbeat(s, "evaluation", rid, "audit-runner-1", phase="verifying")
        await rs.heartbeat(s, "evaluation", rid, "audit-runner-1", phase="verifying")      # same phase again: lease renewal, not a transition
        await rs.heartbeat(s, "evaluation", rid, "audit-runner-1", phase="running")
        await rs.retry_or_fail(s, "evaluation", rid, "audit-runner-1", reason="arm_crashed", retryable=True)
    await db.execute(text("update ai_evaluation_requests set next_attempt_at = now() - interval '1 second' where id = :i"), {"i": rid})
    await db.commit()
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "audit-runner-2")
        await rs.retry_or_fail(s, "evaluation", rid, "audit-runner-2", reason="candidate_digest_mismatch", retryable=False)
    ev = await events(db, rid)
    assert [(e["event_type"], e["attempt"]) for e in ev] == [("claimed", 1), ("phase:verifying", 1), ("phase:running", 1), ("retry_wait", 1), ("claimed", 2), ("failed", 2)]
    assert {e["actor"] for e in ev} == {"system:evaluation-runner"} and [e["instance"] for e in ev] == ["audit-runner-1"] * 4 + ["audit-runner-2"] * 2
    assert all(e["queue"] == "evaluation" and e["model_version_id"] == cand.id and e["model_fingerprint"] == cand.fingerprint and e["digest"] == "c" * 64 and e["digest_kind"] == "artifact_sha256" for e in ev)
    assert ev[0]["from_status"] == "queued" and ev[0]["to_status"] == "running" and ev[3]["to_status"] == "queued" and ev[5]["to_status"] == "failed"
    assert ev[3]["payload"]["last_error"] == "arm_crashed" and ev[5]["payload"]["failure_reason"] == "candidate_digest_mismatch"
    assert ev[0]["baseline_version_id"] is not None


@pytest.mark.asyncio
async def test_the_audit_log_is_append_only_for_every_role_and_cannot_be_forged(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    rid = await new_request(db, admin, await locked_dataset(db))
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "audit-runner-3")
    first = (await events(db, rid))[0]
    for stmt in ("update ai_runner_audit_events set actor = 'system:resume-runner' where id = :i", "delete from ai_runner_audit_events where id = :i", "truncate ai_runner_audit_events"):
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt), {"i": first["id"]})
        await db.rollback()
    with pytest.raises(DBAPIError):          # a second row for the same (queue, request, attempt, event) cannot be inserted by hand either
        await db.execute(text("insert into ai_runner_audit_events (actor, queue, request_id, event_type, to_status, attempt) values ('system:evaluation-runner','evaluation', :r, 'claimed', 'running', 1)"), {"r": rid})
    await db.rollback()
    with pytest.raises(DBAPIError):          # an actor outside the stable identities is refused by the table itself
        await db.execute(text("insert into ai_runner_audit_events (actor, queue, request_id, event_type, to_status, attempt) values ('system:evil','evaluation', :r, 'x', 'running', 9)"), {"r": rid})
    await db.rollback()
    if (await db.execute(text("select to_regrole('tl_app') is not null"))).scalar():
        priv = (await db.execute(text("select has_table_privilege('tl_app','ai_runner_audit_events','SELECT'), has_table_privilege('tl_app','ai_runner_audit_events','INSERT'), "
                                      "has_table_privilege('tl_app','ai_runner_audit_events','UPDATE'), has_table_privilege('tl_app','ai_runner_audit_events','DELETE')"))).one()
        assert tuple(priv) in ((True, False, False, False), (False, False, False, False)), priv     # SELECT only (or nothing before the policy script ran); never INSERT: only the trigger writes
    assert len(await events(db, rid)) == 1


@pytest.mark.asyncio
async def test_a_transition_without_a_stable_actor_is_refused_and_leaves_no_trace(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    rid = await new_request(db, admin, await locked_dataset(db))
    async with factory() as s:        # a fresh session: no actor setting
        with pytest.raises(DBAPIError):
            await s.execute(text("update ai_evaluation_requests set cancel_requested = true, status = 'cancelled', finished_at = now() where id = :i"), {"i": rid})
        await s.rollback()
        with pytest.raises(DBAPIError):
            await s.execute(text("select set_config('app.runner_actor', 'system:evil', true)"))
            await s.execute(text("update ai_evaluation_requests set cancel_requested = true, status = 'cancelled', finished_at = now() where id = :i"), {"i": rid})
        await s.rollback()
    assert (await db.execute(text("select status from ai_evaluation_requests where id = :i"), {"i": rid})).scalar() == "queued"
    assert await events(db, rid) == []


@pytest.mark.asyncio
async def test_concurrent_workers_produce_exactly_one_claim_event_per_request(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    dsv = await locked_dataset(db)
    ids = [await new_request(db, admin, dsv) for _ in range(6)]

    async def claimer(n):
        async with factory() as s:
            return await rs.claim_next(s, "evaluation", f"audit-w{n}")

    got = [g for g in await asyncio.gather(*[claimer(n) for n in range(20)]) if g]
    assert len(got) == 6
    by_instance = {g["id"]: g["lease_owner"] for g in got}
    for rid in ids:
        ev = await events(db, rid)
        assert [(e["event_type"], e["attempt"]) for e in ev] == [("claimed", 1)] and ev[0]["instance"] == by_instance[str(rid)]


@pytest.mark.asyncio
async def test_a_crashed_worker_is_recorded_as_lease_expiry_then_timed_out(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    rid = await new_request(db, admin, await locked_dataset(db), max_attempts=2)
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "doomed-1")
        await rs.heartbeat(s, "evaluation", rid, "doomed-1", lease_seconds=-5)
    async with factory() as s:
        await rs.recover_stale(s, "evaluation")
    await db.execute(text("update ai_evaluation_requests set next_attempt_at = now() - interval '1 second' where id = :i"), {"i": rid})
    await db.commit()
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "doomed-2")
        await rs.heartbeat(s, "evaluation", rid, "doomed-2", lease_seconds=-5)
    async with factory() as s:
        await rs.recover_stale(s, "evaluation")
    ev = await events(db, rid)
    assert [(e["event_type"], e["attempt"], e["instance"]) for e in ev] == [("claimed", 1, "doomed-1"), ("lease_expired_requeued", 1, "stale-lease-recovery"), ("claimed", 2, "doomed-2"), ("timed_out", 2, "stale-lease-recovery")]
    assert ev[1]["payload"]["last_error"] == "lease_expired" and ev[3]["payload"]["failure_reason"] == "timed_out" and {e["actor"] for e in ev} == {"system:evaluation-runner"}


@pytest.mark.asyncio
async def test_an_admin_cancel_is_attributed_to_the_admin_and_events_outlive_the_request(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    rid = await new_request(db, admin, await locked_dataset(db))
    async with factory() as s:
        out = await center.cancel_evaluation_request(s, admin, rid, types.SimpleNamespace(reason="audit test cancel"), f"k-{uuid.uuid4().hex}")
    assert out["result"] == "cancelled"
    ev = await events(db, rid)
    assert [(e["event_type"], e["actor"]) for e in ev] == [("cancelled", f"admin:{admin.id}")]
    # the request row can never disappear or be rewritten, and the event stays queryable
    assert (await db.execute(text("select count(*) from ai_runner_audit_events where request_id = :r"), {"r": rid})).scalar() == 1


@pytest.mark.asyncio
async def test_a_completed_evaluation_records_the_digest_actually_used(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    cand = await candidate(db, admin, sha="d" * 64)
    rid = await new_request(db, admin, await locked_dataset(db), cand=cand)
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "fin-audit")
        inp = await rs.eval_inputs(s, rid, "fin-audit")
    items = [dict(i, reference={"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 12.0}) for i in inp["items"]]
    from test_runner_service_pg import raw_ok
    good = {i["item_id"]: {"item_id": i["item_id"], "status": "ok", "scores": {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 12.0}, "raw": raw_ok(), "latency_ms": 1} for i in items}
    analysis = eval_analysis.analyze(items, good, good)
    async with factory() as s:
        await rs.complete_evaluation(s, rid, "fin-audit", analysis=analysis, candidate_digest="e" * 64, baseline_digest="9" * 64, duration_seconds=1.0)
    ev = await events(db, rid)
    assert [e["event_type"] for e in ev] == ["claimed", "completed"] and ev[-1]["digest"] == "e" * 64 and ev[-1]["to_status"] == "completed"
    async with factory() as s:        # an idempotent repeat adds no event
        await rs.complete_evaluation(s, rid, "fin-audit", analysis=analysis, candidate_digest="e" * 64, baseline_digest="9" * 64, duration_seconds=1.0)
    assert len(await events(db, rid)) == 2


@pytest.mark.asyncio
async def test_resume_transitions_carry_parent_child_and_checkpoint_digest(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    parent, _ = await failed_parent(db, admin, step=4)
    rid = (await db.execute(text("insert into ai_training_resume_requests (requested_by, parent_job_id, resume_from_step) values (:u, :p, 4) returning id"), {"u": admin.id, "p": parent})).scalar()
    await db.commit()
    async with factory() as s:
        await rs.claim_next(s, "resume", "res-audit")
        await rs.heartbeat(s, "resume", rid, "res-audit", phase="validating_checkpoint")
    sha = "5" * 64
    child = (await db.execute(text("insert into ai_training_jobs (dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed, requested_by, parent_job_id, resume_from_step, resume_checkpoint_sha256) "
                                   "select dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed, requested_by, id, 4, :h from ai_training_jobs where id = :p returning id"), {"h": sha, "p": parent})).scalar()
    await db.commit()
    async with factory() as s:
        await rs.complete_resume(s, rid, "res-audit", child_job_id=child, checkpoint_sha256=sha)
    ev = await events(db, rid)
    assert [e["event_type"] for e in ev] == ["claimed", "phase:validating_checkpoint", "completed"]
    assert all(e["actor"] == "system:resume-runner" and e["queue"] == "resume" and e["job_id"] == parent for e in ev)
    assert ev[-1]["child_job_id"] == child and ev[-1]["digest"] == sha and ev[-1]["digest_kind"] == "checkpoint_sha256" and ev[0]["digest"] is None


@pytest.mark.asyncio
async def test_the_admin_api_exposes_the_runner_events_read_only_to_admins_only(db, make_user, factory):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.v1 import admin_ai_center
    from app.core.deps import get_current_user
    from app.db.session import get_db

    admin, student = await make_user(UserRole.ADMIN), await make_user(UserRole.STUDENT)
    await cancel_all_live(db)
    rid = await new_request(db, admin, await locked_dataset(db))
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "api-audit")

    async def override():
        async with factory() as s:
            yield s

    def client(user):
        app = FastAPI()
        app.include_router(admin_ai_center.router, prefix="/api/v1")
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_db] = override
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")

    url = "/api/v1/admin/ai/center/audit/runner"
    async with client(admin) as c:
        r = await c.get(f"{url}?request_id={rid}")
        assert r.status_code == 200 and [e["event_type"] for e in r.json()["items"]] == ["claimed"] and r.json()["items"][0]["actor"] == "system:evaluation-runner"
        assert (await c.get(f"{url}?queue=evil")).status_code == 422 and (await c.get(f"{url}?request_id=not-a-uuid")).status_code == 422
        assert (await c.post(url, json={})).status_code == 405 and (await c.delete(url)).status_code == 405
    async with client(student) as c:
        assert (await c.get(url)).status_code == 403
