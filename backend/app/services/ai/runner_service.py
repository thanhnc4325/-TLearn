"""Lease-based request runners (Master 4): the database side of the evaluation request runner and the resume request runner.

Both queues (ai_evaluation_requests, ai_training_resume_requests) share ONE state machine, enforced by DB triggers (migration o6k1g3i5d7f9) and driven only through the functions here:
    queued --claim--> running --finish--> completed | failed | cancelled        running --retry--> queued (retry wait: next_attempt_at, attempt kept)
A claim is a single atomic UPDATE ... FOR UPDATE SKIP LOCKED, so two runners can never own the same request; every claim increments `attempt` and sets a lease that the owner must renew
(heartbeat). A lease that expires is recovered by anybody: back to the queue while attempts remain, otherwise failed with reason `timed_out`. Nothing here executes a model, touches a GPU,
registers, approves or activates anything: the runners only execute the request and record results.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

QUEUES = {"evaluation": "ai_evaluation_requests", "resume": "ai_training_resume_requests"}
DEFAULT_LEASE_SECONDS = 120
MAX_BACKOFF_SECONDS = 900
ARTIFACT_REF = re.compile(r"^training/runs/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/artifact\Z")
OWNER = re.compile(r"^[A-Za-z0-9._:-]{3,80}$")


class RunnerError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _table(kind: str) -> str:
    try:
        return QUEUES[kind]          # only the two whitelisted table names are ever interpolated into SQL
    except KeyError as exc:
        raise RunnerError("unknown_queue", f"unknown queue {kind!r}") from exc


def _owner(owner: str) -> str:
    if not OWNER.match(owner or ""):
        raise RunnerError("bad_owner", "owner must be 3-80 chars of letters, digits . _ : -")
    return owner


def backoff_seconds(attempt: int) -> int:
    """Retry wait after the n-th failed attempt: 60 s, 120 s, 240 s ... capped."""
    return min(60 * 2 ** max(attempt - 1, 0), MAX_BACKOFF_SECONDS)


def _j(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _j(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_j(x) for x in v]
    if isinstance(v, (uuid.UUID, datetime)):
        return v.isoformat() if isinstance(v, datetime) else str(v)
    return v


async def _row(db: AsyncSession, sql: str, **p: Any) -> dict | None:
    r = (await db.execute(text(sql), p)).mappings().first()
    return dict(r) if r else None


async def _rows(db: AsyncSession, sql: str, **p: Any) -> list[dict]:
    return [dict(r) for r in (await db.execute(text(sql), p)).mappings().all()]


# ------------------------------------------------------------------------------------------------------------------------------ queue mechanics
ACTORS = {"evaluation": "system:evaluation-runner", "resume": "system:resume-runner"}


async def _as_actor(db: AsyncSession, kind: str, instance: str) -> None:
    """Declares WHO changes the request rows in this transaction (transaction-local settings read by the audit trigger of migration p7l2h4j6e8g0). Without it the database refuses the
    transition: a runner cannot act anonymously, and it can only claim to be one of the two system identities (the audit table's CHECK refuses anything else)."""
    await db.execute(text("select set_config('app.runner_actor', :a, true), set_config('app.runner_instance', :i, true)"), {"a": ACTORS[kind], "i": instance})


async def claim_next(db: AsyncSession, kind: str, owner: str, *, lease_seconds: int = DEFAULT_LEASE_SECONDS, phase: str = "claimed") -> dict | None:
    """Atomically claims the oldest eligible request (queued, not cancel-requested, retry wait elapsed). Returns the row or None."""
    t, owner = _table(kind), _owner(owner)
    await _as_actor(db, kind, owner)
    row = await _row(db, f"""
        update {t} set status = 'running', phase = :ph, lease_owner = :o, lease_expires_at = now() + make_interval(secs => :ls), heartbeat_at = now(),
                       started_at = coalesce(started_at, now()), attempt = attempt + 1, next_attempt_at = null, last_error = null
         where id = (select id from {t} where status = 'queued' and not cancel_requested and (next_attempt_at is null or next_attempt_at <= now())
                      order by created_at for update skip locked limit 1)
        returning *""", ph=phase, o=owner, ls=lease_seconds)
    await db.commit()
    return _j(row) if row else None


async def heartbeat(db: AsyncSession, kind: str, request_id: uuid.UUID, owner: str, *, lease_seconds: int = DEFAULT_LEASE_SECONDS, phase: str | None = None) -> dict:
    """Renews the lease. ok=false means the request is no longer ours (recovered, finished, cancelled by the DB): the runner must stop at once. cancel_requested tells it to stop gracefully."""
    t, owner = _table(kind), _owner(owner)
    await _as_actor(db, kind, owner)
    row = await _row(db, f"update {t} set heartbeat_at = now(), lease_expires_at = now() + make_interval(secs => :ls), phase = coalesce(cast(:ph as varchar), phase) "
                         f"where id = cast(:i as uuid) and status = 'running' and lease_owner = :o returning cancel_requested, attempt", ls=lease_seconds, ph=phase, i=str(request_id), o=owner)
    await db.commit()
    return {"ok": row is not None, "cancel_requested": bool(row and row["cancel_requested"]), "attempt": row["attempt"] if row else None}


async def recover_stale(db: AsyncSession, kind: str, *, limit: int = 50) -> dict:
    """Any runner (or an operator) may run this. A running request whose lease has expired is requeued with a backoff while attempts remain (RETRY_WAIT), otherwise failed as timed_out."""
    t = _table(kind)
    await _as_actor(db, kind, "stale-lease-recovery")
    stale = await _rows(db, f"select id, attempt, max_attempts from {t} where status = 'running' and lease_expires_at < now() order by lease_expires_at for update skip locked limit :l", l=limit)
    requeued = failed = 0
    for r in stale:
        if r["attempt"] < r["max_attempts"]:
            await db.execute(text(f"update {t} set status = 'queued', phase = 'pending', lease_owner = null, lease_expires_at = null, next_attempt_at = now() + make_interval(secs => :b), last_error = 'lease_expired' where id = :i"),
                             {"b": backoff_seconds(r["attempt"]), "i": r["id"]})
            requeued += 1
        else:
            await db.execute(text(f"update {t} set status = 'failed', phase = 'failed', finished_at = now(), failure_reason = 'timed_out', last_error = 'lease_expired_no_attempts_left' where id = :i"), {"i": r["id"]})
            failed += 1
    await db.commit()
    return {"examined": len(stale), "requeued": requeued, "failed_timed_out": failed}


async def retry_or_fail(db: AsyncSession, kind: str, request_id: uuid.UUID, owner: str, *, reason: str, retryable: bool) -> dict:
    """The owner reports a failed attempt. Retryable infrastructure failures (arm crash, guard abort, deadline) wait and retry while attempts remain; permanent ones (verification, invalid input) fail at once."""
    t, owner = _table(kind), _owner(owner)
    reason = (reason or "unknown")[:200]
    await _as_actor(db, kind, owner)
    r = await _row(db, f"select attempt, max_attempts, status, lease_owner, cancel_requested from {t} where id = cast(:i as uuid) for update", i=str(request_id))
    if r is None or r["status"] != "running" or r["lease_owner"] != owner:
        await db.rollback()
        return {"outcome": "not_owner"}
    if r["cancel_requested"]:
        await db.execute(text(f"update {t} set status = 'cancelled', phase = 'failed', finished_at = now(), failure_reason = 'cancelled by admin while running', last_error = :e where id = cast(:i as uuid)"), {"e": reason, "i": str(request_id)})
        outcome = "cancelled"
    elif retryable and r["attempt"] < r["max_attempts"]:
        await db.execute(text(f"update {t} set status = 'queued', phase = 'pending', lease_owner = null, lease_expires_at = null, next_attempt_at = now() + make_interval(secs => :b), last_error = :e where id = cast(:i as uuid)"),
                         {"b": backoff_seconds(r["attempt"]), "e": reason, "i": str(request_id)})
        outcome = "retry_wait"
    else:
        await db.execute(text(f"update {t} set status = 'failed', phase = 'failed', finished_at = now(), failure_reason = cast(:e as text), last_error = cast(:e as varchar) where id = cast(:i as uuid)"), {"e": reason, "i": str(request_id)})
        outcome = "failed"
    await db.commit()
    return {"outcome": outcome, "attempt": r["attempt"], "max_attempts": r["max_attempts"]}


async def acknowledge_cancel(db: AsyncSession, kind: str, request_id: uuid.UUID, owner: str) -> dict:
    t, owner = _table(kind), _owner(owner)
    await _as_actor(db, kind, owner)
    row = await _row(db, f"update {t} set status = 'cancelled', phase = 'failed', finished_at = now(), failure_reason = 'cancelled by admin while running' where id = cast(:i as uuid) and status = 'running' and lease_owner = :o and cancel_requested returning id", i=str(request_id), o=owner)
    await db.commit()
    return {"cancelled": row is not None}


# ------------------------------------------------------------------------------------------------------------------------------ evaluation inputs
async def eval_inputs(db: AsyncSession, request_id: uuid.UUID, owner: str) -> dict:
    """Everything the host runner needs, after the database-side verification. `problems` are PERMANENT (the request cannot succeed): wrong dataset hash, unlocked dataset, empty split,
    a candidate that is not a training artifact path, a baseline that is not the registered baseline... Artifact bytes and the installed Ollama digest are verified by the host runner."""
    owner = _owner(owner)
    req = await _row(db, "select * from ai_evaluation_requests where id = cast(:i as uuid)", i=str(request_id))
    if req is None or req["status"] != "running" or req["lease_owner"] != owner:
        raise RunnerError("not_owner", "the request is not running under this owner")
    problems: list[str] = []
    cand = await _row(db, "select v.id, v.status, v.origin::text as origin, v.artifact_ref, v.artifact_digest, v.artifact_sha256, v.fingerprint, v.is_baseline, v.training_run_ref, m.key from ai_model_versions v join ai_models m on m.id = v.model_id where v.id = :v", v=req["candidate_version_id"])
    base = await _row(db, "select v.id, v.status, v.origin::text as origin, v.artifact_ref, v.artifact_digest, v.fingerprint, v.is_baseline, m.key from ai_model_versions v join ai_models m on m.id = v.model_id where v.id = :v", v=req["baseline_version_id"])
    if cand is None or base is None:
        raise RunnerError("model_missing", "candidate or baseline version no longer exists")
    if cand["is_baseline"] or cand["status"] in ("archived", "rejected"):
        problems.append("candidate_not_eligible")
    if cand["origin"] != "training_output" or not ARTIFACT_REF.match(cand["artifact_ref"] or ""):
        problems.append("candidate_not_a_training_artifact_path")
    if not cand["artifact_sha256"]:
        problems.append("candidate_artifact_sha256_not_registered")
    if not base["is_baseline"] or base["status"] != "active" or not base["artifact_digest"]:
        problems.append("baseline_not_the_registered_active_baseline")
    ds = await _row(db, "select id, status, content_sha256 from ai_dataset_versions where id = :d", d=req["dataset_version_id"])
    items: list[dict] = []
    verified = False
    if ds is None or ds["status"] != "locked" or not ds["content_sha256"]:
        problems.append("dataset_version_not_locked")
    else:
        from app.services.ai.training import dataset_service as dsvc
        verified = await dsvc.verify_version(db, version_id=req["dataset_version_id"])
        if not verified:
            problems.append("dataset_content_hash_mismatch")
        rows = await _rows(db, "select item_sha256, topic, transcript, level_hint, label, label_kind from ai_dataset_items where version_id = :v and split = :s order by item_sha256", v=req["dataset_version_id"], s=req["split"])
        for r in rows:
            sc = dsvc.scores_of(r["label"])
            items.append({"item_id": r["item_sha256"], "topic": r["topic"], "transcript": r["transcript"], "level": r["level_hint"] or "", "label_kind": r["label_kind"],
                          "reference": {k: float(sc[k]) for k in ("content", "grammar", "vocabulary", "fluency")}})
        if not items:
            problems.append("evaluation_split_empty")
        if any(i["label_kind"] != "silver" for i in items):
            problems.append("non_silver_labels_are_not_evaluated_by_this_runner")
    return _j({"request": {k: req[k] for k in ("id", "split", "eval_config", "eval_config_sha256", "attempt", "max_attempts", "dataset_version_id")}, "candidate": cand, "baseline": base,
               "dataset": {"id": req["dataset_version_id"], "content_sha256": ds and ds["content_sha256"], "hash_verified": verified, "items": len(items)}, "items": items, "problems": problems})


EVAL_CFG_NOTE = "Master 4 evaluation request runner: silver labels only, same contract for both arms, no automatic verdict beyond the pre-registered gates."


async def complete_evaluation(db: AsyncSession, request_id: uuid.UUID, owner: str, *, analysis: dict, candidate_digest: str, baseline_digest: str, duration_seconds: float | None) -> dict:
    """Records the two immutable evaluation runs and completes the request in ONE transaction. Idempotent: a second call for a completed request returns the stored result.
    The candidate run's verdict is computed by the pre-registered protocol (never 'pass' on silver labels); the baseline run carries none. Nothing is registered, approved or activated."""
    owner = _owner(owner)
    await _as_actor(db, "evaluation", owner)
    req = await _row(db, "select * from ai_evaluation_requests where id = cast(:i as uuid) for update", i=str(request_id))
    if req is None:
        raise RunnerError("not_found", "request not found")
    if req["status"] == "completed":
        await db.rollback()
        return {"already_completed": True, "candidate_run_id": str(req["candidate_run_id"]), "baseline_run_id": str(req["baseline_run_id"])}
    if req["status"] != "running" or req["lease_owner"] != owner:
        await db.rollback()
        raise RunnerError("not_owner", "the request is not running under this owner")
    out = {}
    for role, vid, dig, is_base in (("candidate", req["candidate_version_id"], candidate_digest, False), ("baseline", req["baseline_version_id"], baseline_digest, True)):
        v = await _row(db, "select fingerprint, artifact_ref from ai_model_versions where id = :v", v=vid)
        rid = uuid.uuid4()
        await db.execute(text("insert into ai_evaluation_runs (id, model_version_id, subject_ref, subject_digest, is_baseline, dataset_version_id, split, eval_config, eval_config_sha256, temperature, seed, label_kind, model_fingerprint, artifact_digest_verified) "
                              "values (cast(:i as uuid), :v, :r, :d, :b, :ds, :s, cast(:c as jsonb), :sha, 0, :seed, 'silver', :f, true)"),
                         {"i": str(rid), "v": vid, "r": v["artifact_ref"], "d": dig, "b": is_base, "ds": req["dataset_version_id"], "s": req["split"], "c": json.dumps(req["eval_config"]), "sha": req["eval_config_sha256"],
                          "seed": (req["eval_config"] or {}).get("seed"), "f": v["fingerprint"]})
        m = {k: x for k, x in analysis[role].items() if k != "rows"}
        if not is_base:
            m.update({"verdict_reason": analysis["verdict_reason"], "gates": analysis["gates"]})
        await db.execute(text("update ai_evaluation_runs set status = 'completed', verdict = :vd, metrics = cast(:m as jsonb), item_count = :n, finished_at = now(), duration_seconds = :t, notes = :no where id = cast(:i as uuid)"),
                         {"vd": None if is_base else str(analysis["verdict"]).lower(), "m": json.dumps(m), "n": analysis[role]["n_items"], "t": duration_seconds, "no": EVAL_CFG_NOTE, "i": str(rid)})
        out[role] = rid
    summary = {"verdict": analysis["verdict"], "verdict_reason": analysis["verdict_reason"], "gates": analysis["gates"],
               "candidate": {k: analysis["candidate"][k] for k in ("structural_valid", "plausible_of_structural", "total_mae_vs_silver")},
               "baseline": {k: analysis["baseline"][k] for k in ("structural_valid", "plausible_of_structural", "total_mae_vs_silver")}}
    await db.execute(text("update ai_evaluation_requests set status = 'completed', phase = 'done', finished_at = now(), candidate_run_id = :c, baseline_run_id = :b, actual_candidate_digest = :cd, actual_baseline_digest = :bd, "
                          "result_summary = cast(:s as jsonb) where id = cast(:i as uuid)"),
                     {"c": out["candidate"], "b": out["baseline"], "cd": candidate_digest, "bd": baseline_digest, "s": json.dumps(summary), "i": str(request_id)})
    await db.commit()
    return {"candidate_run_id": str(out["candidate"]), "baseline_run_id": str(out["baseline"]), "verdict": analysis["verdict"]}


# ------------------------------------------------------------------------------------------------------------------------------ resume requests
async def resume_precheck(db: AsyncSession, request_id: uuid.UUID, owner: str) -> dict:
    """Database-side validation of a claimed resume request. Permanent problems: parent not failed/cancelled, step not recorded by the trainer, a live or finished child already exists."""
    owner = _owner(owner)
    req = await _row(db, "select * from ai_training_resume_requests where id = cast(:i as uuid)", i=str(request_id))
    if req is None or req["status"] != "running" or req["lease_owner"] != owner:
        raise RunnerError("not_owner", "the request is not running under this owner")
    problems: list[str] = []
    parent = await _row(db, "select id, status, dataset_version_id from ai_training_jobs where id = :p", p=req["parent_job_id"])
    if parent is None or parent["status"] not in ("failed", "cancelled"):
        problems.append("parent_not_failed_or_cancelled")
    rec = await _rows(db, "select distinct step from ai_training_events where job_id = :j and kind = 'log' and step is not null and (message = 'checkpoint saved' or message like 'thermal chunk stop%' or message like 'cancel requested%' or message like 'eval-aware thermal stop%')", j=req["parent_job_id"])
    if req["resume_from_step"] not in {int(r["step"]) for r in rec}:
        problems.append("step_not_recorded_by_the_trainer")
    adoptable = await _row(db, "select j.id, j.resume_checkpoint_sha256 from ai_training_jobs j where j.parent_job_id = :p and j.status = 'queued' and j.resume_from_step = :s and j.resume_checkpoint_sha256 is not null "
                               "and not exists (select 1 from ai_training_resume_requests r where r.child_job_id = j.id) order by j.created_at limit 1", p=req["parent_job_id"], s=req["resume_from_step"])
    others = await _rows(db, "select id from ai_training_jobs where parent_job_id = :p and status in ('queued','running','completed') and id <> coalesce(cast(:a as uuid), '00000000-0000-0000-0000-000000000000')", p=req["parent_job_id"], a=adoptable["id"] if adoptable else None)
    if others:
        problems.append("parent_already_has_a_live_or_completed_child")
    # crash safety: a previous attempt may have created the child (queued, same step, digest recorded) and died before completing the request -> the next attempt adopts it
    return _j({"request": {k: req[k] for k in ("id", "parent_job_id", "resume_from_step", "attempt", "max_attempts")}, "problems": problems, "existing_child": adoptable})


async def complete_resume(db: AsyncSession, request_id: uuid.UUID, owner: str, *, child_job_id: uuid.UUID, checkpoint_sha256: str) -> dict:
    owner = _owner(owner)
    await _as_actor(db, "resume", owner)
    req = await _row(db, "select status, lease_owner, parent_job_id, resume_from_step, child_job_id from ai_training_resume_requests where id = cast(:i as uuid) for update", i=str(request_id))
    if req is None:
        raise RunnerError("not_found", "request not found")
    if req["status"] == "completed":
        await db.rollback()
        return {"already_completed": True, "child_job_id": str(req["child_job_id"])}
    if req["status"] != "running" or req["lease_owner"] != owner:
        await db.rollback()
        raise RunnerError("not_owner", "the request is not running under this owner")
    child = await _row(db, "select id, status, parent_job_id, resume_from_step, resume_checkpoint_sha256 from ai_training_jobs where id = :c", c=child_job_id)
    if child is None or child["parent_job_id"] != req["parent_job_id"] or child["resume_from_step"] != req["resume_from_step"] or child["resume_checkpoint_sha256"] != checkpoint_sha256:
        await db.rollback()
        raise RunnerError("child_mismatch", "the child job does not carry the requested parent, step and verified checkpoint digest")
    await db.execute(text("update ai_training_resume_requests set status = 'completed', phase = 'done', finished_at = now(), child_job_id = :c, checkpoint_sha256 = :s where id = cast(:i as uuid)"),
                     {"c": child_job_id, "s": checkpoint_sha256, "i": str(request_id)})
    await db.commit()
    return {"child_job_id": str(child_job_id), "child_status": child["status"]}
