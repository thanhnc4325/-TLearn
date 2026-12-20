"""Day 6 design contract, pinned: the student and the production baseline have SEPARATE serving contracts (different prompt profile, prompt hash,
model identity), the student's contract is bound to the exact schema/validator/serialization it was trained and validated with, and nothing of it is
registered or active. Reads a JSON fixture + code + (optionally) evidence files; NO database, NO model, NO network."""
import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

import app.services.speaking.speaking_evaluation_service as svc
from app.services.speaking.speaking_evaluation_service import SpeakingEvaluationModelOutput

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "student_serving_contract_v3.example.json"
HEX64 = re.compile(r"^[0-9a-f]{64}$")


@pytest.fixture(scope="module")
def contract():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _prompt_module():
    for root in (Path("/training"), Path(__file__).resolve().parents[3] / "training"):
        p = root / "trainer" / "tlearn_trainer" / "prompt.py"
        if p.exists():
            spec = importlib.util.spec_from_file_location("tlearn_prompt_contract", p)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            return m
    pytest.skip("trainer prompt.py not available")


def _evidence(rel: str) -> Path | None:
    for root in (Path("/training"), Path(__file__).resolve().parents[3] / "training"):
        p = root / rel
        if p.exists():
            return p
    return None


def _canon(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def test_fixture_is_clearly_marked_as_a_design_example_and_nothing_is_active(contract):
    assert "NOT REGISTERED" in contract["_status"] and "NOT ACTIVE" in contract["_status"]
    assert contract["student"]["evaluation_evidence"]["recorded_in_database"] is False
    assert contract["student"]["evaluation_evidence"]["accuracy_claim"].startswith("NONE")


def test_baseline_and_student_contracts_are_separate_with_no_cross_contamination(contract):
    b, s = contract["baseline"], contract["student"]["serving_contract"]
    assert b["prompt_profile"] == "production_long" and s["prompt_profile"] == "compact_v2"
    assert b["system_prompt_template_sha256"] != s["system_prompt_sha256"]
    assert b["ollama_digest"] != contract["student"]["version"]["artifact_digest"]
    assert b["ollama_tag"] == "qwen3:8b" and contract["student"]["version"]["artifact_ref"] != b["ollama_tag"]
    assert contract["student"]["version"]["declared_tasks"] == ["speaking_submission_eval"], "the student is trained for ONE task only"


def test_baseline_contract_matches_the_unchanged_production_prompt_and_schema(contract):
    b = contract["baseline"]
    assert hashlib.sha256(svc.SYSTEM_PROMPT_TEMPLATE.encode("utf-8")).hexdigest() == b["system_prompt_template_sha256"]
    assert _canon(SpeakingEvaluationModelOutput.model_json_schema()) == b["output_schema"]["canonical_sha256"]
    assert b["ollama_digest"].startswith("500a1f067a9f") and HEX64.match(b["ollama_digest"])


def test_student_contract_is_bound_to_the_exact_prompt_serialization_and_schema(contract):
    s = contract["student"]["serving_contract"]
    prompt = _prompt_module()
    assert prompt.system_sha256_for("compact_v2") == s["system_prompt_sha256"] == "9b4f1d2cc646149630530a5349f4c239e3c365fb802b87989963d21156095f3d"
    assert prompt.serialization_for("compact_v2") == s["target_serialization"] == "serving_sorted_v1"
    assert prompt.user_text("{topic}", "{transcript}") == s["user_message_template"]
    # the schema the student was trained/validated for is byte-identical to the one the production provider sends today
    assert _canon(SpeakingEvaluationModelOutput.model_json_schema()) == s["output_schema"]["canonical_sha256"]


def test_student_identity_digests_are_full_length_and_match_the_reported_prefixes(contract):
    v = contract["student"]["version"]
    for key in ("artifact_digest", "artifact_sha256", "merged_safetensors_sha256", "modelfile_sha256", "dataset_sha256", "train_config_sha256"):
        assert HEX64.match(v[key]), f"{key} must be a full 64-hex digest, never a truncated or invented value"
    assert v["merged_safetensors_sha256"].startswith("73f116f7") and v["artifact_sha256"].startswith("efd234b0")
    assert v["artifact_digest"].startswith("775d27be0bf9")


def test_student_generation_config_is_pinned_and_differs_from_the_baseline_default(contract):
    g = contract["student"]["serving_contract"]["generation"]
    assert (g["temperature"], g["seed"], g["num_predict"], g["think"]) == (0, 1, 1500, False)
    assert contract["baseline"]["generation"]["options"] is None, "today the provider passes no options; the student REQUIRES them (validated at temperature 0)"
    assert contract["student"]["serving_contract"]["validated_with_exactly_this_generation_config"] is True


def test_contract_matches_the_recorded_evidence_when_available(contract):
    """Cross-check against the real Day 3 artefacts (skipped where the training directory is not mounted)."""
    v = contract["student"]["version"]
    checks = [
        ("evidence/gguf_student_sha_v3.txt", lambda t: t.split()[0] == v["artifact_sha256"]),
        ("evidence/artifact_verify_v3.json", lambda t: json.loads(t)["digest"] == v["merged_safetensors_sha256"] and json.loads(t)["ok"]),
        ("evidence/ollama_student_v3_digest.txt", lambda t: v["artifact_digest"] in t),
    ]
    seen = 0
    for rel, fn in checks:
        p = _evidence(rel)
        if p is None:
            continue
        assert fn(p.read_text(encoding="utf-8")), rel
        seen += 1
    for rel, key in (("ollama_isolated/Modelfile.student-v3", "modelfile_sha256"),):
        p = _evidence(rel)
        if p is not None:
            assert hashlib.sha256(p.read_bytes()).hexdigest() == v[key], rel
            seen += 1
    m = _evidence("evidence/val_gate/runs/v3_compact_v2_student/metrics.json")
    if m is not None:
        assert hashlib.sha256(m.read_bytes()).hexdigest() == contract["student"]["evaluation_evidence"]["metrics_sha256"]
        assert json.loads(m.read_text(encoding="utf-8"))["gate"]["verdict"] == "PASS"
        seen += 1
    if seen == 0:
        pytest.skip("no evidence files mounted")
