"""Admin AI Center service (Master 3). Admin-only reads of the AI lifecycle (datasets, training jobs, evaluations, model registry, serving) and a SMALL set of audited writes.

Architecture facts the API must not hide:
  * The API container has no GPU and no access to checkpoints or artifacts. It QUEUES work (training job row, evaluation request row) and records Admin decisions; the
    GPU runner on the operator host (trainer image / evaluation runner) executes them with its own thermal and VRAM guards, which the API cannot bypass or relax.
  * Nothing here deletes, edits identity columns, activates a model or changes what serves a request. Finished rows are immutable (database triggers).
  * Every write is Admin-only, validated, audited in ai_center_audit_events (append-only) and idempotent per (admin, action, Idempotency-Key).
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.ai_registry import AiModelTaskConfig, AiModelVersion
from app.models.enums import AiModelStatus
from app.models.user import User
from app.services.ai.model_registry import admin_service as registry_admin
from app.services.ai.model_registry import service as registry
from app.services.ai.model_registry.lifecycle import TransitionError
from app.services.ai.training import train_config as tc

ACTIVE_JOB = ("queued", "running")
TRAINABLE_LABEL_KINDS = {"silver"}          # Gold lifecycle is PENDING: gold/teacher labels can never enter a training job from here


class CenterError(Exception):
    def __init__(self, code: str, message: str, status: int = 409, detail: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.detail = code, message, status, detail


def _admin(actor: User) -> None:
    if actor.role.value != "admin" or not actor.is_active:
        raise CenterError("admin_required", "Chỉ Admin được thực hiện thao tác này.", 403)


def _j(v: Any) -> Any:
    """JSON-safe copy (UUID/datetime -> str)."""
    if isinstance(v, dict):
        return {k: _j(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_j(x) for x in v]
    if isinstance(v, (uuid.UUID, datetime)):
        return v.isoformat() if isinstance(v, datetime) else str(v)
    return v


async def _rows(db: AsyncSession, sql: str, **params: Any) -> list[dict]:
    return [dict(r) for r in (await db.execute(text(sql), params)).mappings().all()]


async def _row(db: AsyncSession, sql: str, **params: Any) -> dict | None:
    r = (await db.execute(text(sql), params)).mappings().first()
    return dict(r) if r else None


# ---------------------------------------------------------------- audit / idempotency
async def _replay(db: AsyncSession, actor: User, action: str, key: str | None) -> dict | None:
    if not key:
        return None
    r = await _row(db, "select detail from ai_center_audit_events where actor_user_id = cast(:a as uuid) and action = :act and idempotency_key = :k",
                   a=str(actor.id), act=action, k=key)
    return None if r is None else {**(r["detail"].get("result") or {}), "replayed": True}


async def _audit(db: AsyncSession, actor: User | str, action: str, entity_type: str, entity_id: str | None, detail: dict, *, outcome: str = "ok", key: str | None = None) -> None:
    await db.execute(text("insert into ai_center_audit_events (actor_user_id, action, entity_type, entity_id, outcome, idempotency_key, detail) "
                          "values (cast(:a as uuid), :act, :et, :eid, :o, :k, cast(:d as jsonb))"),
                     {"a": actor if isinstance(actor, str) else str(actor.id), "act": action, "et": entity_type, "eid": entity_id, "o": outcome, "k": key, "d": json.dumps(_j(detail))})


async def record_rejection(db: AsyncSession, actor: User, action: str, entity_type: str, entity_id: str | None, code: str, detail: dict | None = None) -> None:
    """A refused Admin attempt is evidence too (own transaction; never raises)."""
    actor_id = str(actor.id)   # read before the rollback expires the instance
    try:
        await db.rollback()
        await _audit(db, actor_id, action, entity_type, entity_id, {"code": code, **(detail or {})}, outcome="rejected")
        await db.commit()
    except Exception:  # noqa: BLE001
        await db.rollback()


# ---------------------------------------------------------------- datasets
async def dataset_eligibility(db: AsyncSession, version_id: uuid.UUID, *, for_split: str | None = None) -> dict:
    v = await _row(db, "select v.id, v.dataset_id, v.version_no, v.status, v.seed, v.split_ratios, v.item_count, v.content_sha256, v.manifest, v.validation, v.created_at, "
                       "v.validated_at, v.locked_at, d.name, d.task, d.kind from ai_dataset_versions v join ai_datasets d on d.id = v.dataset_id where v.id = cast(:v as uuid)", v=str(version_id))
    if v is None:
        raise CenterError("not_found", "Không tìm thấy dataset version.", 404)
    counts = await _rows(db, "select coalesce(split,'unassigned') as split, label_kind, count(*) as n from ai_dataset_items where version_id = cast(:v as uuid) group by 1,2 order by 1,2", v=str(version_id))
    groups = await _row(db, "select count(distinct source_group) as groups, count(*) filter (where synthetic) as synthetic, count(distinct label_source) as label_sources from ai_dataset_items where version_id = cast(:v as uuid)", v=str(version_id))
    sources = [r["label_source"] for r in await _rows(db, "select distinct label_source from ai_dataset_items where version_id = cast(:v as uuid) order by 1 limit 20", v=str(version_id))]
    kinds = sorted({c["label_kind"] for c in counts})
    by_split: dict[str, int] = {}
    for c in counts:
        by_split[c["split"]] = by_split.get(c["split"], 0) + int(c["n"])
    reasons: list[str] = []
    if v["status"] != "locked":
        reasons.append("version_not_locked")
    if not v["content_sha256"]:
        reasons.append("content_sha256_missing")
    if not v["item_count"]:
        reasons.append("empty_version")
    if not set(kinds) <= TRAINABLE_LABEL_KINDS:
        reasons.append("non_silver_labels_present (Gold lifecycle is pending: not usable for training)")
    if by_split.get("train", 0) == 0 or by_split.get("val", 0) == 0:
        reasons.append("train_and_val_splits_required")
    eval_reasons = [] if v["status"] == "locked" and by_split.get(for_split or "val", 0) > 0 and v["content_sha256"] else ["split_empty_or_version_not_locked"]
    return {"version": _j({k: v[k] for k in ("id", "dataset_id", "version_no", "status", "seed", "split_ratios", "item_count", "content_sha256", "created_at", "validated_at", "locked_at")}),
            "dataset": {"name": v["name"], "task": v["task"], "kind": v["kind"]}, "manifest": v["manifest"], "validation": v["validation"],
            "statistics": {"by_split_and_label_kind": [{"split": c["split"], "label_kind": c["label_kind"], "items": int(c["n"])} for c in counts], "by_split": by_split,
                           "source_groups": int(groups["groups"]), "synthetic_items": int(groups["synthetic"])},
            "provenance": {"label_kinds": kinds, "label_sources": sources},
            "declaration": (v["manifest"] or {}).get("declaration"), "record_count": sum(by_split.values()), "history": await dataset_history(db, version_id),
            "eligible_for_training": not reasons, "training_ineligible_reasons": reasons, "eligible_for_evaluation": not eval_reasons, "evaluation_ineligible_reasons": eval_reasons}


async def list_datasets(db: AsyncSession) -> list[dict]:
    rows = await _rows(db, "select d.id, d.name, d.task, d.kind, d.created_at, "
                           "(select json_agg(json_build_object('id', v.id, 'version_no', v.version_no, 'status', v.status, 'item_count', v.item_count, 'content_sha256', v.content_sha256, 'locked_at', v.locked_at) order by v.version_no) "
                           " from ai_dataset_versions v where v.dataset_id = d.id) as versions from ai_datasets d order by d.created_at")
    return _j(rows)


async def dataset_history(db: AsyncSession, version_id: uuid.UUID) -> list[dict]:
    rows = await _rows(db, "select a.id, a.ts, a.action, a.outcome, a.detail, u.email as actor from ai_center_audit_events a join users u on u.id = a.actor_user_id "
                           "where a.entity_type = 'dataset_version' and a.entity_id = :e order by a.id", e=str(version_id))
    for r in rows:
        r["detail"] = {k: v for k, v in (r["detail"] or {}).items() if k != "result"}
    return _j(rows)


def _declaration(source: Any, data_schema: Any, actor: User, previous: dict | None) -> dict:
    """Validated declaration stored in the DRAFT version's manifest. Personal data is never accepted (no real audio/transcripts enter the system through this workflow)."""
    if source.contains_personal_data:
        raise CenterError("personal_data_not_permitted", "Dataset khai báo có dữ liệu cá nhân: không được phép (không nhận audio/transcript thật qua quy trình này).", 409)
    return {"source": source.model_dump(), "schema": data_schema.model_dump(), "declared_by": str(actor.id), "declared_at": datetime.now().astimezone().isoformat(),
            "revision": int((previous or {}).get("revision", 0)) + 1}


async def create_dataset(db: AsyncSession, actor: User, req: Any, key: str) -> dict:
    """Creates dataset metadata + a DRAFT version 1 with its declaration. No record is imported; Gold/teacher data cannot be declared; the dataset name is unique."""
    _admin(actor)
    if (r := await _replay(db, actor, "dataset.create", key)) is not None:
        return r
    decl = _declaration(req.source, req.data_schema, actor, None)
    if await _row(db, "select 1 as x from ai_datasets where name = :n", n=req.name):
        raise CenterError("dataset_name_taken", "Tên dataset đã tồn tại (tên là duy nhất; dataset mới cần tên hoặc version mới).", 409)
    try:
        ds = await _row(db, "insert into ai_datasets (name, task, kind, description, created_by) values (:n, :t, :k, :d, cast(:u as uuid)) returning id",
                        n=req.name, t=req.task, k=req.kind, d=req.description or None, u=str(actor.id))
        ver = await _row(db, "insert into ai_dataset_versions (dataset_id, version_no, status, created_by, manifest) values (:d, 1, 'draft', cast(:u as uuid), cast(:m as jsonb)) returning id",
                         d=ds["id"], u=str(actor.id), m=json.dumps({"declaration": decl}))
        result = {"dataset_id": str(ds["id"]), "version_id": str(ver["id"]), "version_no": 1, "status": "draft", "records": 0,
                  "note": "Metadata only. Records are loaded by the controlled ingest pipeline; a version is validated and locked there, never from the UI."}
        await _audit(db, actor, "dataset.create", "dataset_version", result["version_id"], {"reason": req.reason, "name": req.name, "origin": decl["source"]["origin"], "result": result}, key=key)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if (r := await _replay(db, actor, "dataset.create", key)) is not None:
            return r
        raise CenterError("dataset_name_taken", "Tên dataset đã tồn tại.", 409) from exc
    return result


async def create_dataset_version(db: AsyncSession, actor: User, dataset_id: uuid.UUID, req: Any, key: str) -> dict:
    _admin(actor)
    if (r := await _replay(db, actor, "dataset.version", key)) is not None:
        return r
    ds = await _row(db, "select id, name from ai_datasets where id = cast(:d as uuid) for update", d=str(dataset_id))
    if ds is None:
        raise CenterError("not_found", "Không tìm thấy dataset.", 404)
    if await _row(db, "select 1 as x from ai_dataset_versions where dataset_id = cast(:d as uuid) and status in ('draft','validated')", d=str(dataset_id)):
        raise CenterError("open_version_exists", "Dataset đang có version chưa khóa; hoàn tất hoặc giữ nguyên version đó trước khi tạo version mới.", 409)
    prev = await _row(db, "select manifest, version_no from ai_dataset_versions where dataset_id = cast(:d as uuid) order by version_no desc limit 1", d=str(dataset_id))
    prev_decl = ((prev or {}).get("manifest") or {}).get("declaration")
    schema = req.data_schema
    if schema is None:
        from app.schemas.ai_center import SchemaDeclaration
        schema = SchemaDeclaration(**(prev_decl or {}).get("schema", {})) if prev_decl else SchemaDeclaration()
    decl = _declaration(req.source, schema, actor, None)
    try:
        n = int((prev or {}).get("version_no", 0)) + 1
        ver = await _row(db, "insert into ai_dataset_versions (dataset_id, version_no, status, created_by, manifest) values (cast(:d as uuid), :n, 'draft', cast(:u as uuid), cast(:m as jsonb)) returning id",
                         d=str(dataset_id), n=n, u=str(actor.id), m=json.dumps({"declaration": decl}))
        result = {"dataset_id": str(dataset_id), "version_id": str(ver["id"]), "version_no": n, "status": "draft", "records": 0}
        await _audit(db, actor, "dataset.version", "dataset_version", result["version_id"], {"reason": req.reason, "name": ds["name"], "version_no": n, "result": result}, key=key)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if (r := await _replay(db, actor, "dataset.version", key)) is not None:
            return r
        raise CenterError("conflict", "Thao tác bị từ chối bởi ràng buộc dữ liệu.", 409) from exc
    return result


async def update_declaration(db: AsyncSession, actor: User, version_id: uuid.UUID, req: Any, key: str) -> dict:
    """Replaces the declaration of a DRAFT version (new revision, history kept in the audit log). A validated/locked version is immutable: never edited, never overwritten."""
    _admin(actor)
    if (r := await _replay(db, actor, "dataset.declaration", key)) is not None:
        return r
    v = await _row(db, "select id, status, manifest from ai_dataset_versions where id = cast(:v as uuid) for update", v=str(version_id))
    if v is None:
        raise CenterError("not_found", "Không tìm thấy dataset version.", 404)
    if v["status"] != "draft":
        raise CenterError("version_locked", "Chỉ version nháp mới sửa được khai báo; version đã validated/locked là bất biến.", 409, {"status": v["status"]})
    decl = _declaration(req.source, req.data_schema, actor, (v["manifest"] or {}).get("declaration"))
    await db.execute(text("update ai_dataset_versions set manifest = coalesce(manifest, '{}'::jsonb) || jsonb_build_object('declaration', cast(:d as jsonb)) where id = cast(:v as uuid) and status = 'draft'"),
                     {"d": json.dumps(decl), "v": str(version_id)})
    result = {"version_id": str(version_id), "revision": decl["revision"], "status": "draft"}
    await _audit(db, actor, "dataset.declaration", "dataset_version", str(version_id), {"reason": req.reason, "origin": decl["source"]["origin"], "result": result}, key=key)
    await db.commit()
    return result


# ---------------------------------------------------------------- training jobs
_JOB_COLS = ("id, dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, method, config_sha256, seed, status, cancel_requested, requested_by, created_at, started_at, "
             "finished_at, heartbeat_at, failure_reason, artifact_sha256, parent_job_id, resume_from_step")


async def list_jobs(db: AsyncSession, *, status: str | None, limit: int, offset: int) -> dict:
    where, p = ("where status = :s", {"s": status}) if status else ("", {})
    rows = await _rows(db, f"select {_JOB_COLS} from ai_training_jobs {where} order by created_at desc limit :l offset :o", l=limit, o=offset, **p)
    total = (await _row(db, f"select count(*) as n from ai_training_jobs {where}", **p))["n"]
    return {"total": int(total), "items": _j(rows)}


async def checkpoint_steps(db: AsyncSession, job_id: uuid.UUID) -> list[int]:
    rows = await _rows(db, "select distinct step from ai_training_events where job_id = cast(:j as uuid) and kind = 'log' and step is not null and "
                           "(message = 'checkpoint saved' or message like 'thermal chunk stop%' or message like 'cancel requested%' or message like 'eval-aware thermal stop%') order by step", j=str(job_id))
    return [int(r["step"]) for r in rows]


async def job_detail(db: AsyncSession, job_id: uuid.UUID) -> dict:
    j = await _row(db, f"select {_JOB_COLS}, config, metrics, artifact_dir, env_snapshot, resume_checkpoint_sha256 from ai_training_jobs where id = cast(:j as uuid)", j=str(job_id))
    if j is None:
        raise CenterError("not_found", "Không tìm thấy training job.", 404)
    last = await _row(db, "select step, loss, ts from ai_training_events where job_id = cast(:j as uuid) and kind = 'metric' and message = 'train' order by id desc limit 1", j=str(job_id))
    val = await _row(db, "select step, loss, ts from ai_training_events where job_id = cast(:j as uuid) and kind = 'metric' and message = 'val' order by id desc limit 1", j=str(job_id))
    gpu = await _row(db, "select ts, gpu_temp_c, gpu_mem_mb, gpu_util_pct from ai_training_events where job_id = cast(:j as uuid) and kind = 'gpu' order by id desc limit 1", j=str(job_id))
    ds = await _row(db, "select count(*) as n from ai_dataset_items where version_id = cast(:v as uuid) and split = 'train'", v=str(j["dataset_version_id"]))
    total = None
    try:
        cfg = tc.validate_config(j["config"])
        total = tc.steps_plan(int(ds["n"]), cfg)["total_steps"]
    except Exception:  # noqa: BLE001 -- display only
        pass
    chain, cur, seen = [], j.get("parent_job_id"), set()
    while cur and cur not in seen and len(chain) < 50:
        seen.add(cur)
        p = await _row(db, "select id, status, parent_job_id, resume_from_step, failure_reason from ai_training_jobs where id = cast(:j as uuid)", j=str(cur))
        if p is None:
            break
        chain.append(p)
        cur = p["parent_job_id"]
    children = await _rows(db, "select id, status, resume_from_step, created_at from ai_training_jobs where parent_job_id = cast(:j as uuid) order by created_at", j=str(job_id))
    art = None
    if j["artifact_sha256"]:
        art = {"sha256": j["artifact_sha256"], "location": (j["artifact_dir"] or "").replace("\\", "/").rstrip("/").split("/")[-2:], "note": "path shown as its last two segments only"}
    return _j({"job": {k: v for k, v in j.items() if k not in ("artifact_dir", "env_snapshot")}, "progress": {"last_train_step": last and last["step"], "last_train_loss": last and last["loss"],
               "last_val_step": val and val["step"], "last_val_loss": val and val["loss"], "total_steps_estimate": total, "last_event_at": last and last["ts"]},
               "checkpoints": await checkpoint_steps(db, job_id), "resume_requests": await resume_requests(db, job_id), "gpu": gpu, "lineage": {"ancestors": chain, "children": children}, "artifact": art,
               "runner_note": "Jobs are executed by the GPU runner on the operator host; thermal (78/83 C) and VRAM guards live there and cannot be changed from the API."})


async def job_events(db: AsyncSession, job_id: uuid.UUID, *, after: int, limit: int, kinds: list[str] | None) -> dict:
    if await _row(db, "select 1 as x from ai_training_jobs where id = cast(:j as uuid)", j=str(job_id)) is None:
        raise CenterError("not_found", "Không tìm thấy training job.", 404)
    k = "and kind = any(:k)" if kinds else ""
    rows = await _rows(db, f"select id, ts, kind, step, epoch, loss, lr, grad_norm, gpu_mem_mb, gpu_util_pct, gpu_temp_c, left(coalesce(message,''), 400) as message from ai_training_events "
                           f"where job_id = cast(:j as uuid) and id > :a {k} order by id limit :l", j=str(job_id), a=after, l=limit, **({"k": kinds} if kinds else {}))
    return {"items": _j(rows), "next_after": rows[-1]["id"] if rows else after}


async def _no_active_job(db: AsyncSession) -> None:
    busy = await _row(db, "select id, status from ai_training_jobs where status in ('queued','running') order by created_at limit 1")
    if busy:
        raise CenterError("gpu_busy", "Đang có training job queued/running. Chỉ một job được xếp hàng cho một GPU.", 409, {"job_id": str(busy["id"]), "status": busy["status"]})


async def create_job(db: AsyncSession, actor: User, req: Any, key: str) -> dict:
    _admin(actor)
    if (r := await _replay(db, actor, "training_job.create", key)) is not None:
        return r
    try:
        cfg = tc.validate_config(req.config)
    except tc.ConfigError as exc:
        raise CenterError("config_invalid", "Cấu hình training không hợp lệ.", 422, {"problems": list(exc.problems)}) from exc
    sha = tc.config_sha256(cfg)
    if req.expected_config_sha256 and req.expected_config_sha256 != sha:
        raise CenterError("config_sha_mismatch", "Cấu hình đã chuẩn hoá có sha khác với sha đã duyệt.", 409, {"computed": sha})
    el = await dataset_eligibility(db, req.dataset_version_id)
    if not el["eligible_for_training"]:
        raise CenterError("dataset_not_eligible", "Dataset version chưa đủ điều kiện training.", 409, {"reasons": el["training_ineligible_reasons"]})
    await _no_active_job(db)
    revision = tc.BASE_MODELS[cfg["base_model"]]["revision"]
    try:
        row = await _row(db, "insert into ai_training_jobs (dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, config, config_sha256, seed, requested_by) "
                             "values (cast(:v as uuid), :ds, :bm, :br, cast(:c as jsonb), :cs, :seed, cast(:u as uuid)) returning id, status, created_at",
                         v=str(req.dataset_version_id), ds=el["version"]["content_sha256"], bm=cfg["base_model"], br=revision, c=tc.canonical_json(cfg), cs=sha, seed=cfg["seed"], u=str(actor.id))
        result = {"job_id": str(row["id"]), "status": row["status"], "config_sha256": sha, "dataset_sha256": el["version"]["content_sha256"],
                  "plan": tc.steps_plan(int(el["statistics"]["by_split"].get("train", 0)), cfg)}
        await _audit(db, actor, "training_job.create", "training_job", result["job_id"], {"reason": req.reason, "dataset_version_id": str(req.dataset_version_id), "config_sha256": sha, "result": result}, key=key)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if (r := await _replay(db, actor, "training_job.create", key)) is not None:
            return r
        raise CenterError("conflict", "Thao tác bị từ chối bởi ràng buộc dữ liệu.", 409) from exc
    return result


def lifecycle_name(status: str, phase: str, attempt: int, next_attempt_at: Any, failure_reason: str | None) -> str:
    """Names of the brief's lifecycle mapped onto the ONE existing state machine (status + phase): PENDING, CLAIMED, VALIDATING_CHECKPOINT/RUNNING, QUEUED (child enqueued), SUCCEEDED,
    FAILED, RETRY_WAIT, CANCELLED, TIMED_OUT."""
    if status == "queued":
        return "RETRY_WAIT" if attempt > 0 and next_attempt_at else "PENDING"
    if status == "running":
        return {"claimed": "CLAIMED", "validating_checkpoint": "VALIDATING_CHECKPOINT", "child_enqueued": "QUEUED", "verifying": "VALIDATING_CHECKPOINT"}.get(phase, "RUNNING")
    if status == "completed":
        return "SUCCEEDED"
    if status == "cancelled":
        return "CANCELLED"
    return "TIMED_OUT" if failure_reason == "timed_out" else "FAILED"


_RESUME_COLS = ("id, parent_job_id, resume_from_step, status, phase, cancel_requested, created_at, started_at, heartbeat_at, finished_at, attempt, max_attempts, lease_owner, lease_expires_at, "
                "next_attempt_at, failure_reason, last_error, checkpoint_sha256, child_job_id, requested_by")


async def resume_requests(db: AsyncSession, parent_id: uuid.UUID) -> list[dict]:
    """Resume requests of this job (the runner turns each into a QUEUED child job after verifying the checkpoint with the trainer's own code)."""
    rows = await _rows(db, f"select {_RESUME_COLS} from ai_training_resume_requests where parent_job_id = cast(:j as uuid) order by created_at", j=str(parent_id))
    for r in rows:
        r["lifecycle"] = lifecycle_name(r["status"], r["phase"], r["attempt"], r["next_attempt_at"], r["failure_reason"])
        r["state"] = r["lifecycle"]
        r["fulfilled_by_job"] = r["child_job_id"] and str(r["child_job_id"])
    return _j(rows)


async def resume_job(db: AsyncSession, actor: User, parent_id: uuid.UUID, req: Any, key: str) -> dict:
    """Queues a RESUME REQUEST (idempotent, audited). The request row is consumed by the resume runner on the GPU host: it claims it with a lease, validates the checkpoint with the trainer's
    own code (integrity, digest, identity), creates the child job as QUEUED and records the digest. The runner never trains, registers, approves or activates anything."""
    _admin(actor)
    if (r := await _replay(db, actor, "training_job.resume", key)) is not None:
        return r
    p = await _row(db, "select id, status from ai_training_jobs where id = cast(:j as uuid)", j=str(parent_id))
    if p is None:
        raise CenterError("not_found", "Không tìm thấy training job.", 404)
    if p["status"] not in ("failed", "cancelled"):
        raise CenterError("parent_not_resumable", "Chỉ job failed/cancelled mới resume được (job completed/running/queued thì không).", 409, {"status": p["status"]})
    if await _row(db, "select 1 as x from ai_training_jobs where parent_job_id = cast(:j as uuid) and status in ('queued','running','completed')", j=str(parent_id)):
        raise CenterError("already_resumed", "Job này đã có job con đang chạy hoặc đã hoàn thành.", 409)
    if await _row(db, "select 1 as x from ai_training_resume_requests where parent_job_id = cast(:j as uuid) and status in ('queued','running')", j=str(parent_id)):
        raise CenterError("resume_already_requested", "Đã có yêu cầu resume đang chờ hoặc đang xử lý.", 409)
    steps = await checkpoint_steps(db, parent_id)
    step = req.step if req.step is not None else (steps[-1] if steps else None)
    if step is None or step not in steps:
        raise CenterError("no_recorded_checkpoint", "Không có checkpoint nào được ghi nhận trong events của job này.", 409, {"recorded_steps": steps})
    try:
        row = await _row(db, "insert into ai_training_resume_requests (requested_by, parent_job_id, resume_from_step) values (cast(:u as uuid), cast(:p as uuid), :s) returning id, status",
                         u=str(actor.id), p=str(parent_id), s=step)
        result = {"request_id": str(row["id"]), "parent_job_id": str(parent_id), "resume_from_step": step, "state": "PENDING",
                  "note": "The resume runner claims this request, re-verifies the checkpoint (integrity, digest, identity, dataset and config) and enqueues the child job; a damaged or incompatible checkpoint is refused, never repaired, and no other checkpoint is ever chosen. Thermal/VRAM guards of the trainer are unchanged."}
        await _audit(db, actor, "training_job.resume", "training_job", str(parent_id), {"reason": req.reason, "result": result}, key=key)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if (r := await _replay(db, actor, "training_job.resume", key)) is not None:
            return r
        raise CenterError("resume_already_requested", "Đã có yêu cầu resume đang chờ hoặc đang xử lý.", 409) from exc
    return result


async def cancel_resume_request(db: AsyncSession, actor: User, request_id: uuid.UUID, req: Any, key: str) -> dict:
    _admin(actor)
    if (r := await _replay(db, actor, "resume.cancel", key)) is not None:
        return r
    await db.execute(text("select set_config('app.actor_id', :a, true)"), {"a": str(actor.id)})   # attributes the transition in the runner audit log
    q = await _row(db, "select id, status from ai_training_resume_requests where id = cast(:r as uuid) for update", r=str(request_id))
    if q is None:
        raise CenterError("not_found", "Không tìm thấy yêu cầu resume.", 404)
    if q["status"] not in ("queued", "running"):
        raise CenterError("request_finished", "Yêu cầu đã kết thúc.", 409, {"status": q["status"]})
    if q["status"] == "queued":
        await db.execute(text("update ai_training_resume_requests set cancel_requested = true, status = 'cancelled', phase = 'failed', finished_at = now(), failure_reason = 'cancelled by admin before start' where id = cast(:r as uuid)"), {"r": str(request_id)})
        outcome = "cancelled"
    else:
        await db.execute(text("update ai_training_resume_requests set cancel_requested = true where id = cast(:r as uuid)"), {"r": str(request_id)})
        outcome = "cancel_requested"
    result = {"request_id": str(request_id), "result": outcome}
    await _audit(db, actor, "resume.cancel", "training_job", str(q["id"]), {"reason": req.reason, "result": result}, key=key)
    await db.commit()
    return result


async def cancel_job(db: AsyncSession, actor: User, job_id: uuid.UUID, req: Any, key: str) -> dict:
    """Graceful stop: a queued job becomes cancelled; a running job only gets cancel_requested (the trainer saves a checkpoint and stops). Never deletes anything."""
    _admin(actor)
    if (r := await _replay(db, actor, "training_job.cancel", key)) is not None:
        return r
    j = await _row(db, "select id, status, cancel_requested from ai_training_jobs where id = cast(:j as uuid) for update", j=str(job_id))
    if j is None:
        raise CenterError("not_found", "Không tìm thấy training job.", 404)
    if j["status"] not in ACTIVE_JOB:
        raise CenterError("job_finished", "Job đã kết thúc; không thể huỷ.", 409, {"status": j["status"]})
    if j["status"] == "queued":
        await db.execute(text("update ai_training_jobs set cancel_requested = true, status = 'cancelled', finished_at = now(), failure_reason = 'cancelled by admin before start' where id = cast(:j as uuid)"), {"j": str(job_id)})
        outcome = "cancelled"
    else:
        await db.execute(text("update ai_training_jobs set cancel_requested = true where id = cast(:j as uuid)"), {"j": str(job_id)})
        outcome = "cancel_requested"
    result = {"job_id": str(job_id), "result": outcome}
    await _audit(db, actor, "training_job.cancel", "training_job", str(job_id), {"reason": req.reason, "result": result}, key=key)
    await db.commit()
    return result


# ---------------------------------------------------------------- evaluations
_RUN_COLS = ("id, model_version_id, subject_ref, subject_digest, is_baseline, dataset_version_id, split, eval_config_sha256, temperature, seed, status, item_count, label_kind, "
             "artifact_digest_verified, model_fingerprint, verdict, evaluator_user_id, started_at, finished_at, duration_seconds, notes")


async def list_evaluations(db: AsyncSession, *, limit: int, offset: int) -> dict:
    runs = await _rows(db, f"select {_RUN_COLS} from ai_evaluation_runs order by started_at desc limit :l offset :o", l=limit, o=offset)
    reqs = await _rows(db, "select id, requested_by, candidate_version_id, baseline_version_id, dataset_version_id, split, eval_config_sha256, status, phase, attempt, max_attempts, next_attempt_at, lease_owner, lease_expires_at, "
                           "last_error, actual_candidate_digest, actual_baseline_digest, result_summary, cancel_requested, created_at, started_at, heartbeat_at, finished_at, failure_reason, candidate_run_id, baseline_run_id "
                           "from ai_evaluation_requests order by created_at desc limit 50")
    for r in reqs:
        r["lifecycle"] = lifecycle_name(r["status"], r["phase"], r["attempt"], r["next_attempt_at"], r["failure_reason"])
    total = (await _row(db, "select count(*) as n from ai_evaluation_runs"))["n"]
    return _j({"runs": runs, "total_runs": int(total), "requests": reqs})


async def evaluation_detail(db: AsyncSession, run_id: uuid.UUID) -> dict:
    r = await _row(db, f"select {_RUN_COLS}, eval_config, metrics from ai_evaluation_runs where id = cast(:r as uuid)", r=str(run_id))
    if r is None:
        raise CenterError("not_found", "Không tìm thấy evaluation run.", 404)
    return _j({"run": r, "immutable": r["status"] in ("completed", "failed"),
               "limits": "label_kind=%s: %s" % (r["label_kind"], "silver = pseudo-labels, results show self-consistency, not human accuracy" if r["label_kind"] == "silver" else "human-reviewed labels")})


def _pick(m: dict | None) -> dict:
    if not m:
        return {}
    o = (m.get("overall") or m)
    return {"n": o.get("n"), "scored": o.get("scored"), "malformed": o.get("malformed"), "missing_or_failed": o.get("missing_or_failed"),
            "latency_ms": o.get("latency_ms"), "validator_compliance": o.get("validator_compliance"), "agreement_with_pseudo_labels": o.get("agreement_with_pseudo_labels"),
            "agreement_with_human_gold": o.get("agreement_with_human_gold"), "per_category": o.get("per_category")}


async def compare_runs(db: AsyncSession, candidate_run: uuid.UUID, baseline_run: uuid.UUID) -> dict:
    a = await _row(db, f"select {_RUN_COLS}, metrics from ai_evaluation_runs where id = cast(:r as uuid)", r=str(candidate_run))
    b = await _row(db, f"select {_RUN_COLS}, metrics from ai_evaluation_runs where id = cast(:r as uuid)", r=str(baseline_run))
    if a is None or b is None:
        raise CenterError("not_found", "Không tìm thấy evaluation run.", 404)
    problems = [n for n, ok in (("dataset_version", a["dataset_version_id"] == b["dataset_version_id"]), ("split", a["split"] == b["split"]),
                                ("eval_config", a["eval_config_sha256"] == b["eval_config_sha256"]), ("label_kind", a["label_kind"] == b["label_kind"])) if not ok]
    if problems:
        raise CenterError("runs_not_comparable", "Hai run không cùng dataset/split/config/label nên không so sánh được.", 409, {"differences": problems})
    if a["is_baseline"] or not b["is_baseline"]:
        raise CenterError("roles_swapped", "Run đầu phải là candidate, run thứ hai phải là baseline.", 409)
    return _j({"candidate": {"run": {k: a[k] for k in a if k != "metrics"}, "metrics": _pick(a["metrics"])}, "baseline": {"run": {k: b[k] for k in b if k != "metrics"}, "metrics": _pick(b["metrics"])},
               "same": {"dataset_version_id": a["dataset_version_id"], "split": a["split"], "eval_config_sha256": a["eval_config_sha256"], "label_kind": a["label_kind"]}})


async def _version_facts(db: AsyncSession, version_id: uuid.UUID) -> AiModelVersion:
    v = await db.get(AiModelVersion, version_id)
    if v is None:
        raise CenterError("not_found", "Không tìm thấy phiên bản model.", 404)
    return v


async def create_evaluation_request(db: AsyncSession, actor: User, req: Any, key: str) -> dict:
    _admin(actor)
    if (r := await _replay(db, actor, "evaluation.request", key)) is not None:
        return r
    cand, base = await _version_facts(db, req.candidate_version_id), await _version_facts(db, req.baseline_version_id)
    if cand.id == base.id:
        raise CenterError("same_model", "Candidate và baseline phải khác nhau.", 422)
    if not base.is_baseline:
        raise CenterError("baseline_required", "Phiên bản baseline đã chọn không phải baseline đã đăng ký.", 409)
    if cand.is_baseline or cand.status in (AiModelStatus.ARCHIVED, AiModelStatus.REJECTED):
        raise CenterError("candidate_not_eligible", "Candidate phải là phiên bản chưa lưu trữ/bị loại và không phải baseline.", 409, {"status": cand.status.value})
    if not cand.artifact_digest and not cand.artifact_sha256:
        raise CenterError("digest_required", "Candidate chưa có digest/sha256 artifact để xác minh trước khi đánh giá.", 409)
    el = await dataset_eligibility(db, req.dataset_version_id, for_split=req.split)
    if not el["eligible_for_evaluation"]:
        raise CenterError("dataset_not_eligible", "Dataset/split chưa đủ điều kiện đánh giá.", 409, {"reasons": el["evaluation_ineligible_reasons"]})
    cfg = {"temperature": 0.0, "seed": req.seed, "think": False, "max_new_tokens": 1100, "protocol": "same prompt/schema/validator for both models (the runner selects the contract; production code never names a trainer prompt profile); baseline schema-constrained, candidate unconstrained greedy"}
    sha = tc.config_sha256(cfg)
    try:
        row = await _row(db, "insert into ai_evaluation_requests (requested_by, candidate_version_id, baseline_version_id, dataset_version_id, split, eval_config, eval_config_sha256) "
                             "values (cast(:u as uuid), cast(:c as uuid), cast(:b as uuid), cast(:d as uuid), :s, cast(:cfg as jsonb), :sha) returning id, status",
                         u=str(actor.id), c=str(cand.id), b=str(base.id), d=str(req.dataset_version_id), s=req.split, cfg=json.dumps(cfg, sort_keys=True), sha=sha)
        result = {"request_id": str(row["id"]), "status": row["status"], "eval_config_sha256": sha,
                  "note": "Queued for the evaluation runner on the GPU host (thermal/VRAM guards apply there). The result is recorded as immutable evaluation runs; it never marks PASS by itself."}
        await _audit(db, actor, "evaluation.request", "evaluation_request", result["request_id"], {"reason": req.reason, "candidate": str(cand.id), "baseline": str(base.id), "result": result}, key=key)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if (r := await _replay(db, actor, "evaluation.request", key)) is not None:
            return r
        raise CenterError("evaluation_already_live", "Candidate này đã có yêu cầu đánh giá đang chờ/đang chạy.", 409) from exc
    return result


async def cancel_evaluation_request(db: AsyncSession, actor: User, request_id: uuid.UUID, req: Any, key: str) -> dict:
    _admin(actor)
    if (r := await _replay(db, actor, "evaluation.cancel", key)) is not None:
        return r
    await db.execute(text("select set_config('app.actor_id', :a, true)"), {"a": str(actor.id)})   # attributes the transition in the runner audit log (audit trigger of migration p7l2h4j6e8g0)
    q = await _row(db, "select id, status from ai_evaluation_requests where id = cast(:r as uuid) for update", r=str(request_id))
    if q is None:
        raise CenterError("not_found", "Không tìm thấy yêu cầu đánh giá.", 404)
    if q["status"] not in ("queued", "running"):
        raise CenterError("request_finished", "Yêu cầu đã kết thúc.", 409, {"status": q["status"]})
    if q["status"] == "queued":
        await db.execute(text("update ai_evaluation_requests set cancel_requested = true, status = 'cancelled', finished_at = now(), failure_reason = 'cancelled by admin before start' where id = cast(:r as uuid)"), {"r": str(request_id)})
        outcome = "cancelled"
    else:
        await db.execute(text("update ai_evaluation_requests set cancel_requested = true where id = cast(:r as uuid)"), {"r": str(request_id)})
        outcome = "cancel_requested"
    result = {"request_id": str(request_id), "result": outcome}
    await _audit(db, actor, "evaluation.cancel", "evaluation_request", str(request_id), {"reason": req.reason, "result": result}, key=key)
    await db.commit()
    return result


# ---------------------------------------------------------------- models / approval / serving
async def list_models(db: AsyncSession) -> list[dict]:
    out = await registry_admin.list_models(db)
    for m in out:
        for v in m["versions"]:
            v["lifecycle_label"] = lifecycle_label(v["status"], v["evaluation_status"], v["origin"], v["is_baseline"], v["bootstrap"])
    return _j(out)


def lifecycle_label(status: str, evaluation_status: str, origin: str, is_baseline: bool, bootstrap: bool) -> str:
    """One unambiguous display state; training, evaluation, registration, approval and serving are never merged into one flag."""
    if is_baseline and status == "active":
        return "ACTIVE_BASELINE" + (" (not evaluation-passed)" if evaluation_status != "passed" else "")
    if status == "active":
        return "ACTIVE"
    if status == "approved":
        return "APPROVED"
    if status == "disabled":
        return "INACTIVE"
    if status == "rejected" or evaluation_status == "failed":
        return "EVALUATION_FAILED"
    if status == "evaluation_passed" or evaluation_status == "passed":
        return "EVALUATION_PASSED"
    if status == "evaluating" or evaluation_status == "in_progress":
        return "EVALUATION_PENDING"
    return "TRAINED_CANDIDATE" if origin == "training_output" else "REGISTERED"


async def approval_package(db: AsyncSession, version_id: uuid.UUID) -> dict:
    try:
        d = await registry_admin.version_detail(db, version_id)
    except TransitionError as exc:
        raise CenterError("not_found", exc.message, 404) from exc
    v = await _version_facts(db, version_id)
    runs = _j(await _rows(db, f"select {_RUN_COLS} from ai_evaluation_runs where model_version_id = cast(:v as uuid) order by started_at desc", v=str(version_id)))
    latest = next((r for r in runs if r["status"] == "completed"), None)
    checks = [
        {"id": "registered_with_digest", "ok": bool(v.artifact_digest or v.artifact_sha256), "detail": "artifact digest/sha256 recorded"},
        {"id": "training_lineage", "ok": v.origin.value != "training_output" or (v.training_run_ref is not None and v.dataset_version_ref is not None), "detail": "training job and dataset version linked"},
        {"id": "evaluation_completed", "ok": latest is not None, "detail": "a completed evaluation run exists for this exact version"},
        {"id": "evaluation_fingerprint_matches", "ok": bool(latest and latest["model_fingerprint"] == v.fingerprint), "detail": "the run evaluated this fingerprint"},
        {"id": "evaluation_verdict_pass", "ok": bool(latest and latest["verdict"] == "pass"), "detail": f"verdict={latest['verdict'] if latest else None}"},
        {"id": "digest_verified_at_evaluation", "ok": bool(latest and latest["artifact_digest_verified"]), "detail": "artifact digest verified before the evaluation"},
        {"id": "human_labels", "ok": bool(latest and latest["label_kind"] != "silver"), "advisory": True, "detail": "ADVISORY: a silver-only evaluation measures agreement with pseudo-labels, not accuracy (no human gold labels); the Admin decides with that knowledge"},
        {"id": "status_allows_approval", "ok": v.status == AiModelStatus.EVALUATION_PASSED, "detail": f"status={v.status.value}"},
    ]
    return _j({"version": {**d, "lifecycle_label": lifecycle_label(d["status"], d["evaluation_status"], d["origin"], d["is_baseline"], d["bootstrap"])}, "evaluation_runs": runs,
               "checks": checks, "approvable": all(c["ok"] for c in checks if not c.get("advisory")), "activation": "not offered: activation is a separate, separately approved decision"})


async def approve_model(db: AsyncSession, actor: User, version_id: uuid.UUID, req: Any, key: str) -> dict:
    _admin(actor)
    if (r := await _replay(db, actor, "model.approve", key)) is not None:
        return r
    v = await _version_facts(db, version_id)
    if v.fingerprint != req.expected_fingerprint or (req.expected_artifact_digest and req.expected_artifact_digest != (v.artifact_digest or v.artifact_sha256)):
        raise CenterError("identity_mismatch", "Approval gắn với một fingerprint/digest khác với phiên bản hiện tại; không áp dụng.", 409)
    run = await _row(db, "select id, model_version_id, model_fingerprint, status, verdict from ai_evaluation_runs where id = cast(:r as uuid)", r=str(req.evaluation_run_id))
    if run is None or run["model_version_id"] != v.id or run["model_fingerprint"] != v.fingerprint:
        raise CenterError("evaluation_not_for_this_version", "Evaluation run không thuộc đúng phiên bản/fingerprint này.", 409)
    try:
        await registry.transition_version(db, version_id=version_id, to_status=AiModelStatus.APPROVED, actor=actor, reason=req.reason, evaluation_run_id=req.evaluation_run_id,
                                          run_verdict_pass=run["verdict"] == "pass", run_reviewer_confirmed=True)
    except TransitionError as exc:
        raise CenterError(exc.code, exc.message, 409) from exc
    result = {"version_id": str(version_id), "status": "approved", "evaluation_run_id": str(req.evaluation_run_id), "fingerprint": v.fingerprint, "activation": "not performed"}
    await _audit(db, actor, "model.approve", "model_version", str(version_id), {"reason": req.reason, "result": result}, key=key)
    await db.commit()
    return result


async def reject_model(db: AsyncSession, actor: User, version_id: uuid.UUID, req: Any, key: str) -> dict:
    _admin(actor)
    if (r := await _replay(db, actor, "model.reject", key)) is not None:
        return r
    v = await _version_facts(db, version_id)
    if v.fingerprint != req.expected_fingerprint:
        raise CenterError("identity_mismatch", "Fingerprint không khớp phiên bản hiện tại.", 409)
    try:
        await registry.transition_version(db, version_id=version_id, to_status=AiModelStatus.REJECTED, actor=actor, reason=req.reason)
    except TransitionError as exc:
        raise CenterError(exc.code, exc.message, 409) from exc
    result = {"version_id": str(version_id), "status": "rejected"}
    await _audit(db, actor, "model.reject", "model_version", str(version_id), {"reason": req.reason, "result": result}, key=key)
    await db.commit()
    return result


async def model_lineage(db: AsyncSession, version_id: uuid.UUID) -> dict:
    """Traceability of ONE model version, both directions: serving binding -> version (fingerprint, digest) -> training job (config, dataset hash, artifact sha) -> dataset version (content hash),
    plus the evaluation runs bound to the exact fingerprint and the approval history. `consistency` lists the cross-checks (each true/false, never assumed)."""
    v = await _row(db, "select v.id, v.status::text as status, v.origin::text as origin, v.artifact_ref, v.artifact_digest, v.artifact_sha256, v.fingerprint, v.is_baseline, v.bootstrap, v.passed_run_id, v.training_run_ref, v.dataset_version_ref, "
                       "v.approved_by, v.approved_at, v.registered_at, m.key as model_key from ai_model_versions v join ai_models m on m.id = v.model_id where v.id = cast(:v as uuid)", v=str(version_id))
    if v is None:
        raise CenterError("not_found", "Không tìm thấy phiên bản model.", 404)
    job = await _row(db, "select id, status, config_sha256, dataset_version_id, dataset_sha256, base_model_ref, base_model_revision, artifact_sha256, parent_job_id, resume_from_step, finished_at from ai_training_jobs where id = :j", j=v["training_run_ref"]) if v["training_run_ref"] else None
    dsv_id = (job or {}).get("dataset_version_id") or v["dataset_version_ref"]
    dsv = await _row(db, "select v.id, v.version_no, v.status, v.content_sha256, d.name from ai_dataset_versions v join ai_datasets d on d.id = v.dataset_id where v.id = :d", d=dsv_id) if dsv_id else None
    runs = await _rows(db, "select id, status, verdict, label_kind, model_fingerprint, subject_digest, dataset_version_id, split, artifact_digest_verified, finished_at from ai_evaluation_runs where model_version_id = cast(:v as uuid) order by started_at", v=str(version_id))
    events = await _rows(db, "select from_status::text as from_status, to_status::text as to_status, reason, created_at, evaluation_run_id from ai_model_status_events where version_id = cast(:v as uuid) order by created_at", v=str(version_id))
    bindings = await _rows(db, "select b.id, b.task::text as task, b.active, b.public_option_id, b.selectable_by_students, b.selectable_by_teachers from ai_model_task_bindings b where b.version_id = cast(:v as uuid)", v=str(version_id))
    external = v["origin"] == "external_pull"
    checks = [
        {"id": "origin_known", "ok": external or job is not None, "detail": "training_output versions must link a training job" if not external else "external pull (no training run)"},
        {"id": "job_artifact_matches_version", "ok": external or bool(job and job["artifact_sha256"] and job["artifact_sha256"] == v["artifact_sha256"]), "detail": "the version's artifact sha256 equals the one the trainer recorded for the job"},
        {"id": "dataset_matches_job", "ok": external or bool(job and dsv and job["dataset_version_id"] == dsv["id"]), "detail": "the dataset version the job trained on is the one linked"},
        {"id": "dataset_hash_matches_job", "ok": external or bool(job and dsv and dsv["status"] == "locked" and dsv["content_sha256"] == job["dataset_sha256"]), "detail": "locked dataset content hash equals the hash the job verified at start"},
        {"id": "evaluations_bound_to_this_fingerprint", "ok": all(r["model_fingerprint"] == v["fingerprint"] for r in runs), "detail": f"{len(runs)} run(s)"},
        {"id": "approval_has_passing_evidence", "ok": v["status"] not in ("approved", "active") or v["bootstrap"] or v["passed_run_id"] is not None, "detail": "approved/active versions need a passed evaluation run (the bootstrap baseline is the documented exception)"},
        {"id": "only_approved_versions_are_served", "ok": all((not b["active"]) or v["status"] in ("approved", "active") for b in bindings), "detail": "an active binding exists only for approved/active versions"},
    ]
    return _j({"version": {k: v[k] for k in ("id", "model_key", "status", "origin", "artifact_ref", "artifact_digest", "artifact_sha256", "fingerprint", "is_baseline", "registered_at", "approved_at")},
               "training_job": job, "dataset": dsv, "evaluation_runs": runs, "status_history": events, "bindings": bindings, "serving": "active binding(s) listed above; this page never changes serving",
               "consistency": checks, "consistent": all(c["ok"] for c in checks)})


async def serving(db: AsyncSession) -> dict:
    s = get_settings()
    digest = await registry.fetch_ollama_digest(s.ollama_chat_model)
    base = await _row(db, "select v.id, v.version_label, v.status, v.artifact_ref, v.artifact_digest, v.fingerprint, v.activated_at from ai_model_versions v where v.is_baseline order by v.registered_at limit 1")
    cfgs = (await db.scalars(select(AiModelTaskConfig).order_by(AiModelTaskConfig.task))).all()
    cols = {r["column_name"] for r in await _rows(db, "select column_name from information_schema.columns where table_name = 'speaking_evaluation_runs'")}
    history, errors = None, None
    if "run_kind" in cols:
        history = _j(await _rows(db, "select status, run_kind, fallback_used, count(*) as n from speaking_evaluation_runs where created_at > now() - interval '7 days' group by 1,2,3 order by 1,2,3"))
        errors = _j(await _rows(db, "select left(error, 80) as error, count(*) as n from speaking_evaluation_runs where status = 'failed' and created_at > now() - interval '7 days' group by 1 order by 2 desc limit 10"))
    return _j({"provider": "ollama", "serving_model_setting": s.ollama_chat_model, "installed_digest": digest, "health": "reachable" if digest else "unreachable_or_model_missing",
               "registered_baseline": base, "baseline_digest_matches_installed": bool(base and digest and base["artifact_digest"] == digest),
               "tasks": [{"task": c.task.value, "resolution_mode": c.resolution_mode.value, "fallback_policy": c.fallback_policy.value} for c in cfgs],
               "fallback_default": "none (disabled)", "request_history_7d": history, "failure_reasons_7d": errors,
               "controls": "read-only: serving is never changed from the AI Center"})


async def audit_history(db: AsyncSession, *, limit: int, offset: int, entity_type: str | None) -> dict:
    w, p = ("where a.entity_type = :e", {"e": entity_type}) if entity_type else ("", {})
    rows = await _rows(db, f"select a.id, a.ts, a.action, a.entity_type, a.entity_id, a.outcome, a.detail, u.email as actor from ai_center_audit_events a join users u on u.id = a.actor_user_id {w} order by a.id desc limit :l offset :o", l=limit, o=offset, **p)
    for r in rows:
        r["detail"] = {k: v for k, v in (r["detail"] or {}).items() if k != "result"}
    return {"items": _j(rows)}


async def runner_audit(db: AsyncSession, *, queue: str | None, request_id: uuid.UUID | None, limit: int, offset: int) -> dict:
    """Append-only events of the evaluation / resume runners (written by the database trigger of migration p7l2h4j6e8g0): actor, instance, request, job, model identity, digest, attempt."""
    where, p = [], {}
    if queue:
        where.append("queue = :q")
        p["q"] = queue
    if request_id:
        where.append("request_id = cast(:r as uuid)")
        p["r"] = str(request_id)
    w = ("where " + " and ".join(where)) if where else ""
    rows = await _rows(db, "select id, ts, actor, instance, queue, request_id, event_type, from_status, to_status, phase, attempt, job_id, child_job_id, model_version_id, baseline_version_id, "
                           f"model_fingerprint, digest, digest_kind, payload from ai_runner_audit_events {w} order by id desc limit :l offset :o", l=limit, o=offset, **p)
    return {"items": _j(rows)}


async def dashboard(db: AsyncSession) -> dict:
    models = await list_models(db)
    versions = [v for m in models for v in m["versions"]]
    baseline = next((v for v in versions if v["is_baseline"]), None)
    candidates = [v for v in versions if v["origin"] == "training_output"]
    jobs = await _rows(db, f"select {_JOB_COLS} from ai_training_jobs order by created_at desc limit 5")
    by_status = {r["status"]: int(r["n"]) for r in await _rows(db, "select status, count(*) as n from ai_training_jobs group by 1")}
    evals = await _rows(db, f"select {_RUN_COLS} from ai_evaluation_runs order by started_at desc limit 5")
    reqs = {r["status"]: int(r["n"]) for r in await _rows(db, "select status, count(*) as n from ai_evaluation_requests group by 1")}
    datasets = int((await _row(db, "select count(*) as n from ai_dataset_versions"))["n"])
    gpu = await _row(db, "select e.ts, e.gpu_temp_c, e.gpu_mem_mb, e.gpu_util_pct, e.job_id from ai_training_events e where e.kind = 'gpu' order by e.id desc limit 1")
    failed = await _rows(db, "select id, failure_reason, finished_at from ai_training_jobs where status = 'failed' order by finished_at desc nulls last limit 5")
    pending = [v for v in versions if v["status"] == "evaluation_passed"]
    recent = (await audit_history(db, limit=8, offset=0, entity_type=None))["items"]
    return _j({"active_baseline": baseline, "candidates": candidates, "training": {"by_status": by_status, "recent": jobs}, "evaluation": {"requests_by_status": reqs, "recent_runs": evals},
               "registry": {"models": len(models), "versions": len(versions)}, "datasets": {"versions": datasets}, "pending_approvals": pending, "failed_jobs": failed,
               "gpu": gpu and {**gpu, "source": "last training event (not live NVML)"}, "recent_events": recent})
