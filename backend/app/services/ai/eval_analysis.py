"""Offline analysis of recorded evaluation outputs (no model, no GPU, no network): the PRE-REGISTERED protocol of the candidate evaluation (docs/TLEARN_MASTER3_CANDIDATE_EVALUATION_REPORT.md).
Gates decide FAIL; when every gate passes the verdict is INCONCLUSIVE because silver pseudo-labels (produced by the baseline itself) cannot support a PASS. A PASS is never produced here."""
from __future__ import annotations

import statistics
from types import SimpleNamespace
from typing import Any

from app.services.speaking.scoring_plausibility import assess
from app.services.speaking.speaking_evaluation_service import SpeakingEvaluationModelOutput

CATS = ("content", "grammar", "vocabulary", "fluency")


def evaluate_arm(items: dict[str, dict], records: dict[str, dict], label: str) -> dict[str, Any]:
    rows, per_cat_err, tot_err, tot_signed, within10 = [], {c: [] for c in CATS}, [], [], 0
    structural = full = plaus = warn = complete = 0
    reasons: dict[str, int] = {}
    for iid, it in items.items():
        r = records.get(iid)
        row: dict[str, Any] = {"item_id": iid, "status": r["status"] if r else "not_run"}
        if r is None:
            rows.append(row)
            continue
        raw = r.get("raw", "")
        if r["status"] == "ok":
            structural += 1
            try:
                m = SpeakingEvaluationModelOutput.model_validate_json(raw)
                full += 1
                ev = SimpleNamespace(rubric_breakdown=m.rubric_breakdown, overall_feedback=getattr(m, "overall_feedback", "x"), overall_score=sum(float(i.score) for i in m.rubric_breakdown))
                a = assess(ev, it["transcript"], low_confidence_share=0.0)
                if a.ok:
                    plaus += 1
                    warn += bool(a.warnings)
                else:
                    reasons[a.code or "implausible"] = reasons.get(a.code or "implausible", 0) + 1
                complete += all((i.feedback or "").strip() for i in m.rubric_breakdown)
            except Exception as exc:  # noqa: BLE001
                key = "full_schema:" + type(exc).__name__
                reasons[key] = reasons.get(key, 0) + 1
                row["full_schema_error"] = type(exc).__name__
            sc, ref = r["scores"], it["reference"]
            for c in CATS:
                per_cat_err[c].append(abs(sc[c] - ref[c]))
            t, rt = sum(sc.values()), sum(ref.values())
            tot_err.append(abs(t - rt))
            tot_signed.append(t - rt)
            within10 += abs(t - rt) <= 10
            row.update({"total": t, "ref_total": rt})
        else:
            reasons[r["status"]] = reasons.get(r["status"], 0) + 1
        rows.append(row)
    n_ok = len(tot_err)
    lat = [r["latency_ms"] for r in records.values() if r.get("latency_ms")]
    toks = [r["new_tokens"] for r in records.values() if r.get("new_tokens")]
    return {"label": label, "n_items": len(items), "scored_records": len(records), "structural_valid": structural, "full_schema_valid": full, "plausible_of_structural": plaus,
            "plausibility_warnings": warn, "feedback_complete": complete, "failure_reasons": reasons,
            "per_category_mae_vs_silver": {c: round(statistics.mean(v), 3) if v else None for c, v in per_cat_err.items()},
            "total_mae_vs_silver": round(statistics.mean(tot_err), 3) if tot_err else None, "total_signed_bias": round(statistics.mean(tot_signed), 3) if tot_signed else None,
            "within_10_points": f"{within10}/{n_ok}", "latency_ms_per_call_median": statistics.median(lat) if lat else None,
            "new_tokens_mean": round(statistics.mean(toks), 1) if toks else None, "rows": rows}


def analyze(items: list[dict], cand_records: dict[str, dict], base_records: dict[str, dict]) -> dict[str, Any]:
    by_id = {i["item_id"]: i for i in items}
    out: dict[str, Any] = {"candidate": evaluate_arm(by_id, cand_records, "candidate"), "baseline": evaluate_arm(by_id, base_records, "baseline")}
    c, b = out["candidate"], out["baseline"]
    n = len(by_id)
    complete = c["scored_records"] == n and b["scored_records"] == n
    need = max(1, round(0.9 * n))     # 27 of 30
    gates = {f"G1_candidate_structural_validity_ge_{need}_of_{n}": c["structural_valid"] >= need,
             "G2_candidate_plausibility_failures_le_1": (c["structural_valid"] - c["plausible_of_structural"]) <= 1,
             "G3_candidate_validity_ge_baseline": c["structural_valid"] >= b["structural_valid"]}
    if not complete:
        verdict, why = "INCONCLUSIVE", "the run ended before all items of both arms were scored"
    elif not all(gates.values()):
        verdict, why = "FAIL", "pre-registered gate(s) failed: " + ", ".join(k for k, v in gates.items() if not v)
    else:
        verdict, why = "INCONCLUSIVE", "all structural gates passed, but PASS is not attainable: silver pseudo-labels from the baseline itself and a validation split that was monitored during training"
    out.update({"gates": gates, "verdict": verdict, "verdict_reason": why})
    return out
