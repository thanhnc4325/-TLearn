"""Static checks of the SQL adapters (no database): every column they use must exist in i0e5 or be added by migration l3h8d0f2a4c6."""
import importlib.util
import re

import pytest
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
from app.services.speaking import execution_adapters as ad  # noqa: E402


def _mod(rev):
    f = next(VERSIONS.glob(f"{rev}_*.py"))
    spec = importlib.util.spec_from_file_location("m_" + rev, f)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return f, m


def _known_columns():
    f0, _ = _mod("i0e5f7a9c1d3")
    block = f0.read_text(encoding="utf-8")
    block = block[block.index('"speaking_evaluation_runs",\n        sa.Column("id"'):]
    block = block[: block.index("op.create_index")]
    cols = set(re.findall(r'sa\.Column\("(\w+)"', block))
    _, m = _mod("l3h8d0f2a4c6")
    cols |= set(re.findall(r"ADD COLUMN (\w+)", "\n".join(m.ADD_COLUMNS)))
    return cols


def test_run_store_statements_only_use_known_columns():
    known = _known_columns()
    assert {"submission_id", "run_kind", "correlation_id", "evaluation", "quota_charged", "quota_refunded", "actual_model_digest"} <= known
    ins = re.search(r"\(([^)]*)\) values", ad.INSERT_RUN).group(1)
    used = {c.strip() for c in ins.split(",")}
    used |= set(re.findall(r"(\w+) = ", ad.COMPLETE_RUN)) | set(re.findall(r"(\w+) = ", ad.FAIL_RUN))
    used -= {"id"}
    assert used <= known, used - known


def test_creation_and_completion_together_satisfy_the_completed_audit_check_and_the_freeze_guard():
    # the DB guard FREEZES the serving decision from INSERT, so these must be written at creation (found by the real-PostgreSQL run)
    for frozen in ("prompt_profile", "prompt_hash", "schema_hash", "serving_contract_hash", "model_option_id", "requested_model_version_id", "run_kind", "correlation_id"):
        assert frozen in ad.INSERT_RUN and f"{frozen} =" not in ad.COMPLETE_RUN, frozen
    # and completion must provide what the completed-audit check still needs
    for must in ("actual_model_ref", "completed_at", "status = 'completed'", "evaluation", "actual_model_digest"):
        assert must in ad.COMPLETE_RUN, must


def test_adapters_never_write_submissions_grades_or_progress():
    import inspect
    src = inspect.getsource(ad)
    for table in ("speaking_submissions", "submission_results", "progress", "enrollments set", "update users"):
        assert not re.search(rf"(update|insert into|delete from)\s+{table}", src, re.I)
    # Round 10: the append-only attempt audit (speaking_evaluation_attempts) is the ONLY other table the adapters may write; never submissions, grades, progress or users.
    assert set(re.findall(r"(?:insert into|update)\s+(\w+)", src, re.I)) == {"speaking_evaluation_runs", "speaking_evaluation_attempts"}


def test_relationship_queries_are_read_only_selects():
    import inspect
    src = inspect.getsource(ad.SqlRelationships)
    assert re.findall(r'text\(\s*"(\w+)', src) == ["select", "select", "select", "select"]


def test_unique_index_violations_on_create_are_mapped_to_run_conflicts():
    import asyncio
    from types import SimpleNamespace
    from sqlalchemy.exc import IntegrityError
    from app.services.speaking.scoring_execution import RunConflict

    class Db:
        def __init__(self, idx):
            self.idx, self.rolled = idx, 0

        async def execute(self, *a, **k):
            raise IntegrityError("stmt", {}, Exception(f'duplicate key value violates unique constraint "{self.idx}"'))

        async def rollback(self):
            self.rolled += 1

        async def commit(self):
            raise AssertionError("must not commit a failed insert")

    req = SimpleNamespace(submission_id="s", actor_id="a", kind=SimpleNamespace(value="teacher_rescore"))
    chosen = SimpleNamespace(version_id=None, option_id=None)
    for idx, expected in (("uq_speaking_evaluation_runs_inflight_rescore", "rescore_in_progress"), ("uq_speaking_evaluation_runs_live_primary", "primary_run_exists")):
        db = Db(idx)
        store = ad.SqlRunStore(db, prompt_identity={"profile": "p", "prompt_hash": "h", "schema_hash": "s"}, new_run_id=lambda: "00000000-0000-0000-0000-000000000001")
        with pytest.raises(RunConflict) as e:
            asyncio.run(store.create(req, chosen, "cid", True))
        assert e.value.code == expected and db.rolled == 1
