"""Static checks for migration m4i9e1g3b5d7 (student-controlled shares; design only, NOT applied anywhere). No database is touched."""
import importlib.util
import re
from pathlib import Path

import pytest

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
M4, L3 = "m4i9e1g3b5d7", "l3h8d0f2a4c6"


@pytest.fixture(scope="module")
def mig():
    f = next(VERSIONS.glob(f"{M4}_*.py"))
    spec = importlib.util.spec_from_file_location("mig_m4", f)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_parent_is_l3_and_revision_ids_match(mig):
    assert mig.revision == M4 and mig.down_revision == L3


def test_every_share_needs_an_expiry_and_cannot_target_oneself(mig):
    t = mig.CREATE_TABLE
    assert "expires_at timestamptz NOT NULL" in t and "expires_at > created_at" in t and "student_id <> teacher_id" in t
    assert "ON DELETE RESTRICT" in t and "CASCADE" not in t


def test_one_open_share_per_submission_and_teacher(mig):
    assert any("UNIQUE INDEX" in i and "(submission_id, teacher_id) WHERE revoked_at IS NULL" in i for i in mig.INDEXES)


def test_guard_enforces_owner_free_topic_active_teacher_immutability_and_no_delete(mig):
    g = mig.GUARD_FN
    for needle in ("only the owner of the submission can share it", "course-bound submissions are not shared", "must be an active teacher",
                   "never deleted", "immutable", "a revoked share stays revoked"):
        assert needle in g
    assert "BEFORE INSERT OR UPDATE OR DELETE" in mig.TRIGGER


def test_downgrade_refuses_while_history_exists_and_runs_before_any_ddl():
    src = next(VERSIONS.glob(f"{M4}_*.py")).read_text(encoding="utf-8")
    down = src[src.index("def downgrade"):]
    assert down.index("DOWNGRADE_CHECK") < down.index("DROP TRIGGER") < down.index("DROP TABLE")
    assert re.search(r"holds share/consent history", src)
