"""Admin AI Center against a REAL scratch PostgreSQL (migrations applied up to n5j0f2h4c6e8), driven through the real router.
Synthetic data only. Skipped unless TLEARN_SCRATCH_DB_TEST=1 and DATABASE_URL names a scratch database (conftest guard).
Covers: Admin-only access, dataset eligibility (Gold excluded), job creation + idempotency + one-active-job rule, graceful cancel, resume from a recorded checkpoint,
evaluation requests (identity checks), approval identity binding, audit rows, immutability backstops, and the absence of any activation route."""
import json
import uuid

import pytest
from conftest import SCRATCH
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import admin_ai_center
from app.core.config import get_settings
from app.core.deps import get_current_user
from app.db.session import get_db
from app.models.enums import AiModelOrigin, AiModelStatus, AiModelType, AiTask, UserRole
from app.services.ai.model_registry import service as reg

pytestmark = pytest.mark.skipif(not SCRATCH, reason="scratch-DB test")
C = "/api/v1/admin/ai/center"
_STATE: dict = {}
ART_REF = "training/runs/{}/artifact"
CFG = {"micro_batch_size": 1, "grad_accum_steps": 16, "prompt_profile": "compact_v2"}


async def _db_override():
    async with _STATE["factory"]() as session:
        yield session


@pytest.fixture(autouse=True)
def _wire(db_engine):
    _STATE["factory"] = async_sessionmaker(db_engine, expire_on_commit=False)


def make_app(user):
    app = FastAPI()
    app.include_router(admin_ai_center.router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = _db_override
    return app


def client(user):
    return AsyncClient(transport=ASGITransport(app=make_app(user)), base_url="http://t")


def idem() -> dict:
    return {"Idempotency-Key": f"k-{uuid.uuid4().hex}"}


async def dataset(db, *, kinds=("silver",), splits=("train", "val"), lock=True) -> uuid.UUID:
    ds, dv = uuid.uuid4(), uuid.uuid4()
    await db.execute(text("insert into ai_datasets (id,name,task,kind) values (:i,:n,'speaking_rubric_scoring','synthetic_silver')"), {"i": ds, "n": f"c-{ds.hex}"})
    await db.execute(text("insert into ai_dataset_versions (id,dataset_id,version_no,status) values (:i,:d,1,'draft')"), {"i": dv, "d": ds})
    n = 0
    plan = [(sp, k) for sp in splits for k in kinds if k != "gold"] + ([("test", "gold")] if "gold" in kinds else [])   # the DB allows gold labels only in the test split
    for sp, k in plan:
        n += 1
        await db.execute(text("insert into ai_dataset_items (version_id,source_group,topic,transcript,label,label_kind,label_source,synthetic,split,item_sha256) "
                              "values (:v,:g,'t','hello there','{}'::jsonb,:k,'synthetic-test',true,:s,:h)"), {"v": dv, "g": f"g{n}", "k": k, "s": sp, "h": uuid.uuid4().hex + uuid.uuid4().hex})
    if lock:
        await db.execute(text("update ai_dataset_versions set status='locked', seed=1, item_count=:n, content_sha256=:h, locked_at=now() where id=:i"), {"i": dv, "n": n, "h": uuid.uuid4().hex + uuid.uuid4().hex})
    await db.commit()
    return dv


async def clear_active_jobs(db):
    """The scratch DB is shared between tests: finish any queued job the way the API would (graceful cancel of a queued row), never by deleting."""
    await db.execute(text("update ai_training_jobs set status='cancelled', cancel_requested=true, finished_at=now() where status='queued'"))
    await db.commit()


async def baseline_and_candidate(db, admin):
    tag = get_settings().ollama_chat_model
    base = (await db.execute(text("select id from ai_model_versions where is_baseline limit 1"))).scalar()
    if base is None:
        digest = "9" * 64
        await db.execute(text("insert into ai_bootstrap_authorizations (model_key, artifact_ref, artifact_digest, approval_reference, operator_note) values (:k,:r,:d,'CR-M3-TEST','synthetic')"),
                         {"k": reg.slugify(tag), "r": tag, "d": digest})
        await db.commit()
        base = (await reg.bootstrap_baseline(db, actor=admin, installed_digest=digest)).id
    key = f"cand-{uuid.uuid4().hex[:8]}"
    cand = await reg.register_version(db, actor=admin, model_key=key, display_name=key, model_type=AiModelType.BASE, version_label="v1", origin=AiModelOrigin.EXTERNAL_PULL,
                                      artifact_ref=key, tasks=[AiTask.SPEAKING_SUBMISSION_EVAL], artifact_digest="sha256:" + uuid.uuid4().hex)
    return base, cand


@pytest.mark.asyncio
async def test_only_an_admin_reaches_any_route(db, make_user):
    for role in (UserRole.STUDENT, UserRole.TEACHER):
        user = await make_user(role)
        async with client(user) as c:
            for method, url, body in [("GET", "/dashboard", None), ("GET", "/datasets", None), ("GET", "/training/jobs", None), ("GET", "/evaluations", None), ("GET", "/models", None),
                                      ("GET", "/serving", None), ("GET", "/audit", None),
                                      ("POST", "/training/jobs", {"dataset_version_id": str(uuid.uuid4()), "reason": "not allowed"}),
                                      ("POST", f"/training/jobs/{uuid.uuid4()}/cancel", {"reason": "not allowed"}),
                                      ("POST", f"/models/{uuid.uuid4()}/approve", {"expected_fingerprint": "a" * 64, "evaluation_run_id": str(uuid.uuid4()), "reason": "not allowed"})]:
                r = await c.request(method, C + url, json=body, headers=idem())
                assert r.status_code == 403, (role, url, r.status_code)


@pytest.mark.asyncio
async def test_no_route_can_delete_activate_or_change_serving(db, make_user):
    routes = {(m, r.path) for r in admin_ai_center.router.routes for m in r.methods}
    assert not any(m in ("DELETE", "PUT", "PATCH") for m, _ in routes)
    assert not any("activate" in p or "serving" in p and m != "GET" for m, p in routes)


@pytest.mark.asyncio
async def test_dataset_eligibility_excludes_gold_unlocked_and_split_less_versions(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    ok, gold, draft, no_val = await dataset(db), await dataset(db, kinds=("silver", "gold")), await dataset(db, lock=False), await dataset(db, splits=("train",))
    async with client(admin) as c:
        e = (await c.get(f"{C}/datasets/versions/{ok}")).json()
        assert e["eligible_for_training"] is True and e["statistics"]["by_split"] == {"train": 1, "val": 1} and "text" not in json.dumps(e)
        assert "non_silver_labels_present" in " ".join((await c.get(f"{C}/datasets/versions/{gold}")).json()["training_ineligible_reasons"])
        assert "version_not_locked" in (await c.get(f"{C}/datasets/versions/{draft}")).json()["training_ineligible_reasons"]
        assert "train_and_val_splits_required" in (await c.get(f"{C}/datasets/versions/{no_val}")).json()["training_ineligible_reasons"]
        assert (await c.get(f"{C}/datasets/versions/{uuid.uuid4()}")).status_code == 404
        assert any(d["versions"] for d in (await c.get(f"{C}/datasets")).json())


@pytest.mark.asyncio
async def test_job_creation_is_validated_idempotent_audited_and_single_active(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    await clear_active_jobs(db)
    ok, gold = await dataset(db), await dataset(db, kinds=("silver", "gold"))
    async with client(admin) as c:
        body = {"dataset_version_id": str(ok), "config": CFG, "reason": "Master 3 test run"}
        assert (await c.post(f"{C}/training/jobs", json=body)).status_code == 422                                        # Idempotency-Key is mandatory
        bad = await c.post(f"{C}/training/jobs", json={**body, "config": {"micro_batch_size": 4}}, headers=idem())
        assert bad.status_code == 422 and bad.json()["detail"]["code"] == "config_invalid"
        unk = await c.post(f"{C}/training/jobs", json={**body, "config": {"evil": 1}}, headers=idem())
        assert unk.status_code == 422 and "unknown_key:evil" in json.dumps(unk.json())
        g = await c.post(f"{C}/training/jobs", json={**body, "dataset_version_id": str(gold)}, headers=idem())
        assert g.status_code == 409 and g.json()["detail"]["code"] == "dataset_not_eligible"
        h = idem()
        first = await c.post(f"{C}/training/jobs", json=body, headers=h)
        assert first.status_code == 201, first.text
        job_id = first.json()["job_id"]
        replay = await c.post(f"{C}/training/jobs", json=body, headers=h)                       # the same key: same result, no second row
        assert replay.status_code == 201 and replay.json()["job_id"] == job_id and replay.json()["replayed"] is True
        assert (await db.execute(text("select count(*) from ai_training_jobs where requested_by = :u"), {"u": admin.id})).scalar() == 1
        busy = await c.post(f"{C}/training/jobs", json=body, headers=idem())
        assert busy.status_code == 409 and busy.json()["detail"]["code"] == "gpu_busy"
        detail = (await c.get(f"{C}/training/jobs/{job_id}")).json()
        assert detail["job"]["status"] == "queued" and detail["job"]["requested_by"] == str(admin.id) and detail["progress"]["total_steps_estimate"] is not None
        assert "artifact_dir" not in json.dumps(detail)
        # graceful cancel of a queued job: cancelled, never deleted; a second cancel is refused
        cancel = await c.post(f"{C}/training/jobs/{job_id}/cancel", json={"reason": "test cleanup"}, headers=idem())
        assert cancel.status_code == 200 and cancel.json()["result"] == "cancelled"
        again = await c.post(f"{C}/training/jobs/{job_id}/cancel", json={"reason": "test cleanup"}, headers=idem())
        assert again.status_code == 409 and again.json()["detail"]["code"] == "job_finished"
        assert (await db.execute(text("select status from ai_training_jobs where id = :j"), {"j": uuid.UUID(job_id)})).scalar() == "cancelled"
        audit = (await c.get(f"{C}/audit?entity_type=training_job")).json()["items"]
        actions = {(a["action"], a["outcome"]) for a in audit}
        assert ("training_job.create", "ok") in actions and ("training_job.cancel", "ok") in actions and ("training_job.create", "rejected") in actions
    for stmt in ("update ai_center_audit_events set outcome = 'ok'", "delete from ai_center_audit_events", "truncate ai_center_audit_events"):
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt))
        await db.rollback()


@pytest.mark.asyncio
async def test_running_job_cancel_only_requests_a_graceful_stop(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    await clear_active_jobs(db)
    dv = await dataset(db)
    async with client(admin) as c:
        job = (await c.post(f"{C}/training/jobs", json={"dataset_version_id": str(dv), "config": CFG, "reason": "running cancel test"}, headers=idem())).json()["job_id"]
        await db.execute(text("update ai_training_jobs set status='running', started_at=now() where id = :j"), {"j": uuid.UUID(job)})
        await db.commit()
        r = await c.post(f"{C}/training/jobs/{job}/cancel", json={"reason": "graceful please"}, headers=idem())
        assert r.json()["result"] == "cancel_requested"
        row = (await db.execute(text("select status, cancel_requested from ai_training_jobs where id = :j"), {"j": uuid.UUID(job)})).one()
        assert tuple(row) == ("running", True), "the trainer saves a checkpoint and stops; the API never marks a running job finished"
        await db.execute(text("update ai_training_jobs set status='cancelled', finished_at=now() where id = :j"), {"j": uuid.UUID(job)})
        await db.commit()


@pytest.mark.asyncio
async def test_resume_needs_a_failed_or_cancelled_parent_and_a_recorded_checkpoint(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    await clear_active_jobs(db)
    dv = await dataset(db)
    async with client(admin) as c:
        parent = (await c.post(f"{C}/training/jobs", json={"dataset_version_id": str(dv), "config": CFG, "reason": "resume parent"}, headers=idem())).json()["job_id"]
        pid = uuid.UUID(parent)
        assert (await c.post(f"{C}/training/jobs/{parent}/resume", json={"reason": "too early"}, headers=idem())).json()["detail"]["code"] == "parent_not_resumable"
        await db.execute(text("update ai_training_jobs set status='running', started_at=now() where id = :j"), {"j": pid})
        await db.execute(text("insert into ai_training_events (job_id, kind, step, message) values (:j,'log',7,'checkpoint saved')"), {"j": pid})
        await db.execute(text("update ai_training_jobs set status='failed', finished_at=now(), failure_reason='synthetic' where id = :j"), {"j": pid})
        await db.commit()
        det = (await c.get(f"{C}/training/jobs/{parent}")).json()
        assert det["checkpoints"] == [7]
        missing = await c.post(f"{C}/training/jobs/{parent}/resume", json={"step": 9, "reason": "unrecorded step"}, headers=idem())
        assert missing.status_code == 409 and missing.json()["detail"]["code"] == "no_recorded_checkpoint"
        h = idem()
        ok = await c.post(f"{C}/training/jobs/{parent}/resume", json={"reason": "resume from latest"}, headers=h)
        assert ok.status_code == 202, ok.text
        assert ok.json()["resume_from_step"] == 7 and ok.json()["state"] == "PENDING" and ok.json()["request_id"]
        assert (await c.post(f"{C}/training/jobs/{parent}/resume", json={"reason": "resume from latest"}, headers=h)).json()["replayed"] is True
        again = await c.post(f"{C}/training/jobs/{parent}/resume", json={"reason": "second request"}, headers=idem())
        assert again.status_code == 409 and again.json()["detail"]["code"] == "resume_already_requested"
        assert (await c.get(f"{C}/training/jobs/{parent}")).json()["resume_requests"][0]["state"] == "PENDING"
        # the API only queues: no child row exists yet (the runner creates it after verifying the checkpoint with the trainer's code)
        assert (await db.execute(text("select count(*) from ai_training_jobs where parent_job_id = :p"), {"p": pid})).scalar() == 1 - 1
        # the resume runner (lease-based, see test_runner_service_pg) claims, verifies and enqueues the child; here its DB-side calls with a synthetic child
        from app.services.ai import runner_service as rsv
        await db.execute(text("update ai_training_resume_requests set next_attempt_at = null where id = :r"), {"r": uuid.UUID(ok.json()["request_id"])})
        await db.commit()
        from conftest import only_these_queued_rows

        # test isolation: claim_next takes the oldest row of a GLOBAL queue; park (and afterwards restore) any queued rows that earlier runs left in a reused scratch database
        async with only_these_queued_rows(db, "ai_training_resume_requests", [ok.json()["request_id"]]), _STATE["factory"]() as srun:
            claimed = await rsv.claim_next(srun, "resume", "center-test-runner")
            assert claimed["id"] == ok.json()["request_id"]
            assert (await rsv.resume_precheck(srun, uuid.UUID(claimed["id"]), "center-test-runner"))["problems"] == []
        assert (await c.get(f"{C}/training/jobs/{parent}")).json()["resume_requests"][0]["state"] == "CLAIMED"
        h2 = "c" * 64
        child_uuid = (await db.execute(text("insert into ai_training_jobs (dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed, parent_job_id, resume_from_step, resume_checkpoint_sha256) "
                              "select dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed, id, 7, :h from ai_training_jobs where id = :p returning id"), {"p": pid, "h": h2})).scalar()
        await db.commit()
        async with _STATE["factory"]() as srun:
            await rsv.complete_resume(srun, uuid.UUID(claimed["id"]), "center-test-runner", child_job_id=child_uuid, checkpoint_sha256=h2)
        det2 = (await c.get(f"{C}/training/jobs/{parent}")).json()
        child_id = det2["resume_requests"][0]["fulfilled_by_job"]
        assert det2["resume_requests"][0]["state"] == "SUCCEEDED" and det2["resume_requests"][0]["checkpoint_sha256"] == h2 and det2["lineage"]["children"][0]["id"] == child_id
        child = (await c.get(f"{C}/training/jobs/{child_id}")).json()
        assert child["lineage"]["ancestors"][0]["id"] == parent and child["job"]["config_sha256"] == det["job"]["config_sha256"]
        await c.post(f"{C}/training/jobs/{child_id}/cancel", json={"reason": "test cleanup"}, headers=idem())
        ev = (await c.get(f"{C}/training/jobs/{parent}/events?kind=log")).json()
        assert ev["items"][0]["message"] == "checkpoint saved"
        assert (await c.get(f"{C}/training/jobs/{parent}/events?kind=evil")).status_code == 422


@pytest.mark.asyncio
async def test_evaluation_request_identity_idempotency_and_immutability(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    base, cand = await baseline_and_candidate(db, admin)
    dv = await dataset(db)
    body = {"candidate_version_id": str(cand.id), "baseline_version_id": str(base), "dataset_version_id": str(dv), "split": "val", "reason": "protocol test"}
    async with client(admin) as c:
        swapped = await c.post(f"{C}/evaluations/requests", json={**body, "candidate_version_id": str(base), "baseline_version_id": str(cand.id)}, headers=idem())
        assert swapped.status_code == 409 and swapped.json()["detail"]["code"] in ("baseline_required",)
        same = await c.post(f"{C}/evaluations/requests", json={**body, "baseline_version_id": str(cand.id)}, headers=idem())
        assert same.status_code in (409, 422)
        h = idem()
        ok = await c.post(f"{C}/evaluations/requests", json=body, headers=h)
        assert ok.status_code == 201, ok.text
        rid = ok.json()["request_id"]
        assert (await c.post(f"{C}/evaluations/requests", json=body, headers=h)).json()["replayed"] is True
        live = await c.post(f"{C}/evaluations/requests", json=body, headers=idem())
        assert live.status_code == 409 and live.json()["detail"]["code"] == "evaluation_already_live"
        nodata = await c.post(f"{C}/evaluations/requests", json={**body, "dataset_version_id": str(uuid.uuid4())}, headers=idem())
        assert nodata.status_code in (404, 409)
        cancel = await c.post(f"{C}/evaluations/requests/{rid}/cancel", json={"reason": "test cleanup"}, headers=idem())
        assert cancel.json()["result"] == "cancelled"
        with pytest.raises(DBAPIError):          # a finished request is immutable
            await db.execute(text("update ai_evaluation_requests set failure_reason = 'x' where id = :r"), {"r": uuid.UUID(rid)})
        await db.rollback()
        await db.refresh(admin)
        listing = (await c.get(f"{C}/evaluations")).json()
        assert any(r["id"] == rid and r["status"] == "cancelled" for r in listing["requests"])


@pytest.mark.asyncio
async def test_approval_is_bound_to_the_exact_identity_and_needs_real_evidence(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    _, cand = await baseline_and_candidate(db, admin)
    async with client(admin) as c:
        pkg = (await c.get(f"{C}/models/{cand.id}/approval-package")).json()
        assert pkg["approvable"] is False and pkg["version"]["lifecycle_label"] == "REGISTERED"
        assert {x["id"]: x["ok"] for x in pkg["checks"]}["evaluation_completed"] is False
        wrong = await c.post(f"{C}/models/{cand.id}/approve", json={"expected_fingerprint": "f" * 64, "evaluation_run_id": str(uuid.uuid4()), "reason": "wrong artifact"}, headers=idem())
        assert wrong.status_code == 409 and wrong.json()["detail"]["code"] == "identity_mismatch"
        norun = await c.post(f"{C}/models/{cand.id}/approve", json={"expected_fingerprint": cand.fingerprint, "evaluation_run_id": str(uuid.uuid4()), "reason": "no evidence"}, headers=idem())
        assert norun.status_code == 409 and norun.json()["detail"]["code"] == "evaluation_not_for_this_version"
        rej = await c.post(f"{C}/models/{cand.id}/reject", json={"expected_fingerprint": cand.fingerprint, "reason": "synthetic rejection"}, headers=idem())
        assert rej.status_code == 200 and rej.json()["status"] == "rejected"
        models = (await c.get(f"{C}/models")).json()
        labels = {v["id"]: v["lifecycle_label"] for m in models for v in m["versions"]}
        assert labels[str(cand.id)] == "EVALUATION_FAILED" and any(label.startswith("ACTIVE_BASELINE") for label in labels.values())


@pytest.mark.asyncio
async def test_dashboard_and_serving_report_real_state_only(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    await baseline_and_candidate(db, admin)
    async with client(admin) as c:
        d = (await c.get(f"{C}/dashboard")).json()
        assert d["active_baseline"]["lifecycle_label"].startswith("ACTIVE_BASELINE (not evaluation-passed)") and d["registry"]["versions"] >= 2
        assert d["gpu"] is None or d["gpu"]["source"].startswith("last training event")
        s = (await c.get(f"{C}/serving")).json()
        assert s["fallback_default"].startswith("none") and s["controls"].startswith("read-only") and s["registered_baseline"] is not None
        assert all(t["fallback_policy"] == "none" for t in s["tasks"])


@pytest.mark.asyncio
async def test_request_validation_rejects_unknown_fields_bad_keys_and_bad_ids(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    dv = await dataset(db)
    ok = {"dataset_version_id": str(dv), "config": CFG, "reason": "validation test"}
    async with client(admin) as c:
        assert (await c.post(f"{C}/training/jobs", json={**ok, "artifact_dir": "../../etc"}, headers=idem())).status_code == 422          # no path-like or unknown field is accepted
        assert (await c.post(f"{C}/training/jobs", json={**ok, "reason": "x"}, headers=idem())).status_code == 422                        # reason is mandatory
        assert (await c.post(f"{C}/training/jobs", json=ok, headers={"Idempotency-Key": "bad key with spaces"})).status_code == 422
        assert (await c.post(f"{C}/training/jobs", json={**ok, "dataset_version_id": "../../x"}, headers=idem())).status_code == 422
        assert (await c.get(f"{C}/training/jobs/not-a-uuid")).status_code == 422
        assert (await c.get(f"{C}/training/jobs/{uuid.uuid4()}")).status_code == 404 and (await c.get(f"{C}/evaluations/{uuid.uuid4()}")).status_code == 404
        assert (await c.get(f"{C}/models/{uuid.uuid4()}/approval-package")).status_code == 404
        assert (await c.get(f"{C}/training/jobs?status=evil")).status_code == 422
        r = await c.get(f"{C}/training/jobs")
        assert "env_snapshot" not in r.text and "artifact_dir" not in r.text and "hashed_password" not in r.text


@pytest.mark.asyncio
async def test_a_version_with_genuine_pass_evidence_is_approved_once_bound_to_its_identity_and_never_activated(db, make_user, monkeypatch):
    """Synthetic version only (the real candidate has no PASS and is not registered here). Evidence is a real completed PASS run bound to this fingerprint (conftest helper)."""
    from conftest import real_passed_run

    async def fake_digest(tag, **kw):
        return "sha256:fake"

    monkeypatch.setattr(reg, "fetch_ollama_digest", fake_digest)
    admin = await make_user(UserRole.ADMIN)
    key = f"appr-{uuid.uuid4().hex[:8]}"
    v = await reg.register_version(db, actor=admin, model_key=key, display_name=key, model_type=AiModelType.BASE, version_label="v1", origin=AiModelOrigin.EXTERNAL_PULL,
                                   artifact_ref=key, artifact_digest="sha256:fake", tasks=[AiTask.SPEAKING_SUBMISSION_EVAL])
    run = await real_passed_run(db, v.id)
    for to in (AiModelStatus.EVALUATING, AiModelStatus.EVALUATION_PASSED):
        await reg.transition_version(db, version_id=v.id, to_status=to, actor=None, evaluation_run_id=run, run_verdict_pass=True, run_reviewer_confirmed=True)
    async with client(admin) as c:
        pkg = (await c.get(f"{C}/models/{v.id}/approval-package")).json()
        ok = {x["id"]: x["ok"] for x in pkg["checks"]}
        assert pkg["approvable"] is True and pkg["version"]["lifecycle_label"] == "EVALUATION_PASSED"
        body = {"expected_fingerprint": v.fingerprint, "expected_artifact_digest": "sha256:fake", "evaluation_run_id": str(run), "reason": "approve the synthetic version"}
        other = await c.post(f"{C}/models/{v.id}/approve", json={**body, "expected_fingerprint": "e" * 64}, headers=idem())
        assert other.status_code == 409 and other.json()["detail"]["code"] == "identity_mismatch"       # an approval can never be applied to a different identity
        h = idem()
        r = await c.post(f"{C}/models/{v.id}/approve", json=body, headers=h)
        assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["activation"] == "not performed", r.text
        assert (await c.post(f"{C}/models/{v.id}/approve", json=body, headers=h)).json()["replayed"] is True       # a repeat has no second side effect
        status = (await db.execute(text("select status, approved_by from ai_model_versions where id = :v"), {"v": v.id})).one()
        assert status[0] == "approved" and status[1] == admin.id
        events = (await db.execute(text("select count(*) from ai_model_status_events where version_id = :v and to_status = 'approved'"), {"v": v.id})).scalar()
        assert events == 1
        labels = {x["id"]: x["lifecycle_label"] for m in (await c.get(f"{C}/models")).json() for x in m["versions"]}
        assert labels[str(v.id)] == "APPROVED" and "ACTIVE" != labels[str(v.id)]
        audit = (await c.get(f"{C}/audit?entity_type=model_version")).json()["items"]
        assert any(a["action"] == "model.approve" and a["outcome"] == "ok" and a["entity_id"] == str(v.id) for a in audit)


@pytest.mark.asyncio
async def test_model_lineage_traces_version_to_training_job_and_dataset_and_flags_inconsistency(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    dsv = await dataset(db)
    sha = uuid.uuid4().hex + uuid.uuid4().hex
    dsha = (await db.execute(text("select content_sha256 from ai_dataset_versions where id = :d"), {"d": dsv})).scalar()
    job = (await db.execute(text("insert into ai_training_jobs (dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed, requested_by) "
                                 "values (:d, :s, 'Qwen/Qwen3-1.7B', '70d244cc86ccca08cf5af4e1e306ecf908b1ad5e', '{}'::jsonb, :c, 42, :u) returning id"), {"d": dsv, "s": dsha, "c": "e" * 64, "u": admin.id})).scalar()
    await db.execute(text("update ai_training_jobs set status='running', started_at=now(), artifact_sha256=:a, artifact_dir='/runs/x/artifact' where id=:j"), {"a": sha, "j": job})
    await db.execute(text("update ai_training_jobs set status='completed', finished_at=now() where id=:j"), {"j": job})
    await db.commit()
    base = f"lb-{uuid.uuid4().hex[:6]}"
    await reg.register_version(db, actor=admin, model_key=base, display_name="b", model_type=AiModelType.BASE, version_label="v1", origin=AiModelOrigin.EXTERNAL_PULL, artifact_ref=base, tasks=[AiTask.SPEAKING_SUBMISSION_EVAL])
    good = await reg.register_version(db, actor=admin, model_key=f"lg-{uuid.uuid4().hex[:6]}", display_name="g", model_type=AiModelType.FINE_TUNED, version_label="v1", origin=AiModelOrigin.TRAINING_OUTPUT,
                                      artifact_ref=ART_REF.format(uuid.uuid4()), artifact_sha256=sha, tasks=[AiTask.SPEAKING_SUBMISSION_EVAL], base_model_key=base, dataset_version_ref=dsv, training_run_ref=job)
    bad = await reg.register_version(db, actor=admin, model_key=f"lb2-{uuid.uuid4().hex[:6]}", display_name="x", model_type=AiModelType.FINE_TUNED, version_label="v1", origin=AiModelOrigin.TRAINING_OUTPUT,
                                     artifact_ref=ART_REF.format(uuid.uuid4()), artifact_sha256="1" * 64, tasks=[AiTask.SPEAKING_SUBMISSION_EVAL], base_model_key=base, dataset_version_ref=dsv, training_run_ref=job)
    orphan = await reg.register_version(db, actor=admin, model_key=f"lo-{uuid.uuid4().hex[:6]}", display_name="o", model_type=AiModelType.FINE_TUNED, version_label="v1", origin=AiModelOrigin.TRAINING_OUTPUT,
                                        artifact_ref=ART_REF.format(uuid.uuid4()), artifact_sha256="2" * 64, tasks=[AiTask.SPEAKING_SUBMISSION_EVAL], base_model_key=base)
    async with client(admin) as c:
        g = (await c.get(f"{C}/models/{good.id}/lineage")).json()
        assert g["consistent"] is True and g["training_job"]["id"] == str(job) and g["dataset"]["id"] == str(dsv) and g["version"]["fingerprint"] == good.fingerprint
        b = (await c.get(f"{C}/models/{bad.id}/lineage")).json()
        assert b["consistent"] is False and {x["id"]: x["ok"] for x in b["consistency"]}["job_artifact_matches_version"] is False
        o = (await c.get(f"{C}/models/{orphan.id}/lineage")).json()
        assert {x["id"]: x["ok"] for x in o["consistency"]}["origin_known"] is False
        ext = (await c.get(f"{C}/models/{(await baseline_and_candidate(db, admin))[0]}/lineage")).json()
        assert ext["version"]["is_baseline"] is True and {x["id"]: x["ok"] for x in ext["consistency"]}["origin_known"] is True
        assert (await c.get(f"{C}/models/{uuid.uuid4()}/lineage")).status_code == 404
