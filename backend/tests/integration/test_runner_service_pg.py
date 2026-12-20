"""Lease-based request runners against a REAL scratch PostgreSQL (migration o6k1g3i5d7f9): claim atomicity under concurrency, leases, heartbeat, stale recovery, retry/backoff,
timeout, cancellation, transition guards, idempotent completion, input verification and the resume queue. No model, GPU or network. Skipped unless TLEARN_SCRATCH_DB_TEST=1."""
import asyncio
import json
import uuid

import pytest
from conftest import SCRATCH
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_ai_dataset_pg import silver_set, tag_covering_splits

from app.models.enums import AiModelOrigin, AiModelType, AiTask, UserRole
from app.services.ai import eval_analysis, runner_service as rs
from app.services.ai.model_registry import service as reg
from app.services.ai.training import dataset_service as ds

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
ART = "training/runs/{}/artifact"


@pytest.fixture
def factory(db_engine):
    return async_sessionmaker(db_engine, expire_on_commit=False)


async def baseline_id(db, admin):
    base = (await db.execute(text("select id from ai_model_versions where is_baseline limit 1"))).scalar()
    if base is None:
        from app.core.config import get_settings
        tag = get_settings().ollama_chat_model
        await db.execute(text("insert into ai_bootstrap_authorizations (model_key, artifact_ref, artifact_digest, approval_reference, operator_note) values (:k,:r,:d,'CR-M4-TEST','synthetic')"),
                         {"k": reg.slugify(tag), "r": tag, "d": "9" * 64})
        await db.commit()
        base = (await reg.bootstrap_baseline(db, actor=admin, installed_digest="9" * 64)).id
    return base


async def candidate(db, admin, *, artifact_ref=None, sha="a" * 64):
    key = f"rc-{uuid.uuid4().hex[:8]}"
    ref = artifact_ref or ART.format(uuid.uuid4())
    base = f"rb-{uuid.uuid4().hex[:6]}"
    await reg.register_version(db, actor=admin, model_key=base, display_name="b", model_type=AiModelType.BASE, version_label="v1", origin=AiModelOrigin.EXTERNAL_PULL, artifact_ref=base, tasks=[AiTask.SPEAKING_SUBMISSION_EVAL])
    return await reg.register_version(db, actor=admin, model_key=key, display_name=key, model_type=AiModelType.FINE_TUNED, version_label="v1", origin=AiModelOrigin.TRAINING_OUTPUT,
                                      artifact_ref=ref, artifact_sha256=sha, tasks=[AiTask.SPEAKING_SUBMISSION_EVAL], base_model_key=base)


async def locked_dataset(db) -> uuid.UUID:
    tag = tag_covering_splits(11, groups=30)
    d = await ds.create_dataset(db, name=f"rn-{uuid.uuid4().hex[:10]}", kind="synthetic_silver")
    v = await ds.create_version(db, dataset_id=d.id)
    await ds.ingest(db, version_id=v.id, records=silver_set(tag))
    await ds.validate_version(db, version_id=v.id)
    await ds.lock_version(db, version_id=v.id, seed=11)
    await db.commit()
    return v.id


async def new_request(db, admin, dsv, *, cand=None, max_attempts=2):
    base = await baseline_id(db, admin)
    cand = cand or await candidate(db, admin)
    cfg = json.dumps({"temperature": 0.0, "seed": 42, "think": False, "max_new_tokens": 1100})
    rid = (await db.execute(text("insert into ai_evaluation_requests (requested_by, candidate_version_id, baseline_version_id, dataset_version_id, split, eval_config, eval_config_sha256, max_attempts) "
                                 "values (:u, :c, :b, :d, 'val', cast(:cfg as jsonb), :sha, :m) returning id"), {"u": admin.id, "c": cand.id, "b": base, "d": dsv, "cfg": cfg, "sha": "c" * 64, "m": max_attempts})).scalar()
    await db.commit()
    return rid


async def cancel_all_live(db):
    """Shared scratch database: close live requests the way the product does (graceful cancel), never by deleting."""
    await db.execute(text("select set_config('app.runner_actor', 'system:evaluation-runner', true)"))   # test housekeeping is attributed like any transition
    await db.execute(text("update ai_evaluation_requests set cancel_requested = true where status = 'running'"))
    await db.execute(text("update ai_evaluation_requests set status = 'cancelled', cancel_requested = true, finished_at = now() where status = 'queued'"))
    await db.execute(text("select set_config('app.runner_actor', 'system:resume-runner', true)"))
    await db.execute(text("update ai_training_resume_requests set status = 'cancelled', cancel_requested = true, finished_at = now() where status = 'queued'"))
    await db.commit()


async def status(db, rid, table="ai_evaluation_requests"):
    return (await db.execute(text(f"select status, phase, attempt, lease_owner, last_error, failure_reason, next_attempt_at is not null as waiting from {table} where id = :i"), {"i": rid})).mappings().one()


@pytest.mark.asyncio
async def test_claim_sets_an_unexpired_lease_and_increments_the_attempt(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    rid = await new_request(db, admin, await locked_dataset(db))
    async with factory() as s:
        row = await rs.claim_next(s, "evaluation", "runner-a")
    assert row["id"] == str(rid) and row["status"] == "running" and row["attempt"] == 1 and row["lease_owner"] == "runner-a" and row["phase"] == "claimed"
    st = await status(db, rid)
    assert st["status"] == "running" and st["attempt"] == 1
    async with factory() as s:
        assert await rs.claim_next(s, "evaluation", "runner-b") is None, "nothing else to claim"


@pytest.mark.asyncio
async def test_concurrent_claimers_never_own_the_same_request(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    dsv = await locked_dataset(db)
    ids = {str(await new_request(db, admin, dsv)) for _ in range(8)}

    async def claimer(n):
        async with factory() as s:
            return await rs.claim_next(s, "evaluation", f"runner-{n}")

    got = await asyncio.gather(*[claimer(n) for n in range(24)])
    claimed = [g["id"] for g in got if g]
    assert sorted(claimed) == sorted(ids), "every request claimed, by exactly one runner"
    assert len(claimed) == len(set(claimed)) == 8 and all(g["attempt"] == 1 for g in got if g)
    assert sum(1 for g in got if g is None) == 16


@pytest.mark.asyncio
async def test_heartbeat_belongs_to_the_owner_only_and_reports_cancel_requests(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    rid = await new_request(db, admin, await locked_dataset(db))
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "owner-1")
    async with factory() as s:
        ok = await rs.heartbeat(s, "evaluation", rid, "owner-1", phase="running")
        stranger = await rs.heartbeat(s, "evaluation", rid, "owner-2")
    assert ok["ok"] is True and ok["cancel_requested"] is False and stranger["ok"] is False
    assert (await status(db, rid))["phase"] == "running"
    await db.execute(text("select set_config('app.runner_actor', 'system:evaluation-runner', true)"))   # test housekeeping is attributed like any transition
    await db.execute(text("update ai_evaluation_requests set cancel_requested = true where id = :i"), {"i": rid})
    await db.commit()
    async with factory() as s:
        assert (await rs.heartbeat(s, "evaluation", rid, "owner-1"))["cancel_requested"] is True
        assert (await rs.acknowledge_cancel(s, "evaluation", rid, "owner-2"))["cancelled"] is False
        assert (await rs.acknowledge_cancel(s, "evaluation", rid, "owner-1"))["cancelled"] is True
    assert (await status(db, rid))["status"] == "cancelled"


@pytest.mark.asyncio
async def test_a_dead_runner_is_recovered_into_retry_wait_then_times_out(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    rid = await new_request(db, admin, await locked_dataset(db), max_attempts=2)
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "dead-runner")
        await rs.heartbeat(s, "evaluation", rid, "dead-runner", lease_seconds=-5)         # the lease is now expired: the runner "died"
    async with factory() as s:
        assert (await rs.recover_stale(s, "evaluation"))["requeued"] >= 1
    st = await status(db, rid)
    assert st["status"] == "queued" and st["attempt"] == 1 and st["waiting"] is True and st["lease_owner"] is None and st["last_error"] == "lease_expired"
    async with factory() as s:
        assert await rs.claim_next(s, "evaluation", "runner-x") is None, "retry wait: the backoff has not elapsed"
    await db.execute(text("update ai_evaluation_requests set next_attempt_at = now() - interval '1 second' where id = :i"), {"i": rid})
    await db.commit()
    async with factory() as s:
        again = await rs.claim_next(s, "evaluation", "runner-y")
        await rs.heartbeat(s, "evaluation", rid, "runner-y", lease_seconds=-5)
    assert again["attempt"] == 2
    async with factory() as s:
        assert (await rs.recover_stale(s, "evaluation"))["failed_timed_out"] >= 1
    st = await status(db, rid)
    assert st["status"] == "failed" and st["failure_reason"] == "timed_out" and st["attempt"] == 2


@pytest.mark.asyncio
async def test_retry_or_fail_distinguishes_infrastructure_from_permanent_failures(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    dsv = await locked_dataset(db)
    r1, r2, r3 = await new_request(db, admin, dsv), await new_request(db, admin, dsv), await new_request(db, admin, dsv)
    async with factory() as s:
        for _ in range(3):
            await rs.claim_next(s, "evaluation", "wrk")
        assert (await rs.retry_or_fail(s, "evaluation", r1, "wrk", reason="arm_crashed", retryable=True))["outcome"] == "retry_wait"
        assert (await rs.retry_or_fail(s, "evaluation", r2, "wrk", reason="candidate_digest_mismatch", retryable=False))["outcome"] == "failed"
        assert (await rs.retry_or_fail(s, "evaluation", r3, "someone-else", reason="x", retryable=True))["outcome"] == "not_owner"
    assert (await status(db, r1))["status"] == "queued" and (await status(db, r2))["status"] == "failed" and (await status(db, r3))["status"] == "running"
    assert rs.backoff_seconds(1) == 60 and rs.backoff_seconds(2) == 120 and rs.backoff_seconds(30) == rs.MAX_BACKOFF_SECONDS
    # a request cancelled while it runs is cancelled, not retried
    await db.execute(text("select set_config('app.runner_actor', 'system:evaluation-runner', true)"))   # test housekeeping is attributed like any transition
    await db.execute(text("update ai_evaluation_requests set cancel_requested = true where id = :i"), {"i": r3})
    await db.commit()
    async with factory() as s:
        assert (await rs.retry_or_fail(s, "evaluation", r3, "wrk", reason="aborted", retryable=True))["outcome"] == "cancelled"


@pytest.mark.asyncio
async def test_the_database_refuses_illegal_transitions_and_identity_changes(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    rid = await new_request(db, admin, await locked_dataset(db))

    async def refused(sql, **p):
        try:
            await db.execute(text(sql), {"i": rid, **p})
            await db.commit()
        except DBAPIError:
            await db.rollback()
            return True
        await db.rollback()
        return False

    assert await refused("update ai_evaluation_requests set status = 'completed' where id = :i")                                  # queued -> completed
    assert await refused("update ai_evaluation_requests set status = 'running', lease_owner = 'x' where id = :i")                  # claim without lease/attempt
    assert await refused("update ai_evaluation_requests set status = 'running', lease_owner = 'x', lease_expires_at = now() - interval '1 minute', attempt = 1 where id = :i")  # expired lease
    assert await refused("update ai_evaluation_requests set max_attempts = 5 where id = :i")
    assert await refused("update ai_evaluation_requests set split = 'test' where id = :i")
    assert await refused("delete from ai_evaluation_requests where id = :i")
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "guard-owner")
    assert await refused("update ai_evaluation_requests set lease_owner = 'thief' where id = :i")
    assert await refused("update ai_evaluation_requests set attempt = 0 where id = :i")
    assert await refused("update ai_evaluation_requests set status = 'queued', lease_owner = null, lease_expires_at = null where id = :i")        # retry without next_attempt_at
    async with factory() as s:
        await rs.retry_or_fail(s, "evaluation", rid, "guard-owner", reason="x", retryable=False)
    assert await refused("update ai_evaluation_requests set status = 'queued', failure_reason = 'reopen' where id = :i")             # finished rows are immutable
    assert await refused("update ai_evaluation_requests set last_error = 'tamper' where id = :i")


@pytest.mark.asyncio
async def test_eval_inputs_are_verified_and_permanent_problems_are_named(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    dsv = await locked_dataset(db)
    good = await new_request(db, admin, dsv)
    badref = await new_request(db, admin, dsv, cand=await candidate(db, admin, artifact_ref=f"../../etc/passwd-{uuid.uuid4().hex[:8]}"))
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "inp")
        await rs.claim_next(s, "evaluation", "inp")
    async with factory() as s:
        ok = await rs.eval_inputs(s, good, "inp")
        bad = await rs.eval_inputs(s, badref, "inp")
        with pytest.raises(rs.RunnerError):
            await rs.eval_inputs(s, good, "not-the-owner")
    if ok["baseline"]["is_baseline"] and "baseline_not_the_registered_active_baseline" not in ok["problems"]:
        assert ok["problems"] == [] and ok["dataset"]["hash_verified"] is True and len(ok["items"]) > 0
    assert "candidate_not_a_training_artifact_path" in bad["problems"]


def raw_ok(content=30.0, grammar=20.0, vocabulary=15.0, fluency=12.0) -> str:
    from tests.unit.test_scoring_execution import make_eval
    ev = make_eval(content, grammar, vocabulary, fluency).model_dump(mode="json")
    return json.dumps({k: ev[k] for k in ("rubric_breakdown", "overall_feedback", "grammar_notes", "vocabulary_notes", "fluency_notes", "corrected_version", "strengths", "suggestions")})


@pytest.mark.asyncio
async def test_completing_an_evaluation_records_two_immutable_runs_once_and_never_a_pass(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    dsv = await locked_dataset(db)
    rid = await new_request(db, admin, dsv)
    promoted_before = (await db.execute(text("select count(*) from ai_model_versions where status in ('approved','active') and not is_baseline"))).scalar()
    async with factory() as s:
        await rs.claim_next(s, "evaluation", "fin")
        inp = await rs.eval_inputs(s, rid, "fin")
    items = [dict(i, reference={"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 12.0}) for i in inp["items"]]
    good = {i["item_id"]: {"item_id": i["item_id"], "status": "ok", "scores": {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 12.0}, "raw": raw_ok(), "latency_ms": 1000} for i in items}
    analysis = eval_analysis.analyze(items, good, good)
    assert analysis["verdict"] == "INCONCLUSIVE" and all(analysis["gates"].values())        # silver-only: all gates pass, still never PASS
    bad = {k: dict(v, status="malformed", scores=None) for k, v in list(good.items())}
    assert eval_analysis.analyze(items, bad, good)["verdict"] == "FAIL"
    async with factory() as s:
        out = await rs.complete_evaluation(s, rid, "fin", analysis=analysis, candidate_digest="a" * 64, baseline_digest="9" * 64, duration_seconds=12.5)
    assert out["verdict"] == "INCONCLUSIVE"
    runs = (await db.execute(text("select is_baseline, verdict, status, subject_digest, label_kind from ai_evaluation_runs where id in (:c, :b) order by is_baseline"), {"c": uuid.UUID(out["candidate_run_id"]), "b": uuid.UUID(out["baseline_run_id"])})).all()
    assert [(r[0], r[1], r[2], r[4]) for r in runs] == [(False, "inconclusive", "completed", "silver"), (True, None, "completed", "silver")]
    st = (await db.execute(text("select status, phase, candidate_run_id, baseline_run_id, actual_candidate_digest, result_summary->>'verdict' from ai_evaluation_requests where id = :i"), {"i": rid})).one()
    assert st[0] == "completed" and st[1] == "done" and str(st[2]) == out["candidate_run_id"] and st[4] == "a" * 64 and st[5] == "INCONCLUSIVE"
    n_runs = (await db.execute(text("select count(*) from ai_evaluation_runs"))).scalar()
    async with factory() as s:
        again = await rs.complete_evaluation(s, rid, "fin", analysis=analysis, candidate_digest="a" * 64, baseline_digest="9" * 64, duration_seconds=1)
    assert again["already_completed"] is True and (await db.execute(text("select count(*) from ai_evaluation_runs"))).scalar() == n_runs, "a repeat adds nothing"
    with pytest.raises(DBAPIError):
        await db.execute(text("update ai_evaluation_runs set verdict = 'pass' where id = :i"), {"i": uuid.UUID(out["candidate_run_id"])})
    await db.rollback()
    # nothing was registered, approved or activated
    assert (await db.execute(text("select count(*) from ai_model_versions where status in ('approved','active') and not is_baseline"))).scalar() == promoted_before


async def failed_parent(db, admin, *, step=12):
    dsv = await locked_dataset(db)
    sha = "d" * 64
    jid = (await db.execute(text("insert into ai_training_jobs (dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed, requested_by) "
                                 "values (:d, :s, 'Qwen/Qwen3-1.7B', '70d244cc86ccca08cf5af4e1e306ecf908b1ad5e', '{}'::jsonb, :c, 42, :u) returning id"), {"d": dsv, "s": sha, "c": "e" * 64, "u": admin.id})).scalar()
    await db.execute(text("update ai_training_jobs set status = 'running', started_at = now() where id = :j"), {"j": jid})
    await db.execute(text("insert into ai_training_events (job_id, kind, step, message) values (:j, 'log', :s, 'checkpoint saved')"), {"j": jid, "s": step})
    await db.execute(text("update ai_training_jobs set status = 'failed', finished_at = now(), failure_reason = 'synthetic' where id = :j"), {"j": jid})
    await db.commit()
    return jid, dsv


@pytest.mark.asyncio
async def test_resume_queue_claims_prechecks_and_completes_only_with_a_child_carrying_the_verified_digest(db, make_user, factory):
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    parent, dsv = await failed_parent(db, admin, step=12)
    rid = (await db.execute(text("insert into ai_training_resume_requests (requested_by, parent_job_id, resume_from_step) values (:u, :p, 12) returning id"), {"u": admin.id, "p": parent})).scalar()
    await db.commit()
    with pytest.raises(DBAPIError):          # one live request per parent
        await db.execute(text("insert into ai_training_resume_requests (requested_by, parent_job_id, resume_from_step) values (:u, :p, 12)"), {"u": admin.id, "p": parent})
    await db.rollback()
    await db.refresh(admin)
    async with factory() as s:
        row = await rs.claim_next(s, "resume", "res-1")
    assert row["id"] == str(rid) and row["attempt"] == 1
    async with factory() as s:
        pre = await rs.resume_precheck(s, rid, "res-1")
    assert pre["problems"] == []
    # a request for a step the trainer never recorded is a permanent problem
    parent2, _ = await failed_parent(db, admin, step=7)
    r2 = (await db.execute(text("insert into ai_training_resume_requests (requested_by, parent_job_id, resume_from_step) values (:u, :p, 99) returning id"), {"u": admin.id, "p": parent2})).scalar()
    await db.commit()
    async with factory() as s:
        await rs.claim_next(s, "resume", "res-1")
        assert "step_not_recorded_by_the_trainer" in (await rs.resume_precheck(s, r2, "res-1"))["problems"]
    # the child row as the trainer's `submit-resume` creates it (identity copied from the parent, lineage columns set)
    sha = "f" * 64
    child = (await db.execute(text("insert into ai_training_jobs (dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed, requested_by, parent_job_id, resume_from_step, resume_checkpoint_sha256) "
                                   "select dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed, requested_by, id, 12, :h from ai_training_jobs where id = :p returning id"), {"h": sha, "p": parent})).scalar()
    await db.commit()
    async with factory() as s:
        with pytest.raises(rs.RunnerError):
            await rs.complete_resume(s, rid, "res-1", child_job_id=child, checkpoint_sha256="0" * 64)        # a different digest than the child carries
        ok = await rs.complete_resume(s, rid, "res-1", child_job_id=child, checkpoint_sha256=sha)
        again = await rs.complete_resume(s, rid, "res-1", child_job_id=child, checkpoint_sha256=sha)
    assert ok["child_status"] == "queued" and again["already_completed"] is True
    st = (await db.execute(text("select status, phase, child_job_id, checkpoint_sha256 from ai_training_resume_requests where id = :i"), {"i": rid})).one()
    assert st[0] == "completed" and st[1] == "done" and st[2] == child and st[3] == sha
    # the queued child job is NOT started by the runner: it is only enqueued
    assert (await db.execute(text("select status from ai_training_jobs where id = :c"), {"c": child})).scalar() == "queued"
    await db.execute(text("select set_config('app.runner_actor', 'system:resume-runner', true)"))
    await db.execute(text("update ai_training_resume_requests set status = 'cancelled', finished_at = now() where id = :i and status = 'queued'"), {"i": r2})
    await db.commit()


@pytest.mark.asyncio
async def test_a_child_created_by_a_crashed_attempt_is_adopted_not_duplicated(db, make_user, factory):
    """Crash safety: attempt 1 created the child and died before completing the request; attempt 2's precheck offers that child for adoption and the request completes with it."""
    admin = await make_user(UserRole.ADMIN)
    await cancel_all_live(db)
    parent, _ = await failed_parent(db, admin, step=9)
    rid = (await db.execute(text("insert into ai_training_resume_requests (requested_by, parent_job_id, resume_from_step, max_attempts) values (:u, :p, 9, 2) returning id"), {"u": admin.id, "p": parent})).scalar()
    await db.commit()
    async with factory() as s:
        await rs.claim_next(s, "resume", "crash-1")
    sha = "7" * 64
    child = (await db.execute(text("insert into ai_training_jobs (dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed, requested_by, parent_job_id, resume_from_step, resume_checkpoint_sha256) "
                                   "select dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed, requested_by, id, 9, :h from ai_training_jobs where id = :p returning id"), {"h": sha, "p": parent})).scalar()
    await db.commit()
    async with factory() as s:
        await rs.heartbeat(s, "resume", rid, "crash-1", lease_seconds=-5)        # the first runner died
        await rs.recover_stale(s, "resume")
    await db.execute(text("update ai_training_resume_requests set next_attempt_at = now() - interval '1 second' where id = :i"), {"i": rid})
    await db.commit()
    async with factory() as s:
        assert (await rs.claim_next(s, "resume", "crash-2"))["attempt"] == 2
        pre = await rs.resume_precheck(s, rid, "crash-2")
        assert pre["problems"] == [] and pre["existing_child"]["id"] == str(child) and pre["existing_child"]["resume_checkpoint_sha256"] == sha
        done = await rs.complete_resume(s, rid, "crash-2", child_job_id=child, checkpoint_sha256=sha)
    assert done["child_status"] == "queued"
    assert (await db.execute(text("select count(*) from ai_training_jobs where parent_job_id = :p"), {"p": parent})).scalar() == 1, "no duplicate child"
