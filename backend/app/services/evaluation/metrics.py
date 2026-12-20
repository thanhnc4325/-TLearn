"""Evaluation metrics (SMS-PRE Evaluation spec §8) -- pure Python, no I/O, no invented thresholds.

Every function takes real observations and returns descriptive numbers plus the sample size.
Nothing here decides pass/fail except `evaluate_gate`, which only applies a policy that the
project owner supplied explicitly (no defaults, no built-in thresholds).
"""

import math
import random
from collections.abc import Mapping, Sequence
from typing import Any


class MetricError(ValueError):
    pass


def _paired(a: Mapping[str, float], b: Mapping[str, float]) -> list[tuple[str, float, float]]:
    keys = sorted(set(a) & set(b))
    return [(k, float(a[k]), float(b[k])) for k in keys]


def mean(xs: Sequence[float]) -> float:
    if not xs:
        raise MetricError("empty sample")
    return math.fsum(xs) / len(xs)


def stdev(xs: Sequence[float]) -> float:
    """Population standard deviation (the spread of the observed repeats themselves)."""
    m = mean(xs)
    return math.sqrt(math.fsum((x - m) ** 2 for x in xs) / len(xs))


def percentile(xs: Sequence[float], q: float) -> float:
    if not xs:
        raise MetricError("empty sample")
    s = sorted(xs)
    pos = (len(s) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def mae(model: Mapping[str, float], ref: Mapping[str, float]) -> dict[str, float]:
    pairs = _paired(model, ref)
    if not pairs:
        raise MetricError("no common samples")
    return {"mae": mean([abs(m - r) for _, m, r in pairs]), "n": len(pairs)}


def rmse(model: Mapping[str, float], ref: Mapping[str, float]) -> dict[str, float]:
    """Root mean squared error over the samples both sides scored. Penalises large misses more
    than MAE; always >= MAE. Same units as the score (rubric points)."""
    pairs = _paired(model, ref)
    if not pairs:
        raise MetricError("no common samples")
    return {"rmse": math.sqrt(math.fsum((m - r) ** 2 for _, m, r in pairs) / len(pairs)), "n": len(pairs)}


def bias(model: Mapping[str, float], ref: Mapping[str, float]) -> dict[str, float]:
    """Signed mean error (model - reference): >0 means the model scores higher than the teacher."""
    pairs = _paired(model, ref)
    if not pairs:
        raise MetricError("no common samples")
    return {"bias": mean([m - r for _, m, r in pairs]), "n": len(pairs)}


def pearson(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """None when undefined (n<2 or zero variance) -- never a made-up 0."""
    if len(xs) != len(ys):
        raise MetricError("length mismatch")
    if len(xs) < 2:
        return None
    mx, my = mean(xs), mean(ys)
    sxx = math.fsum((x - mx) ** 2 for x in xs)
    syy = math.fsum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    return math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)


def _ranks(xs: Sequence[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    if len(xs) != len(ys):
        raise MetricError("length mismatch")
    return pearson(_ranks(xs), _ranks(ys))


def concordance(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Lin's concordance correlation coefficient: agreement (not just correlation) between two
    sets of continuous scores -- penalises a constant offset, unlike Pearson."""
    if len(xs) != len(ys):
        raise MetricError("length mismatch")
    if len(xs) < 2:
        return None
    mx, my = mean(xs), mean(ys)
    vx = math.fsum((x - mx) ** 2 for x in xs) / len(xs)
    vy = math.fsum((y - my) ** 2 for y in ys) / len(ys)
    cov = math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys)) / len(xs)
    denom = vx + vy + (mx - my) ** 2
    return None if denom == 0 else 2 * cov / denom


def within_tolerance_rate(
    model: Mapping[str, float], ref: Mapping[str, float], tau: float
) -> dict[str, float]:
    pairs = _paired(model, ref)
    if not pairs:
        raise MetricError("no common samples")
    ok = sum(1 for _, m, r in pairs if abs(m - r) <= tau)
    return {"rate": ok / len(pairs), "tau": tau, "n": len(pairs)}


def compare_dimension(
    model: Mapping[str, float], ref: Mapping[str, float], *, tau: float | None = None
) -> dict[str, Any]:
    pairs = _paired(model, ref)
    if not pairs:
        raise MetricError("no common samples")
    ms, rs = [m for _, m, _ in pairs], [r for _, _, r in pairs]
    out: dict[str, Any] = {
        "n": len(pairs),
        "mae": mean([abs(m - r) for m, r in zip(ms, rs)]),
        "rmse": math.sqrt(math.fsum((m - r) ** 2 for m, r in zip(ms, rs)) / len(ms)),
        "bias": mean([m - r for m, r in zip(ms, rs)]),
        "pearson": pearson(ms, rs),
        "spearman": spearman(ms, rs),
        "ccc": concordance(ms, rs),
    }
    if tau is not None:
        out["within_tau_rate"] = within_tolerance_rate(model, ref, tau)["rate"]
        out["tau"] = tau
    return out


def compare_all_dimensions(
    model: Mapping[str, Mapping[str, float]],
    ref: Mapping[str, Mapping[str, float]],
    dims: Sequence[str],
    *,
    tau: Mapping[str, float] | None = None,
) -> dict[str, dict[str, Any]]:
    """model/ref: {sample_id: {dim: score}}. Reported per dimension AND for 'overall'."""
    report = {}
    for dim in [*dims, "overall"]:
        m = {s: v[dim] for s, v in model.items() if dim in v}
        r = {s: v[dim] for s, v in ref.items() if dim in v}
        report[dim] = compare_dimension(m, r, tau=(tau or {}).get(dim))
    return report


def inter_rater_agreement(
    rater_a: Mapping[str, Mapping[str, float]],
    rater_b: Mapping[str, Mapping[str, float]],
    dims: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """Agreement between two teachers on the same samples (same measures as model-vs-teacher)."""
    return compare_all_dimensions(rater_a, rater_b, dims)


def suggest_tolerance(
    rater_a: Mapping[str, Mapping[str, float]],
    rater_b: Mapping[str, Mapping[str, float]],
    dims: Sequence[str],
) -> dict[str, dict[str, float]]:
    """PROPOSAL for the owner to review -- NOT a threshold. A model cannot reasonably be asked to
    agree with a teacher more closely than two teachers agree with each other, so the observed
    |A-B| distribution is offered as the evidence for choosing tau."""
    out = {}
    for dim in [*dims, "overall"]:
        diffs = [
            abs(rater_a[s][dim] - rater_b[s][dim])
            for s in sorted(set(rater_a) & set(rater_b))
            if dim in rater_a[s] and dim in rater_b[s]
        ]
        if diffs:
            out[dim] = {
                "n": len(diffs),
                "median_abs_diff": percentile(diffs, 0.5),
                "p75_abs_diff": percentile(diffs, 0.75),
                "p90_abs_diff": percentile(diffs, 0.9),
                "max_abs_diff": max(diffs),
            }
    return out


def stability(repeats: Mapping[str, Sequence[float]], *, tau: float | None = None) -> dict[str, Any]:
    """repeats: {sample_id: [score from run 1, run 2, ...]} (valid runs only). Needs >=2 runs per
    sample to say anything; samples with fewer are counted but excluded."""
    usable = {k: list(v) for k, v in repeats.items() if len(v) >= 2}
    if not usable:
        raise MetricError("stability needs at least 2 valid repeats per sample")
    stds = [stdev(v) for v in usable.values()]
    ranges = [max(v) - min(v) for v in usable.values()]
    out: dict[str, Any] = {
        "samples_used": len(usable),
        "samples_excluded": len(repeats) - len(usable),
        "mean_std": mean(stds),
        "max_std": max(stds),
        "mean_range": mean(ranges),
        "max_range": max(ranges),
    }
    if tau is not None:
        out["share_range_over_tau"] = sum(1 for r in ranges if r > tau) / len(ranges)
        out["tau"] = tau
    return out


def latency_summary(ms: Sequence[float]) -> dict[str, float]:
    if not ms:
        raise MetricError("no latency observations")
    return {
        "n": len(ms),
        "p50_ms": percentile(ms, 0.5),
        "p95_ms": percentile(ms, 0.95),
        "max_ms": max(ms),
        "mean_ms": mean(ms),
    }


def error_rate(total: int, errors_by_type: Mapping[str, int]) -> dict[str, Any]:
    if total <= 0:
        raise MetricError("total must be positive")
    n_err = sum(errors_by_type.values())
    return {
        "total": total,
        "errors": n_err,
        "error_rate": n_err / total,
        "by_type": dict(errors_by_type),
    }


def score_distribution(scores: Sequence[float], max_score: float, bins: int = 10) -> dict[str, Any]:
    if not scores:
        raise MetricError("empty sample")
    counts = [0] * bins
    for s in scores:
        counts[min(bins - 1, int(s / max_score * bins))] += 1
    return {
        "n": len(scores),
        "mean": mean(scores),
        "std": stdev(scores),
        "min": min(scores),
        "max": max(scores),
        "bin_counts": counts,
        "bin_width": max_score / bins,
    }


def paired_bootstrap_ci(
    diffs: Sequence[float], *, n_boot: int = 2000, confidence: float = 0.95, seed: int = 0
) -> dict[str, float]:
    """Seeded percentile bootstrap CI of the mean of per-sample paired differences
    (e.g. candidate error - baseline error). Wide interval == the data cannot decide."""
    if len(diffs) < 2:
        raise MetricError("need at least 2 paired differences")
    rng = random.Random(seed)
    n = len(diffs)
    means = sorted(mean([diffs[rng.randrange(n)] for _ in range(n)]) for _ in range(n_boot))
    lo = percentile(means, (1 - confidence) / 2)
    hi = percentile(means, 1 - (1 - confidence) / 2)
    return {"mean": mean(diffs), "ci_low": lo, "ci_high": hi, "n": n, "confidence": confidence, "seed": seed}


REQUIRED_POLICY_KEYS = ("min_samples", "max_error_rate", "max_mae_delta_vs_baseline")


def evaluate_gate(policy: Mapping[str, Any], observed: Mapping[str, Any]) -> dict[str, Any]:
    """Applies an OWNER-SUPPLIED policy to measured results.

    policy (all required, no defaults -- thresholds must be locked before the benchmark runs):
      min_samples                 int
      max_error_rate              float
      max_mae_delta_vs_baseline   {dim|'overall': float}   candidate MAE - baseline MAE must be <= this
    optional: max_latency_p95_ms, max_overlap_with_training (int, usually 0)
    observed:
      n_samples, error_rate, mae_delta_ci {dim: {'mean','ci_low','ci_high'}}, [latency_p95_ms], [training_overlap]

    verdict: 'fail' if a limit is clearly violated; 'inconclusive' if evidence is insufficient
    (too few samples, or a CI straddling a limit); otherwise 'pass'.
    """
    missing = [k for k in REQUIRED_POLICY_KEYS if k not in policy]
    if missing:
        raise MetricError(f"gate policy is missing required keys {missing}: thresholds are never defaulted")
    reasons_fail: list[str] = []
    reasons_inconclusive: list[str] = []

    if observed["n_samples"] < policy["min_samples"]:
        reasons_inconclusive.append(f"n_samples {observed['n_samples']} < min_samples {policy['min_samples']}")
    if observed["error_rate"] > policy["max_error_rate"]:
        reasons_fail.append(f"error_rate {observed['error_rate']:.4f} > {policy['max_error_rate']}")

    for dim, limit in policy["max_mae_delta_vs_baseline"].items():
        ci = observed.get("mae_delta_ci", {}).get(dim)
        if ci is None:
            reasons_inconclusive.append(f"no paired comparison for '{dim}'")
        elif ci["ci_low"] > limit:
            reasons_fail.append(f"'{dim}': even the best case of the CI ({ci['ci_low']:.3f}) exceeds {limit}")
        elif ci["ci_high"] > limit:
            reasons_inconclusive.append(f"'{dim}': CI [{ci['ci_low']:.3f}, {ci['ci_high']:.3f}] straddles {limit}")

    if "max_latency_p95_ms" in policy:
        lat = observed.get("latency_p95_ms")
        if lat is None:
            reasons_inconclusive.append("latency not measured")
        elif lat > policy["max_latency_p95_ms"]:
            reasons_fail.append(f"latency p95 {lat:.0f}ms > {policy['max_latency_p95_ms']}")

    if "max_overlap_with_training" in policy:
        ov = observed.get("training_overlap")
        if ov is None:
            reasons_inconclusive.append("training/benchmark overlap not checked")
        elif ov > policy["max_overlap_with_training"]:
            reasons_fail.append(f"training overlap {ov} > {policy['max_overlap_with_training']}")

    verdict = "fail" if reasons_fail else ("inconclusive" if reasons_inconclusive else "pass")
    return {"verdict": verdict, "fail_reasons": reasons_fail, "inconclusive_reasons": reasons_inconclusive}
