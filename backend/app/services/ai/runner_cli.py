"""Command line used by the host-side runners (training/pipeline/master4): every sub-command is ONE database transaction and prints ONE JSON object on stdout (logs go to stderr).
Run inside the application image on the database network with DATABASE_URL of the application role (tl_app); never as a superuser. No model, GPU or network call happens here.

  python -m app.services.ai.runner_cli <queue> claim --owner O [--lease-seconds N]
  python -m app.services.ai.runner_cli <queue> heartbeat --id ID --owner O [--phase P]
  python -m app.services.ai.runner_cli <queue> recover
  python -m app.services.ai.runner_cli <queue> retry|fail --id ID --owner O --reason R
  python -m app.services.ai.runner_cli <queue> cancel --id ID --owner O
  python -m app.services.ai.runner_cli evaluation inputs --id ID --owner O --out-dir DIR        (writes DIR/items.json, prints the verified inputs without the item bodies)
  python -m app.services.ai.runner_cli evaluation finish --id ID --owner O --dir DIR --candidate-digest D --baseline-digest D [--seconds S]
  python -m app.services.ai.runner_cli resume precheck|finish ...
<queue> = evaluation | resume
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

from app.db.session import AsyncSessionLocal
from app.services.ai import eval_analysis, runner_service as rs


def _load(path: Path) -> dict[str, dict]:
    d = json.loads(path.read_text(encoding="utf-8"))
    return {r["item_id"]: r for r in d["records"]}


async def run(a: argparse.Namespace) -> dict:
    async with AsyncSessionLocal() as db:
        k = a.queue
        if a.cmd == "claim":
            row = await rs.claim_next(db, k, a.owner, lease_seconds=a.lease_seconds)
            return {"claimed": row is not None, "request": row}
        if a.cmd == "heartbeat":
            return await rs.heartbeat(db, k, uuid.UUID(a.id), a.owner, lease_seconds=a.lease_seconds, phase=a.phase)
        if a.cmd == "recover":
            return await rs.recover_stale(db, k)
        if a.cmd in ("retry", "fail"):
            return await rs.retry_or_fail(db, k, uuid.UUID(a.id), a.owner, reason=a.reason, retryable=a.cmd == "retry")
        if a.cmd == "cancel":
            return await rs.acknowledge_cancel(db, k, uuid.UUID(a.id), a.owner)
        if k == "evaluation" and a.cmd == "inputs":
            inp = await rs.eval_inputs(db, uuid.UUID(a.id), a.owner)
            out = Path(a.out_dir)
            out.mkdir(parents=True, exist_ok=True)
            (out / "items.json").write_text(json.dumps(inp.pop("items"), ensure_ascii=False), encoding="utf-8")
            return inp
        if k == "evaluation" and a.cmd == "finish":
            d = Path(a.dir)
            items = json.loads((d / "items.json").read_text(encoding="utf-8"))
            analysis = eval_analysis.analyze(items, _load(d / "candidate.json"), _load(d / "baseline.json"))
            (d / "analysis.json").write_text(json.dumps(analysis, ensure_ascii=False, indent=1), encoding="utf-8")
            return await rs.complete_evaluation(db, uuid.UUID(a.id), a.owner, analysis=analysis, candidate_digest=a.candidate_digest, baseline_digest=a.baseline_digest, duration_seconds=a.seconds)
        if k == "resume" and a.cmd == "precheck":
            return await rs.resume_precheck(db, uuid.UUID(a.id), a.owner)
        if k == "resume" and a.cmd == "finish":
            return await rs.complete_resume(db, uuid.UUID(a.id), a.owner, child_job_id=uuid.UUID(a.child), checkpoint_sha256=a.checkpoint_sha256)
    raise rs.RunnerError("bad_command", f"{a.queue} {a.cmd}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("queue", choices=sorted(rs.QUEUES))
    ap.add_argument("cmd", choices=["claim", "heartbeat", "recover", "retry", "fail", "cancel", "inputs", "finish", "precheck"])
    ap.add_argument("--id")
    ap.add_argument("--owner", default="runner")
    ap.add_argument("--lease-seconds", type=int, default=rs.DEFAULT_LEASE_SECONDS)
    ap.add_argument("--phase")
    ap.add_argument("--reason", default="unspecified")
    ap.add_argument("--out-dir")
    ap.add_argument("--dir")
    ap.add_argument("--candidate-digest")
    ap.add_argument("--baseline-digest")
    ap.add_argument("--seconds", type=float)
    ap.add_argument("--child")
    ap.add_argument("--checkpoint-sha256")
    a = ap.parse_args(argv)
    try:
        out = asyncio.run(run(a))
        code = 0
    except rs.RunnerError as exc:
        out, code = {"error": exc.code, "message": exc.message}, 3
    sys.stdout.write(json.dumps(out, ensure_ascii=False, default=str) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
