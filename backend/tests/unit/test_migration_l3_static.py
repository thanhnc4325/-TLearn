"""Static checks for migration l3h8d0f2a4c6 (design only, NOT applied anywhere). No database is touched: the file is parsed and its SQL text inspected."""
import ast
import hashlib
import importlib.util
import re
from pathlib import Path

import pytest

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
L3, K2, J1, I0 = "l3h8d0f2a4c6", "k2g7b9d1e4f6", "j1f6a8b0d2e4", "i0e5f7a9c1d3"


def _file(rev: str) -> Path:
    return next(VERSIONS.glob(f"{rev}_*.py"))


@pytest.fixture(scope="module")
def mig():
    spec = importlib.util.spec_from_file_location("mig_l3", _file(L3))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_parent_is_k2_and_historical_files_are_unchanged():
    m = re.search(r'^down_revision[^=]*=\s*"([^"]+)"', _file(L3).read_text(encoding="utf-8"), re.M)
    assert m.group(1) == K2
    lf = lambda p: hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    assert lf(_file(I0)).startswith("38eda3941734") and lf(_file(J1)).startswith("806eaebbe2c0") and lf(_file(K2)).startswith("f2e68d63de24")


def test_header_states_not_applied_and_file_is_lf():
    raw = _file(L3).read_bytes()
    assert b"\r" not in raw and "NOT APPLIED" in raw.decode().upper()


def test_original_guard_embedded_for_downgrade_is_byte_identical_to_i0e5():
    src = _file(I0).read_text(encoding="utf-8")
    i = src.index("CREATE OR REPLACE FUNCTION speaking_evaluation_runs_guard()")
    original = src[i: src.index("$$ LANGUAGE plpgsql;", i) + len("$$ LANGUAGE plpgsql;")]
    import importlib
    m = importlib.util.module_from_spec(importlib.util.spec_from_file_location("x", _file(L3)))
    m.__spec__.loader.exec_module(m)
    assert m.ORIGINAL_GUARD_FN.strip() == original.strip()


def test_upgrade_is_additive_and_touches_only_the_runs_table(mig):
    sql = "\n".join(mig.ADD_COLUMNS + mig.CONSTRAINTS + mig.INDEXES_UP + [mig.IDENTITY_FN, mig.NEW_GUARD_FN])
    assert not re.search(r"\b(DELETE\s+FROM|TRUNCATE|DROP\s+(TABLE|COLUMN)|UPDATE\s+\w+\s+SET)\b", sql, re.I), "no data statement, no table/column drop in upgrade"
    assert set(re.findall(r"ALTER TABLE (\w+)", sql)) == {"speaking_evaluation_runs"}
    # the only DROP in upgrade is the superseded one-live-run index
    assert re.findall(r"DROP\s+\w+\s+(\w+)", sql, re.I) == ["uq_speaking_evaluation_runs_live_submission"]


def test_run_kinds_cover_student_original_teacher_self_and_teacher_rescore(mig):
    check = next(c for c in mig.CONSTRAINTS if "run_kind IN" in c)
    assert all(k in check for k in ("'original'", "'teacher_self'", "'teacher_rescore'"))
    assert "run_kind varchar(24) NOT NULL DEFAULT 'original'" in mig.ADD_COLUMNS[0]


def test_rescore_can_have_many_completed_rows_but_primary_runs_stay_unique(mig):
    ix = "\n".join(mig.INDEXES_UP)
    assert "uq_speaking_evaluation_runs_live_primary ON speaking_evaluation_runs (submission_id) WHERE status IN ('in_progress','completed') AND run_kind IN ('original','teacher_self')" in ix
    assert "uq_speaking_evaluation_runs_inflight_rescore" in ix and "run_kind = 'teacher_rescore' AND status = 'in_progress'" in ix
    assert "uq_speaking_evaluation_runs_correlation ON speaking_evaluation_runs (correlation_id)" in ix
    assert "teacher_rescore" not in re.search(r"live_primary[^\n]*", ix).group(0)


def test_identity_guard_separates_owner_and_initiator(mig):
    fn = mig.IDENTITY_FN
    for must in ("must belong to the submission owner", "someone other than the submission owner", "active teacher or admin", "'student'", "'teacher'", "public.users", "public.speaking_submissions"):
        assert must in fn, must
    assert "BEFORE INSERT" in "CREATE TRIGGER x BEFORE INSERT" and "SECURITY DEFINER" not in fn, "runs with the caller's privileges (tl_app needs SELECT on both tables, which it has)"


def test_new_guard_freezes_identity_columns_and_keeps_every_i0e5_rule(mig):
    g = mig.NEW_GUARD_FN
    for must in ("run_kind IS DISTINCT FROM OLD.run_kind", "correlation_id IS DISTINCT FROM OLD.correlation_id", "serving_contract_hash IS DISTINCT FROM OLD.serving_contract_hash",
                 "OLD.status IN ('completed','failed')", "cannot be deleted", "OLD.evaluation IS NOT NULL AND NEW.evaluation IS DISTINCT FROM OLD.evaluation",
                 "NEW.model_option_id IS DISTINCT FROM OLD.model_option_id", "NEW.prompt_hash IS DISTINCT FROM OLD.prompt_hash", "OLD.fallback_used AND NOT NEW.fallback_used"):
        assert must in g, must


def test_downgrade_locks_then_refuses_before_any_ddl_and_restores_original(mig):
    tree = ast.parse(_file(L3).read_text(encoding="utf-8"))
    down = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "downgrade")
    calls = [ast.unparse(n.value) for n in down.body if isinstance(n, ast.Expr)]
    assert calls[0].startswith("op.execute(f'LOCK TABLE") or calls[0].startswith('op.execute(f"LOCK TABLE')
    assert "DOWNGRADE_CHECK" in calls[1] and "ORIGINAL_GUARD_FN" in calls[2]
    assert "REFUSING DOWNGRADE of l3h8d0f2a4c6" in mig.DOWNGRADE_CHECK and "override" not in mig.DOWNGRADE_CHECK.lower()
    assert all(c in mig.DOWNGRADE_CHECK for c in ("run_kind <> 'original'", "evaluation IS NOT NULL", "quota_charged"))


def test_every_column_added_is_dropped_by_downgrade():
    text = _file(L3).read_text(encoding="utf-8")
    added = re.findall(r"ALTER TABLE \{T\} ADD COLUMN (\w+)", text)
    dropped = re.search(r'for col in \(([^)]*)\)', text).group(1)
    assert sorted(added) == sorted(re.findall(r'"(\w+)"', dropped))
