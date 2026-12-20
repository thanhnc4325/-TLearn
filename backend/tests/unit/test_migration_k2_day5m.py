"""Day 5M static checks for migration k2g7b9d1e4f6 (Option C), the historical-file pins, the new manifests and the .gitattributes exception.
No database. The behaviour of the migration itself is tested against PostgreSQL in tests/integration/test_day5m_migration_pg.py."""
import ast
import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

ALEMBIC = Path(__file__).resolve().parents[2] / "alembic"
VERSIONS = ALEMBIC / "versions"
K2, J1F6, CORE, REGISTRY = "k2g7b9d1e4f6", "j1f6a8b0d2e4", "i0e5f7a9c1d3", "a1c4e9d27b30"


def _file(rev: str) -> Path:
    return next(VERSIONS.glob(f"{rev}_*.py"))


def _lf(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")).hexdigest()


@pytest.fixture(scope="module")
def k2():
    spec = importlib.util.spec_from_file_location("mig_k2", _file(K2))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---- historical immutability ---------------------------------------------------------------------------------------------------------------------
def test_i0e5_and_j1f6_are_byte_identical_to_the_day5c_manifest_and_to_the_hashes_reported_in_day5l():
    assert _lf(_file(CORE)).startswith("38eda3941734") and _lf(_file(J1F6)).startswith("806eaebbe2c0")
    m = json.loads((ALEMBIC / "MIGRATION_MANIFEST_DAY5C_AI.json").read_text(encoding="utf-8"))
    assert {e["revision"]: e["sha256"] for e in m["migrations"]} == {CORE: _lf(_file(CORE)), J1F6: _lf(_file(J1F6))}


def test_historical_manifests_are_unchanged_by_day5m():
    # LF-canonical bytes: the manifests are stored with eol=lf (.gitattributes, hash_basis = lf-canonical-source-bytes). Master 4: the previous pin of the Day5 manifest was the RAW
    # CRLF bytes of one Windows working copy, so this test failed on every clean checkout of the committed LF blobs (proved on a clean export of the index).
    pins = {"MIGRATION_MANIFEST_DAY5C_AI.json": "dc85b72da26a", "MIGRATION_MANIFEST_DAY5C_AI.sha256": "8d9a4a793917", "MIGRATION_MANIFEST_DAY5_AI.json": "fcf01690cfd5",
            "MIGRATION_MANIFEST_DAY5_AI.sha256": "c7cf8ec05a73", "MIGRATION_MANIFEST_STAGE3_2.sha256": "b688e3c77f51", "MIGRATION_MANIFEST_STAGE3_3.sha256": "0ba3b8a6c460"}
    for name, prefix in pins.items():
        assert hashlib.sha256((ALEMBIC / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest().startswith(prefix), name


def test_a1c4_remains_the_only_crlf_migration_with_its_original_raw_bytes():
    raw = _file(REGISTRY).read_bytes()
    assert hashlib.sha256(raw).hexdigest().startswith("032fdfb6a342") and raw.count(b"\r\n") == 269
    others = [f.name for f in VERSIONS.glob("*.py") if f.name != _file(REGISTRY).name and b"\r" in f.read_bytes()]
    assert others == [], others


# ---- k2 structure --------------------------------------------------------------------------------------------------------------------------------
def test_k2_follows_j1f6_is_lf_and_carries_the_not_applied_warning(k2):
    assert k2.revision == K2 and k2.down_revision == J1F6
    raw = _file(K2).read_bytes()
    assert b"\r" not in raw and "NOT APPLIED" in raw.decode().upper()


def _calls(fn: ast.FunctionDef) -> list[str]:
    out = []
    for node in fn.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            out.append(ast.unparse(node.value))
        elif isinstance(node, ast.For):
            out.append("for:" + ast.unparse(node.iter))
    return out


def test_r07_precheck_is_the_first_statement_of_upgrade(k2):
    tree = ast.parse(_file(K2).read_text(encoding="utf-8"))
    up = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade")
    calls = _calls(up)
    assert calls[0].startswith("op.execute(R07_PRECHECK"), calls[0]
    assert "CREATE_TABLE" in calls[1] or "CREATE_TABLE" in " ".join(calls[:2])


def test_r07_precheck_is_read_only_and_names_the_offending_rows(k2):
    body = re.sub(r"--[^\n]*", "", k2.R07_PRECHECK)
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE)\b", body, re.I), "the precheck must not modify anything"
    for must in ("ai_check_passed_run", "RAISE EXCEPTION 'R-07 precheck failed", "never retires, re-labels, fills in or deletes", "r.id", "model_key"):
        assert must in k2.R07_PRECHECK, must
    for status in ("evaluation_passed", "approved", "active", "disabled", "archived", "rejected", "registered", "evaluating"):
        assert f"'{status}'" in k2.R07_PRECHECK, f"status {status} must be classified"


def test_downgrade_refuses_before_any_ddl_and_has_no_override_flag(k2):
    tree = ast.parse(_file(K2).read_text(encoding="utf-8"))
    down = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "downgrade")
    calls = _calls(down)
    assert calls[0].startswith("op.execute(f'LOCK TABLE") or calls[0].startswith('op.execute(f"LOCK TABLE'), calls[0]
    assert "DOWNGRADE_CHECK" in calls[1], "the refusal is the second statement, before every DROP"
    assert all("DROP" not in c for c in calls[:2])
    assert "REFUSING DOWNGRADE of k2g7b9d1e4f6" in k2.DOWNGRADE_CHECK and "override" not in k2.DOWNGRADE_CHECK.lower().replace("no override", "")


def test_upgrade_touches_no_existing_table_data_and_replaces_no_existing_function(k2):
    text = "\n".join([k2.CREATE_TABLE, k2.GUARD_FN, k2.CONSUME_FN, k2.FREEZE_FN, k2.PRIVILEGES])
    assert not re.search(r"\b(DELETE\s+FROM|TRUNCATE\s+TABLE|DROP\s+(TABLE|COLUMN|FUNCTION))\b", text, re.I)
    for existing in ("ai_model_versions_guard", "ai_check_passed_run", "ai_no_truncate_guard", "ai_append_only_guard"):
        assert f"CREATE OR REPLACE FUNCTION {existing}" not in text, f"{existing} must stay untouched"
    # the only UPDATE statements target the new table (consume function)
    assert set(re.findall(r"UPDATE\s+([\w.]+)", k2.CONSUME_FN)) == {"public.ai_bootstrap_authorizations"}


def test_consume_function_is_security_definer_with_a_pinned_search_path_and_checks_the_actor(k2):
    assert "SECURITY DEFINER SET search_path = pg_catalog, public" in k2.CONSUME_FN
    for must in ("app.actor_id", "NEW.registered_by IS DISTINCT FROM actor", "u.role::text = 'admin' AND u.is_active", "FOR UPDATE", "model_key = k", "artifact_ref = NEW.artifact_ref"):
        assert must in k2.CONSUME_FN, must
    assert "public.users" in k2.CONSUME_FN and "public.ai_models" in k2.CONSUME_FN, "every object reference inside the SECURITY DEFINER function is schema-qualified"


def test_privileges_block_never_gives_the_application_role_write_access_to_the_authorization_table(k2):
    p = k2.PRIVILEGES
    assert "GRANT SELECT ON ai_bootstrap_authorizations TO tl_app" in p
    assert not re.search(r"GRANT[^;']*\b(INSERT|UPDATE|DELETE|TRUNCATE|ALL)\b[^;']*TO\s+tl_app", p, re.I)
    assert "GRANT SELECT, INSERT ON ai_bootstrap_authorizations TO tl_bootstrap_authorizer" in p
    assert "GRANT UPDATE (revoked_at, revoked_by) ON ai_bootstrap_authorizations TO tl_bootstrap_revoker" in p
    assert "REVOKE ALL ON ai_bootstrap_authorizations FROM PUBLIC" in p


def test_freeze_trigger_covers_evaluation_status_evidence_lineage_origin_baseline_flag_and_evaluation_statuses(k2):
    f = k2.FREEZE_FN
    for must in ("evaluation_status::text <> 'not_evaluated'", "passed_run_id IS NOT NULL", "training_run_ref IS NOT NULL", "dataset_version_ref IS NOT NULL", "NOT NEW.is_baseline",
                 "origin::text <> 'external_pull'", "'registered', 'evaluating', 'evaluation_passed'"):
        assert must in f, must


# ---- manifests -----------------------------------------------------------------------------------------------------------------------------------
def test_day5m_base18_manifest_matches_the_live_files_and_keeps_the_history(k2):
    m = json.loads((ALEMBIC / "MIGRATION_MANIFEST_DAY5M_BASE18.json").read_text(encoding="utf-8"))
    assert m["manifest_format_version"] == 2 and m["hash_basis"] == "lf-canonical-source-bytes" and m["signature"]["status"] == "UNSIGNED"
    revs = [e["revision"] for e in m["migrations"]]
    assert len(revs) == 18 and revs[0] == "68a98e8f3d24" and revs[-1] == "h9d4f6b8c3e5a" and CORE not in revs and J1F6 not in revs and K2 not in revs
    prev = None
    for e in m["migrations"]:
        assert e["down_revision"] == prev
        assert _lf(ALEMBIC / e["filename"]) == e["sha256"], e["revision"]
        assert e["baseline_sources"], f"{e['revision']}: the baseline source must be named"
        prev = e["revision"]
    a1c4 = next(e for e in m["migrations"] if e["revision"] == REGISTRY)
    assert a1c4["line_endings"] == "CRLF" and a1c4["raw_sha256"].startswith("032fdfb6a342") and a1c4["sha256"].startswith("3091dc70ca44")
    plain = (ALEMBIC / "MIGRATION_MANIFEST_DAY5M_BASE18.sha256").read_text(encoding="utf-8").splitlines()
    assert len([ln for ln in plain if ln and not ln.startswith("#")]) == 18


def test_day5m_ai_manifest_pins_k2():
    p = ALEMBIC / "MIGRATION_MANIFEST_DAY5M_AI.json"
    if not p.exists():
        pytest.skip("manifest for k2 not generated yet")
    m = json.loads(p.read_text(encoding="utf-8"))
    assert [e["revision"] for e in m["migrations"]] == [K2] and m["migrations"][0]["down_revision"] == J1F6
    assert _lf(_file(K2)) == m["migrations"][0]["sha256"]


def test_gitattributes_keeps_a1c4_bytes_and_the_rest_lf():
    ga = ALEMBIC.parents[1] / ".gitattributes"
    if not ga.exists():  # not mounted into every test container
        pytest.skip("repository root not mounted")
    lines = [ln.split("#")[0].rstrip() for ln in ga.read_text(encoding="utf-8").splitlines()]
    lines = [ln for ln in lines if ln.strip()]
    i_rule = next(i for i, ln in enumerate(lines) if ln.startswith("backend/alembic/versions/*.py"))
    i_exc = next(i for i, ln in enumerate(lines) if "a1c4e9d27b30_add_model_registry.py" in ln)
    assert i_exc > i_rule and lines[i_exc].split()[1:] == ["-text"], "the exception must come AFTER the generic rule (the last matching line wins)"
