import pytest

from app.services.ai.training import train_config as tc


def test_defaults_are_valid_and_match_verified_hardware_envelope():
    cfg = tc.validate_config({})
    assert cfg["micro_batch_size"] == 2 and cfg["max_seq_len"] == 1280 and cfg["lora_rank"] == 16
    assert cfg["precision"] == "fp16" and cfg["gradient_checkpointing"] is True and cfg["device"] == "cuda"
    assert tc.effective_batch(cfg) == 16
    assert cfg["base_model"] == "Qwen/Qwen3-1.7B"


def test_config_sha_is_stable_and_changes_with_any_value():
    a = tc.validate_config({"seed": 1})
    assert tc.config_sha256(a) == tc.config_sha256(tc.validate_config({"seed": 1}))
    assert tc.config_sha256(a) != tc.config_sha256(tc.validate_config({"seed": 2}))
    # identical to the registry's canonical hash
    from app.services.ai.model_registry.lifecycle import canonical_sha256
    assert tc.config_sha256(a) == canonical_sha256(a)


@pytest.mark.parametrize("override,problem", [
    ({"micro_batch_size": 4}, "micro_batch_size_out_of_range"),   # measured 13 GB > 12 GB: PROHIBITED
    ({"micro_batch_size": 3}, "micro_batch_size_out_of_range"),
    ({"micro_batch_size": 0}, "micro_batch_size_out_of_range"),
    ({"max_seq_len": 2048}, "max_seq_len_out_of_range"),
    ({"lora_rank": 32}, "lora_rank_out_of_range"),
    ({"precision": "bf16"}, "precision_must_be_fp16"),
    ({"precision": "fp32"}, "precision_must_be_fp16"),
    ({"gradient_checkpointing": False}, "gradient_checkpointing_must_be_true"),
    ({"method": "full"}, "method_must_be_lora"),
    ({"base_model": "someone/else"}, "base_model_not_whitelisted"),
    ({"base_model": "../../etc"}, "base_model_not_whitelisted"),
    ({"prompt_profile": "production_long"}, "prompt_profile_not_whitelisted"),
    ({"unknown_flag": 1}, "unknown_key:unknown_flag"),
    ({"learning_rate": 1.0}, "learning_rate_out_of_range"),
    ({"epochs": 0}, "epochs_out_of_range"),
    ({"epochs": True}, "epochs_must_be_int"),
    ({"target_modules": ["q_proj", "lm_head"]}, "target_modules_invalid"),
    ({"target_modules": []}, "target_modules_invalid"),
    ({"gpu_temp_abort_c": 90}, "gpu_temp_abort_c_out_of_range"),   # approved abort limit is 83 C
    ({"grad_accum_steps": 64, "micro_batch_size": 2}, "effective_batch_over_64"),
    ({"lora_alpha": 8}, "lora_alpha_out_of_range"),
    ({"device": "tpu"}, "device_must_be_cuda_or_cpu"),
])
def test_prohibited_configs_are_rejected_not_clamped(override, problem):
    with pytest.raises(tc.ConfigError) as ei:
        tc.validate_config(override)
    assert any(p.startswith(problem) for p in ei.value.problems), ei.value.problems


def test_all_problems_are_reported_together():
    with pytest.raises(tc.ConfigError) as ei:
        tc.validate_config({"micro_batch_size": 4, "precision": "bf16", "bogus": 1})
    assert len(ei.value.problems) == 3


def test_micro_batch_4_message_points_to_gradient_accumulation():
    with pytest.raises(tc.ConfigError) as ei:
        tc.validate_config({"micro_batch_size": 4})
    assert "grad_accum_steps" in ei.value.problems[0]


def test_effective_batch_is_controlled_by_accumulation():
    cfg = tc.validate_config({"micro_batch_size": 2, "grad_accum_steps": 8})
    assert tc.effective_batch(cfg) == 16
    assert tc.steps_plan(266, cfg) == {"steps_per_epoch": 17, "total_steps": 51, "effective_batch": 16, "last_group_rows": 10}
    assert tc.steps_plan(10, cfg)["steps_per_epoch"] == 1  # a single partial group is still trained
    with pytest.raises(tc.ConfigError):
        tc.steps_plan(0, cfg)


def test_approved_run_plan_uses_all_262_rows_with_a_partial_last_group():
    cfg = tc.validate_config({"micro_batch_size": 2, "grad_accum_steps": 4, "epochs": 3})
    plan = tc.steps_plan(262, cfg)
    assert plan == {"steps_per_epoch": 33, "total_steps": 99, "effective_batch": 8, "last_group_rows": 6}
    # exactly divisible case has no partial group
    assert tc.steps_plan(256, cfg)["steps_per_epoch"] == 32 and tc.steps_plan(256, cfg)["last_group_rows"] == 8


def test_test_only_model_registry_override_does_not_widen_the_default():
    tiny = {"test-tiny/qwen3": {"revision": "0" * 40, "dir": "tiny"}}
    assert tc.validate_config({"base_model": "test-tiny/qwen3"}, base_models=tiny)["base_model"] == "test-tiny/qwen3"
    with pytest.raises(tc.ConfigError):
        tc.validate_config({"base_model": "test-tiny/qwen3"})


def test_pinned_base_revision_matches_downloaded_manifest():
    assert tc.BASE_MODELS["Qwen/Qwen3-1.7B"]["revision"] == "70d244cc86ccca08cf5af4e1e306ecf908b1ad5e"
