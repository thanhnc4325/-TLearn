"""Whitelisted, validated LoRA training configuration (7-day AI sprint, Day 3).

PURE python (stdlib only, no `app` imports): it is imported by the API side (job creation / review) and loaded by file
path inside the GPU trainer image, so both sides apply exactly the same rules.

Every limit below comes from the measured RTX 2060 12 GB probe (training/evidence/vram_probe_2026-11-12.json):
micro-batch 4 at 1280 tokens needs 13 GB (spills into shared memory, 5x slower) and is therefore PROHIBITED here,
not merely discouraged. Unknown keys, wrong types and out-of-range values are rejected; nothing is silently clamped."""
import hashlib
import json
from typing import Any

BASE_MODELS = {
    # repo id -> pinned revision and local directory name below the models root (never taken from user input)
    "Qwen/Qwen3-1.7B": {"revision": "70d244cc86ccca08cf5af4e1e306ecf908b1ad5e", "dir": "Qwen3-1.7B@70d244cc"},
}
# The production speaking prompt is ~800 tokens (measured: every one of 296 examples would exceed 1280), so training uses a
# compact fixed-instruction profile; serving the student requires the same profile (Day 6 integration item).
PROMPT_PROFILES = ("compact_v1", "compact_v2")
# Each whitelisted profile is bound to ONE target serialisation (the order of the JSON keys the model is trained to emit). compact_v2 must use
# `serving_sorted_v1` (= the key order schema-constrained serving emits); compact_v1 keeps the legacy jsonb order it was measured with. The trainer
# refuses to start if its prompt module disagrees with this table (tests/test_profile_serialization + engine guard). The serialisation is derived
# from the profile, so it is part of the config identity through `prompt_profile` without adding a config key (run-1 config sha stays valid).
PROFILE_TARGET_SERIALIZATION = {"compact_v1": "jsonb_order_v1", "compact_v2": "serving_sorted_v1"}
ALLOWED_TARGET_MODULES = ("q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj")
MAX_MICRO_BATCH = 2          # measured: 4 => 13 GB > 12 GB physical VRAM
MAX_SEQ_LEN = 1280           # measured token statistics: p50 946, max 1086
MAX_EFFECTIVE_BATCH = 64
GPU_TEMP_ABORT_LIMIT_C = 83  # approved abort condition

DEFAULTS: dict[str, Any] = {
    "base_model": "Qwen/Qwen3-1.7B",
    "method": "lora",
    "prompt_profile": "compact_v1",
    "precision": "fp16",
    "micro_batch_size": 2,
    "grad_accum_steps": 8,
    "max_seq_len": 1280,
    "lora_rank": 16,
    "lora_alpha": 32,
    "lora_dropout": 0.05,
    "target_modules": list(ALLOWED_TARGET_MODULES),
    "gradient_checkpointing": True,
    "epochs": 3,
    "learning_rate": 1e-4,
    "warmup_ratio": 0.05,
    "weight_decay": 0.0,
    "max_grad_norm": 1.0,
    "seed": 42,
    "save_steps": 20,
    "eval_steps": 20,
    "log_steps": 1,
    "keep_checkpoints": 2,
    "gpu_temp_abort_c": 83,
    "gpu_sample_seconds": 5.0,
    "min_free_vram_mib": 9000,
    "device": "cuda",
}

_INT_RANGE = {"micro_batch_size": (1, MAX_MICRO_BATCH), "grad_accum_steps": (1, 64), "max_seq_len": (128, MAX_SEQ_LEN),
              "lora_rank": (16, 16), "epochs": (1, 10), "seed": (0, 2**31 - 1), "save_steps": (1, 10_000),
              "eval_steps": (1, 10_000), "log_steps": (1, 1_000), "keep_checkpoints": (1, 5),
              "gpu_temp_abort_c": (60, GPU_TEMP_ABORT_LIMIT_C), "min_free_vram_mib": (1000, 12_288)}
_FLOAT_RANGE = {"lora_alpha": (16.0, 64.0), "lora_dropout": (0.0, 0.2), "learning_rate": (1e-5, 5e-4),
                "warmup_ratio": (0.0, 0.3), "weight_decay": (0.0, 0.1), "max_grad_norm": (0.1, 5.0),
                "gpu_sample_seconds": (0.5, 60.0)}


class ConfigError(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def validate_config(raw: dict[str, Any] | None, *, base_models: dict[str, Any] | None = None) -> dict[str, Any]:
    """Returns the full normalised config (defaults + overrides) or raises ConfigError listing EVERY problem."""
    raw = dict(raw or {})
    problems: list[str] = []
    for k in raw:
        if k not in DEFAULTS:
            problems.append(f"unknown_key:{k}")
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}

    if cfg["base_model"] not in (base_models or BASE_MODELS):
        problems.append(f"base_model_not_whitelisted:{cfg['base_model']}")
    if cfg["prompt_profile"] not in PROMPT_PROFILES:
        problems.append(f"prompt_profile_not_whitelisted:{cfg['prompt_profile']}")
    if cfg["method"] != "lora":
        problems.append("method_must_be_lora")
    if cfg["precision"] != "fp16":
        problems.append("precision_must_be_fp16 (Turing RTX 2060 has no bf16)")
    if cfg["gradient_checkpointing"] is not True:
        problems.append("gradient_checkpointing_must_be_true")
    if cfg["device"] not in ("cuda", "cpu"):
        problems.append("device_must_be_cuda_or_cpu")
    for k, (lo, hi) in _INT_RANGE.items():
        v = cfg[k]
        if isinstance(v, bool) or not isinstance(v, int):
            problems.append(f"{k}_must_be_int")
        elif not lo <= v <= hi:
            msg = f"{k}_out_of_range[{lo},{hi}]"
            if k == "micro_batch_size" and v > MAX_MICRO_BATCH:
                msg += " (micro-batch>2 spills out of 12 GB VRAM; use grad_accum_steps)"
            problems.append(msg)
    for k, (lo, hi) in _FLOAT_RANGE.items():
        v = cfg[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            problems.append(f"{k}_must_be_number")
        elif not lo <= float(v) <= hi:
            problems.append(f"{k}_out_of_range[{lo},{hi}]")
    tm = cfg["target_modules"]
    if (not isinstance(tm, list) or not tm or len(set(tm)) != len(tm) or any(m not in ALLOWED_TARGET_MODULES for m in tm)):
        problems.append("target_modules_invalid")
    if not problems:
        if cfg["micro_batch_size"] * cfg["grad_accum_steps"] > MAX_EFFECTIVE_BATCH:
            problems.append(f"effective_batch_over_{MAX_EFFECTIVE_BATCH}")
        if cfg["lora_alpha"] < cfg["lora_rank"]:
            problems.append("lora_alpha_below_rank")
    if problems:
        raise ConfigError(problems)
    cfg["target_modules"] = sorted(tm)
    cfg["lora_alpha"] = float(cfg["lora_alpha"])
    for k in ("lora_dropout", "learning_rate", "warmup_ratio", "weight_decay", "max_grad_norm", "gpu_sample_seconds"):
        cfg[k] = float(cfg[k])
    return cfg


def effective_batch(cfg: dict[str, Any]) -> int:
    return cfg["micro_batch_size"] * cfg["grad_accum_steps"]


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def config_sha256(cfg: dict[str, Any]) -> str:
    """Identical to model_registry.lifecycle.canonical_sha256 (same canonical JSON)."""
    return hashlib.sha256(canonical_json(cfg).encode("utf-8")).hexdigest()


def steps_plan(train_rows: int, cfg: dict[str, Any]) -> dict[str, int]:
    """Optimizer steps for the run. EVERY training row is used in every epoch: the last accumulation group of an epoch may be
    partial (train_rows % effective_batch rows) and is flushed as its own optimizer step (ceil, never dropped)."""
    eb = effective_batch(cfg)
    if train_rows < 1:
        raise ConfigError(["no_training_rows"])
    per_epoch = -(-train_rows // eb)
    last = train_rows - (per_epoch - 1) * eb
    return {"steps_per_epoch": per_epoch, "total_steps": per_epoch * cfg["epochs"], "effective_batch": eb, "last_group_rows": last}
