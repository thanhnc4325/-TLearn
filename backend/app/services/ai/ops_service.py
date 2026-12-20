"""Admin AI Center OPERATIONS views (Round 10): speaking evaluation run history with the retry audit, system health, and the governance gate state.

READ-ONLY. Nothing here writes, activates, approves or changes a flag. No transcript, score, evaluation text, audio path, email or student id is returned: a run is
shown by a short opaque reference only, so an Admin can follow reliability without reading student data. Every figure is computed from stored rows; an empty table
returns zeros / null (never a placeholder number).
"""
from __future__ import annotations

import asyncio
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.services.ai.center_service import _j, _row, _rows

# ------------------------------------------------------------------ speaking evaluation runs + retry audit
RUN_STATUSES = ("in_progress", "completed", "failed")


def _wilson(k: int, n: int, z: float = 1.96) -> dict[str, float] | None:
    if n <= 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return {"low": round(max(0.0, (c - m) / d), 4), "high": round(min(1.0, (c + m) / d), 4)}


async def speaking_runs(db: AsyncSession, *, status: str | None, retried: bool | None, limit: int, offset: int) -> dict:
    where, p = [], {}
    if status:
        where.append("r.status = :st")
        p["st"] = status
    if retried is True:
        where.append("exists (select 1 from speaking_evaluation_attempts a where a.run_id = r.id and a.attempt_no = 2)")
    elif retried is False:
        where.append("not exists (select 1 from speaking_evaluation_attempts a where a.run_id = r.id and a.attempt_no = 2)")
    w = ("where " + " and ".join(where)) if where else ""
    total = int((await _row(db, f"select count(*) as n from speaking_evaluation_runs r {w}", **p))["n"])
    rows = await _rows(
        db,
        "select substr(r.id::text, 1, 8) as ref, r.id, r.run_kind, r.status, r.model_option_id, r.actual_model_ref, left(r.actual_model_digest, 12) as model_digest, r.fallback_used, "
        "r.quota_charged, r.quota_refunded, r.latency_ms, left(r.error, 120) as error, r.created_at, r.completed_at, "
        "coalesce((select jsonb_agg(jsonb_build_object('attempt_no', a.attempt_no, 'kind', a.kind, 'retry_reason', a.retry_reason, 'outcome', a.outcome, "
        "'failure_reason', a.failure_reason, 'problems', a.problems, 'started_at', a.started_at, 'completed_at', a.completed_at) order by a.attempt_no) "
        "from speaking_evaluation_attempts a where a.run_id = r.id), '[]'::jsonb) as attempts "
        f"from speaking_evaluation_runs r {w} order by r.created_at desc limit :l offset :o",
        l=limit, o=offset, **p,
    )
    for r in rows:
        r.pop("id", None)   # the opaque 8-character ref is enough; the full id is not needed to follow reliability
    return {"total": total, "items": _j(rows), "limit": limit, "offset": offset}


async def speaking_reliability(db: AsyncSession, *, days: int = 7) -> dict:
    """First-attempt malformed rate, retry recovery rate and final failure rate over the runs that HAVE attempt rows. Runs without rows predate the audit table
    and are counted separately (never assumed to be clean)."""
    r = await _row(
        db,
        "select count(*) as runs, "
        "count(*) filter (where a1.run_id is not null) as with_audit, "
        "count(*) filter (where a1.outcome = 'valid') as first_valid, "
        "count(*) filter (where a1.outcome = 'malformed') as first_malformed, "
        "count(*) filter (where a1.outcome in ('failed','interrupted')) as first_infra_failed, "
        "count(*) filter (where a2.run_id is not null) as retried, "
        "count(*) filter (where a2.outcome = 'valid') as retry_recovered, "
        "count(*) filter (where a2.outcome in ('malformed','failed','interrupted')) as retry_failed, "
        "count(*) filter (where r.status = 'failed') as failed_runs, "
        "count(*) filter (where r.status = 'completed') as completed_runs, "
        "count(*) filter (where r.quota_charged and r.quota_refunded) as refunded_runs "
        "from speaking_evaluation_runs r "
        "left join speaking_evaluation_attempts a1 on a1.run_id = r.id and a1.attempt_no = 1 "
        "left join speaking_evaluation_attempts a2 on a2.run_id = r.id and a2.attempt_no = 2 "
        "where r.created_at > now() - make_interval(days => :d)",
        d=days,
    )
    r = {k: int(v or 0) for k, v in (r or {}).items()}
    wa = r.get("with_audit", 0)
    return {
        "window_days": days,
        **r,
        "runs_without_attempt_rows": r.get("runs", 0) - wa,
        "first_attempt_malformed_rate": (r["first_malformed"] / wa) if wa else None,
        "first_attempt_malformed_ci95": _wilson(r.get("first_malformed", 0), wa),
        "retry_recovery_rate": (r["retry_recovered"] / r["retried"]) if r.get("retried") else None,
        "final_failure_rate": (r["failed_runs"] / r["runs"]) if r.get("runs") else None,
        "note": "Counts come from stored run and attempt rows only. null = not enough data. This is a reliability figure, not a quality measure of the scores.",
    }


# ------------------------------------------------------------------ health
async def _timed(coro: Any, timeout: float = 4.0) -> dict:
    t0 = time.monotonic()
    try:
        detail = await asyncio.wait_for(coro, timeout)
        return {"ok": True, "ms": int((time.monotonic() - t0) * 1000), **(detail or {})}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "ms": int((time.monotonic() - t0) * 1000), "error": type(exc).__name__}


async def health(db: AsyncSession) -> dict:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from app.core.rate_limit import get_redis
    from app.services.ai.model_registry import service as registry

    s = get_settings()

    async def db_check() -> dict:
        # Connectivity first. Every DB probe runs in its own SAVEPOINT: a failing probe must not abort the
        # request's transaction (Round 16 defect R16-D03: one swallowed error left the transaction aborted and
        # every later query of this endpoint failed -> 500 without CORS headers).
        async with db.begin_nested():
            await db.execute(text("select 1"))
        try:
            cfg = Config(str(Path(__file__).resolve().parents[3] / "alembic.ini"))
            cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[3] / "alembic"))
            head = ScriptDirectory.from_config(cfg).get_current_head()
        except Exception:  # noqa: BLE001
            head = None
        cur = None
        note = None
        try:
            async with db.begin_nested():
                cur = (await db.execute(text("select version_num from alembic_version"))).scalar_one_or_none()
        except Exception:  # noqa: BLE001 -- by design the runtime role tl_app has NO access to alembic_version
            note = "not readable by the runtime database role (least privilege: alembic_version belongs to the migration role)"
        return {"revision": cur, "code_head": head, "in_sync": (bool(head and cur == head) if cur else None), **({"revision_note": note} if note else {})}

    async def redis_check() -> dict:
        r = get_redis()
        await r.ping()
        beat = await r.get("arq:queue:health-check")
        queued = await r.zcard("arq:queue")
        return {"queue_length": int(queued), "worker_heartbeat": beat.decode() if isinstance(beat, bytes) else beat, "worker_alive": bool(beat)}

    async def ollama_check() -> dict:
        digest = await registry.fetch_ollama_digest(s.ollama_chat_model)
        async with db.begin_nested():
            base = await _row(db, "select artifact_digest, status from ai_model_versions where is_baseline order by registered_at limit 1")
        return {"model": s.ollama_chat_model, "installed_digest": (digest or "")[:12] or None, "model_installed": bool(digest),
                "baseline_status": base and base["status"], "baseline_digest_matches": bool(base and digest and base["artifact_digest"] == digest)} | ({} if digest else {"ok_override": False})

    out = {"database": await _timed(db_check()), "redis_and_worker": await _timed(redis_check()), "ollama": await _timed(ollama_check(), 8.0)}
    if out["ollama"].get("ok") and out["ollama"].get("ok_override") is False:
        out["ollama"]["ok"] = False
    recent = await _row(
        db,
        "select count(*) filter (where status='completed') as completed, count(*) filter (where status='failed') as failed, max(completed_at) as last_completed "
        "from speaking_evaluation_runs where created_at > now() - interval '7 days'",
    )
    out["local_tools"] = {"ffmpeg": bool(shutil.which("ffmpeg")), "ffprobe": bool(shutil.which("ffprobe")),
                          "vosk_model_visible_from_api": Path(s.vosk_model_path).exists(),
                          "vosk_note": "Vosk runs inside the worker. It is verified by completed speaking runs, not by this API process."}
    out["speaking_pipeline_7d"] = _j(recent or {})
    out["ok"] = all(out[k].get("ok") for k in ("database", "redis_and_worker", "ollama")) and out["local_tools"]["ffmpeg"]
    return _j(out)


# ------------------------------------------------------------------ governance gates (state, never a switch)
GATES = (
    ("d9_trusted_capture", "BLOCKED", "Trusted-capture provenance (D9) is not open. training_student_capture_time() returns NULL."),
    ("master_4_2", "NOT APPROVED", "Using student recordings for AI Training (Master 4.2) is not approved. Speaking submissions never enter a training dataset automatically."),
    ("model_activation", "OWNER ONLY", "No model is activated, promoted or replaced from the application. qwen3:8b is the ACTIVE_BASELINE."),
    ("teacher_labelling_of_student_audio", "CONSENT-GATED", "A student recording reaches Teacher Review only with an approved student policy, an Admin-verified adult, an effective per-recording consent and a trusted capture time. The speaker is never verified."),
)
D9_OPEN_GATE = ("d9_trusted_capture", "OPEN (CAPTURE INTEGRITY ONLY)",
                "D9 reads the append-only proof of a server-timed capture (database clock, gap-free chunks, real-time arrival, challenge words in order). The SPEAKER IS NOT VERIFIED (SPEAKER_UNVERIFIED): a second voice, a live relay or a real-time splice are not detected. "
                "Opening D9 approves no policy, verifies no adult and creates no consent.")


async def governance(db: AsyncSession) -> dict:
    s = get_settings()
    flags = {n: bool(getattr(s, n)) for n in sorted(type(s).model_fields) if n.endswith("_enabled")}
    locked = {"training_auto_submission_enabled": "must stay OFF until D9 / Master 4.2 are approved", "speech_pronunciation_enabled": "experimental, separate approval"}
    capture = await _row(db, "select training_student_capture_time(cast(:u as uuid)) as t", u=str(uuid.UUID(int=0)))
    d9_row = await _row(db, "select position('capture_proofs' in prosrc) > 0 as o from pg_proc where proname = 'training_student_capture_time'")
    d9_open = bool(d9_row and d9_row["o"])
    baseline = await _row(db, "select version_label, status, artifact_ref, left(artifact_digest, 12) as digest from ai_model_versions where is_baseline order by registered_at limit 1")
    policy = await _rows(db, "select audience, version, status from training_consent_policy_versions order by audience, created_at desc")
    latest_policy: dict[str, dict] = {}
    for r in policy:
        latest_policy.setdefault(r["audience"], r)
    gold = await _row(
        db,
        "select (select count(*) from synthetic_gold_items) as items, "
        "(select count(*) from (select distinct on (user_id) kind from synthetic_gold_annotator_registry order by user_id, declared_at desc, id desc) k where kind = 'human_teacher') as attested_human_teachers, "
        "(select count(*) from synthetic_gold_annotations a join synthetic_gold_items i on i.id = a.item_id where i.usage_restriction = 'research') as research_labels, "
        "(select count(*) from synthetic_gold_items where approved_at is not null) as approved_items",
    )
    return _j({
        "gates": [{"gate": g, "state": st, "why": why} for g, st, why in (D9_OPEN_GATE if (g0 == "d9_trusted_capture" and d9_open) else (g0, st0, why0) for g0, st0, why0 in GATES)],
        "d9_capture_time_function_returns_null": capture is not None and capture["t"] is None,
        "d9_function_reads_capture_proofs": d9_open,
        "baseline": baseline,
        "consent_policy_latest": list(latest_policy.values()),
        "synthetic_gold": gold,
        "feature_flags": [{"flag": k, "enabled": v, "locked_note": locked.get(k)} for k, v in flags.items()],
        "note": "Read-only. Gates are changed only by the owner outside the application; this page can never open one.",
    })
