"""Final integration migration r9n4j6l8g0i2 (no database): additive only, a strict guard derivation, and the exact set of objects it creates / drops."""
import difflib
import importlib.util
import re
from pathlib import Path

import pytest

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
FILE = VERSIONS / "r9n4j6l8g0i2_student_participation_and_submission_audit.py"


@pytest.fixture(scope="module")
def mig():
    spec = importlib.util.spec_from_file_location("r9_under_test", FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_it_follows_the_consent_migration_and_is_lf_text() -> None:
    src = FILE.read_bytes()
    assert b"\r\n" not in src
    assert re.search(r'^revision: str = "r9n4j6l8g0i2"', src.decode(), re.M) and re.search(r'^down_revision: Union\[str, None\] = "q8m3i5k7f9h1"', src.decode(), re.M)


def test_it_only_adds_objects_and_never_drops_or_deletes_existing_data(mig) -> None:
    sql = "\n".join(mig.TABLES + mig.FUNCS + mig.TRIGGERS).upper()
    assert "DROP " not in sql and "DELETE FROM" not in sql and "TRUNCATE" not in sql and "ALTER TABLE" not in sql
    assert sql.count("CREATE TABLE") == 2 and "TRAINING_PARTICIPATION" in sql and "TRAINING_SUBMISSION_EVENTS" in sql
    assert "SECURITY DEFINER" not in sql                                    # script 40 pins exactly three SECURITY DEFINER functions: this migration adds none


def test_the_sample_guard_only_adds_the_teacher_rejection(mig) -> None:
    q = mig._q8m3()._sample_guard()
    new = mig._sample_guard()
    removed = {l[1:].strip() for l in difflib.unified_diff(q.splitlines(), new.splitlines(), lineterm="", n=0) if l.startswith("-") and not l.startswith("---") and l[1:].strip()}
    assert removed == {"(OLD.status = 'pending_teacher_review' AND NEW.status IN ('pending_admin', 'withdrawn', 'audio_deleted'))"}     # the one line that gains 'rejected'
    assert "'pending_admin', 'rejected', 'withdrawn', 'audio_deleted'" in new and "a teacher rejection requires a teacher rejection review row with a reason" in new


def test_a_fragment_that_does_not_match_exactly_once_aborts(mig) -> None:
    with pytest.raises(RuntimeError):
        mig._sub("abc", "xyz", "q")
    with pytest.raises(RuntimeError):
        mig._sub("abab", "ab", "q")


def test_the_participation_guard_and_effectiveness_rules_are_in_the_sql(mig) -> None:
    guard = next(f for f in mig.FUNCS if "FUNCTION training_participation_guard" in f)
    pos = [guard.index(k) for k in ("participation belongs to a student account", "only a granted participation can be withdrawn", "a granted participation is ended by a withdrawal",
                                    "currently approved student policy version", "hash does not match", "not verified as an adult")]
    assert pos == sorted(pos)                                              # withdrawal / decline are decided BEFORE the policy / adult rules, so the owner can always leave
    eff = next(f for f in mig.FUNCS if "FUNCTION training_participation_effective" in f)
    assert "training_adult_attestations" in eff and "p.text_sha256 = l.policy_text_sha256" in eff and "'granted'" in eff


def test_the_downgrade_refuses_while_evidence_exists_and_restores_the_previous_guard() -> None:
    src = FILE.read_text(encoding="utf-8").split("def downgrade", 1)[1]
    assert "REFUSING DOWNGRADE" in src and "_q8m3()._sample_guard()" in src and src.index("REFUSING DOWNGRADE") < src.index("DROP TABLE")


def test_d2_the_capture_time_stub_returns_null_and_the_consent_guard_fails_closed_on_it(mig) -> None:
    """Owner decision D2: no trusted capture time exists, so the stub is NULL and a student consent without one is refused; the submission time is no longer used."""
    stub = next(f for f in mig.FUNCS if "FUNCTION training_student_capture_time" in f)
    assert "SELECT NULL::timestamptz" in stub and "submitted_at" not in stub and "SECURITY DEFINER" not in stub
    q = mig._q8m3()
    old = next(f for f in q.FUNCS if "FUNCTION training_consents_guard" in f)
    new = mig._consents_guard()
    assert "IF sub_at < pol.approved_at THEN" in old and "IF sub_at < pol.approved_at THEN" not in new
    assert "cap := training_student_capture_time(NEW.source_record_id);" in new and "IF cap IS NULL THEN" in new and "no trusted capture timestamp" in new and "IF cap < pol.approved_at THEN" in new
    assert new.index("IF cap IS NULL THEN") < new.index("IF cap < pol.approved_at THEN") < new.index("training_adult_attestations")
    removed = {l[1:].strip() for l in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0) if l.startswith("-") and not l.startswith("---") and l[1:].strip()}
    assert removed == {"sub_user uuid; sub_at timestamptz; att varchar; latest training_consent_status;", "IF sub_at < pol.approved_at THEN"}      # nothing else of the guard changed
    # the owner's withdrawal / decline still happen before any policy or time rule
    assert new.index("IF NEW.status = 'withdrawn' THEN") < new.index("IF cap IS NULL THEN") and new.index("IF NEW.status = 'declined' THEN") < new.index("IF cap IS NULL THEN")
    up = FILE.read_text(encoding="utf-8")
    assert "op.execute(_consents_guard())" in up and 'next(f for f in _q8m3().FUNCS if "FUNCTION training_consents_guard" in f)' in up.split("def downgrade", 1)[1]
    assert "training_student_capture_time(uuid)" in up.split("def downgrade", 1)[1]
