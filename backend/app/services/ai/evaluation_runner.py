"""Baseline-vs-candidate evaluation runner (production program, Phase 8). A LIBRARY with injected scorers: it never calls a model, a network or a GPU by itself.
Running it against real models is a separate, approved operation (gates G4/G5/G6); the unit tests use fake scorers.

What it guarantees (tests/unit/test_evaluation_runner.py):
  * both models score the IDENTICAL item list (same ids, same order) under the same fixed contract; any difference in the item set is refused;
  * every result carries the dataset id/hash, each model's artifact digest, the prompt and serving-contract hashes, the seed, temperature and run configuration;
  * three kinds of evidence are NEVER mixed or renamed:
      - `validator_compliance`  : the output parsed and satisfied the rubric schema (says nothing about correctness);
      - `agreement_with_pseudo_labels` : closeness to silver labels produced by a model (here qwen3:8b) - NOT human accuracy;
      - `agreement_with_human_gold`    : only computed when EVERY item has label_kind == 'gold'; otherwise it is absent (never zero, never estimated);
  * metrics: per-dimension and total absolute error, share within tolerance, missing / malformed / failed outputs, latency (mean, p50, p95), grouped by CEFR/level hint;
  * uncertainty: a seeded bootstrap 95 % interval of the mean total error and an explicit sample-size caveat; small groups (n < 10) are flagged;
  * the runner never approves, registers or activates a model: `decision` is always "not_decided_owner_review_required".
"""

import json
import random
import statistics
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.services.evaluation.metrics import pearson, spearman

DIMENSIONS = ("content", "grammar", "vocabulary", "fluency")
MAX = {"content": 40.0, "grammar": 25.0, "vocabulary": 20.0, "fluency": 15.0}
SMALL_GROUP = 10
TOLERANCE_FRACTION = 0.10   # "within" = absolute error <= 10 % of the maximum, the same threshold as the gold-label disagreement rule

Scorer = Callable[[dict], Awaitable[dict]]   # item -> {"content": x, "grammar": x, "vocabulary": x, "fluency": x}; may raise (counted as failed)


class EvaluationError(ValueError):
    pass


@dataclass(frozen=True)
class EvalItem:
    item_id: str
    topic: str
    transcript: str
    level: str                     # CEFR / level hint, "unknown" allowed
    reference: dict[str, float]    # reference scores for the four dimensions
    label_kind: str                # "silver" (model pseudo-label) or "gold" (human)


@dataclass(frozen=True)
class ModelUnderTest:
    name: str
    artifact_digest: str
    scorer: Scorer
    serving_contract_hash: str
    prompt_hash: str
    option_id: str = ""


@dataclass(frozen=True)
class RunConfig:
    dataset_id: str
    dataset_sha256: str
    seed: int = 42
    temperature: float = 0.0
    bootstrap_resamples: int = 1000
    extra: dict[str, Any] = field(default_factory=dict)


def _valid(out: Any) -> bool:
    if not isinstance(out, dict) or set(out) != set(DIMENSIONS):
        return False
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= MAX[d] for d, v in out.items())


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def _bootstrap_ci(values: list[float], resamples: int, seed: int) -> list[float] | None:
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(values, k=len(values))) for _ in range(resamples))
    return [means[int(0.025 * (resamples - 1))], means[int(0.975 * (resamples - 1))]]


def _metrics(rows: list[dict], items_by_id: dict[str, EvalItem], cfg: RunConfig, *, human: bool) -> dict:
    ok = [r for r in rows if r["status"] == "ok"]
    out: dict[str, Any] = {"n": len(rows), "scored": len(ok), "missing_or_failed": sum(r["status"] == "failed" for r in rows), "malformed": sum(r["status"] == "malformed" for r in rows)}
    out["validator_compliance"] = {"rate": (len(ok) / len(rows)) if rows else None, "meaning": "output satisfied the rubric schema; says nothing about correctness"}
    lat = [r["latency_ms"] for r in rows if r.get("latency_ms") is not None]
    out["latency_ms"] = {"mean": statistics.fmean(lat) if lat else None, "p50": _pct(lat, 0.5), "p95": _pct(lat, 0.95)}
    key = "agreement_with_human_gold" if human else "agreement_with_pseudo_labels"
    if not ok:
        out[key] = None
        return out
    dim_err = {d: [abs(r["scores"][d] - items_by_id[r["item_id"]].reference[d]) for r in ok] for d in DIMENSIONS}
    tot_err = [abs(sum(r["scores"].values()) - sum(items_by_id[r["item_id"]].reference.values())) for r in ok]
    out[key] = {
        "per_dimension_mean_abs_error": {d: statistics.fmean(v) for d, v in dim_err.items()},
        "per_dimension_within_tolerance": {d: sum(e <= TOLERANCE_FRACTION * MAX[d] for e in v) / len(v) for d, v in dim_err.items()},
        "total_mean_abs_error": statistics.fmean(tot_err),
        "total_within_tolerance": sum(e <= TOLERANCE_FRACTION * 100 for e in tot_err) / len(tot_err),
        "total_mean_abs_error_ci95_bootstrap": _bootstrap_ci(tot_err, cfg.bootstrap_resamples, cfg.seed),
        # Round 10: root-mean-square error, rank/linear correlation and exact agreement. Correlations are None (never 0) when undefined (fewer than 2 items or no variance).
        "per_dimension_rmse": {d: statistics.fmean([e * e for e in v]) ** 0.5 for d, v in dim_err.items()},
        "total_rmse": statistics.fmean([e * e for e in tot_err]) ** 0.5,
        "per_dimension_exact_agreement": {d: sum(e <= 1e-9 for e in v) / len(v) for d, v in dim_err.items()},
        "total_exact_agreement": sum(e <= 1e-9 for e in tot_err) / len(tot_err),
        "total_pearson": pearson([sum(r["scores"].values()) for r in ok], [sum(items_by_id[r["item_id"]].reference.values()) for r in ok]),
        "total_spearman": spearman([sum(r["scores"].values()) for r in ok], [sum(items_by_id[r["item_id"]].reference.values()) for r in ok]),
        "per_dimension_pearson": {d: pearson([r["scores"][d] for r in ok], [items_by_id[r["item_id"]].reference[d] for r in ok]) for d in DIMENSIONS},
        "per_dimension_spearman": {d: spearman([r["scores"][d] for r in ok], [items_by_id[r["item_id"]].reference[d] for r in ok]) for d in DIMENSIONS},
        "sample_size_note": "fewer than 10 scored items: treat every figure here as anecdotal" if len(ok) < SMALL_GROUP else None,
        "reference": "independent human gold labels" if human else "silver pseudo-labels from a model (agreement with that labelling model, NOT human accuracy)",
    }
    return out


async def _score_all(model: ModelUnderTest, items: Sequence[EvalItem]) -> list[dict]:
    rows = []
    for it in items:
        started = time.monotonic()
        try:
            raw = await model.scorer({"item_id": it.item_id, "topic": it.topic, "transcript": it.transcript})
            # a scorer that replays an externally measured call may report its own latency (never trusted for anything but the latency statistics)
            reported_latency = raw.pop("_latency_ms", None) if isinstance(raw, dict) else None
            status, scores = ("ok", {d: float(raw[d]) for d in DIMENSIONS}) if _valid(raw) else ("malformed", None)
        except Exception as exc:  # noqa: BLE001 - a failed call is data, not a crash; it is counted and the type kept
            status, scores = "failed", None
            rows.append({"item_id": it.item_id, "status": status, "scores": scores, "latency_ms": None, "error_type": type(exc).__name__})
            continue
        measured = int((time.monotonic() - started) * 1000)
        rows.append({"item_id": it.item_id, "status": status, "scores": scores, "latency_ms": reported_latency if isinstance(reported_latency, int) else measured})
    return rows


async def run_evaluation(items: Sequence[EvalItem], baseline: ModelUnderTest, candidate: ModelUnderTest, cfg: RunConfig) -> dict:
    if not items:
        raise EvaluationError("no evaluation items")
    ids = [i.item_id for i in items]
    if len(set(ids)) != len(ids):
        raise EvaluationError("duplicate item ids")
    if baseline.artifact_digest == candidate.artifact_digest:
        raise EvaluationError("baseline and candidate have the same artifact digest")
    for m in (baseline, candidate):
        if not m.artifact_digest or not m.serving_contract_hash or not m.prompt_hash:
            raise EvaluationError(f"{m.name}: artifact digest, prompt hash and serving contract hash are required")
    if baseline.serving_contract_hash != candidate.serving_contract_hash or baseline.prompt_hash != candidate.prompt_hash:
        raise EvaluationError("baseline and candidate must be evaluated under the identical prompt and serving contract")
    for i in items:
        if i.label_kind not in ("silver", "gold") or set(i.reference) != set(DIMENSIONS):
            raise EvaluationError(f"item {i.item_id}: unknown label kind or incomplete reference")
    human = all(i.label_kind == "gold" for i in items)
    by_id = {i.item_id: i for i in items}
    result: dict[str, Any] = {
        "decision": "not_decided_owner_review_required",
        "dataset": {"id": cfg.dataset_id, "sha256": cfg.dataset_sha256, "n": len(items), "label_kinds": sorted({i.label_kind for i in items}), "item_ids": ids},
        "config": {"seed": cfg.seed, "temperature": cfg.temperature, "bootstrap_resamples": cfg.bootstrap_resamples, "tolerance_fraction": TOLERANCE_FRACTION, **cfg.extra},
        "evidence_kinds": {"validator_compliance": True, "agreement_with_pseudo_labels": not human, "agreement_with_human_gold": human},
        "caveats": [f"n = {len(items)}: intervals are wide; differences smaller than the interval are not evidence of a better model.",
                    "Agreement with silver labels measures closeness to the labelling model, not human accuracy." if not human else "Gold labels: results still depend on annotator agreement."],
        "models": {},
    }
    for role, m in (("baseline", baseline), ("candidate", candidate)):
        rows = await _score_all(m, items)
        groups: dict[str, list[dict]] = defaultdict(list)
        for r in rows:
            groups[by_id[r["item_id"]].level].append(r)
        result["models"][role] = {
            "name": m.name, "option_id": m.option_id, "artifact_digest": m.artifact_digest, "serving_contract_hash": m.serving_contract_hash, "prompt_hash": m.prompt_hash,
            "overall": _metrics(rows, by_id, cfg, human=human),
            "by_level": {lv: {**_metrics(rs, by_id, cfg, human=human), "small_sample": len(rs) < SMALL_GROUP} for lv, rs in sorted(groups.items())},
            "rows": rows,
        }
    return result


def render_markdown(result: dict) -> str:
    d, kinds = result["dataset"], result["evidence_kinds"]
    lines = [f"# Evaluation report - {d['id']}", "", f"Decision: **{result['decision']}** (this runner never approves or activates a model).", "",
             f"Dataset sha256 `{d['sha256']}`, {d['n']} items, label kinds: {', '.join(d['label_kinds'])}. Seed {result['config']['seed']}, temperature {result['config']['temperature']}.", "",
             "Evidence in this report: " + ", ".join(k for k, v in kinds.items() if v) + ". Not present: " + (", ".join(k for k, v in kinds.items() if not v) or "none") + ".", ""]
    key = "agreement_with_human_gold" if kinds["agreement_with_human_gold"] else "agreement_with_pseudo_labels"
    for role in ("baseline", "candidate"):
        m = result["models"][role]
        o = m["overall"]
        a = o.get(key)
        lines += [f"## {role}: {m['name']}", f"- artifact digest `{m['artifact_digest']}`; contract `{m['serving_contract_hash']}`; prompt `{m['prompt_hash']}`",
                  f"- scored {o['scored']}/{o['n']}, failed {o['missing_or_failed']}, malformed {o['malformed']}; validator compliance {o['validator_compliance']['rate']}",
                  f"- latency ms: {o['latency_ms']}"]
        if a:
            lines += [f"- {key}: total MAE {a['total_mean_abs_error']:.2f} (95 % bootstrap {a['total_mean_abs_error_ci95_bootstrap']}), within tolerance {a['total_within_tolerance']:.2%}",
                      f"  - per dimension MAE: {a['per_dimension_mean_abs_error']}", f"  - reference: {a['reference']}"]
        lines += [""]
    lines += ["## Caveats", *[f"- {c}" for c in result["caveats"]], ""]
    return "\n".join(lines)


def write_report(result: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    j, m = out_dir / "evaluation_result.json", out_dir / "evaluation_report.md"
    j.write_text(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    m.write_text(render_markdown(result), encoding="utf-8")
    return j, m
