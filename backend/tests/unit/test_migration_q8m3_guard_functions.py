"""Master 4.2 final review P5: the migration derives its guard functions from the ORIGINAL ones (`b3e8c1f45d92`) by text substitution.
A substitution that silently matches nothing, or a replacement that drops an old condition, would weaken a guard without anybody noticing.
These tests (no database) prove that: the dependency file exists and imports, every fragment matches EXACTLY once, and the ONLY lines removed from the
old functions are the ones the owner decisions intentionally changed."""

import difflib
import importlib.util
from pathlib import Path

import pytest

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
OLD_FILE = VERSIONS / "b3e8c1f45d92_add_training_data_core.py"
NEW_FILE = VERSIONS / "q8m3i5k7f9h1_training_consent_policy_governance.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def mig():
    return _load(NEW_FILE, "q8m3_under_test")


def _removed(old: str, new: str) -> set[str]:
    return {line[1:].strip() for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0)
            if line.startswith("-") and not line.startswith("---") and line[1:].strip()}


def test_the_dependency_file_exists_and_every_guard_function_imports(mig) -> None:
    assert OLD_FILE.is_file()
    for attr in ("SAMPLE_GUARD_FN", "MEMBER_GUARD_FN", "VERSION_GUARD_FN"):
        fn = mig._old_function(OLD_FILE.name, attr)
        assert fn.strip().upper().startswith("CREATE OR REPLACE FUNCTION"), attr


def test_a_fragment_that_does_not_match_exactly_once_aborts_instead_of_silently_doing_nothing(mig) -> None:
    with pytest.raises(RuntimeError):
        mig._sub("abc", "xyz", "q")
    with pytest.raises(RuntimeError):
        mig._sub("abab", "ab", "q")
    assert mig._sub("abc", "b", "q") == "aqc"


def test_the_sample_guard_only_removes_the_lines_the_decisions_changed(mig) -> None:
    old = mig._old_function(OLD_FILE.name, "SAMPLE_GUARD_FN")
    new = mig._sample_guard()
    assert _removed(old, new) == {
        "IF consent_status IS DISTINCT FROM 'granted' THEN",
        "(OLD.status = 'pending_teacher_review' AND NEW.status IN ('pending_admin', 'withdrawn'))",
        "OR (OLD.status = 'pending_admin' AND NEW.status IN ('approved', 'rejected', 'needs_correction', 'withdrawn'))",
        "OR (OLD.status = 'needs_correction' AND NEW.status IN ('pending_teacher_review', 'withdrawn'))",
        "OR (OLD.status = 'approved' AND NEW.status = 'withdrawn')",
    }
    # every new control is present
    for needle in ("training_student_consent_effective(NEW.source_record_id)", "training_staff_consent_effective(NEW.owner_user_id)", "'audio_deleted'"):
        assert needle in new, needle
    assert "created_at" not in new.split("training_staff_consent_effective(NEW.owner_user_id)", 1)[1].split("RETURN NEW", 1)[0]   # the sample time is NOT the D9 reference


def test_the_member_guard_only_removes_the_one_consent_line(mig) -> None:
    old = mig._old_function(OLD_FILE.name, "MEMBER_GUARD_FN")
    new = mig._member_guard()
    assert _removed(old, new) == {"IF consent_status IS DISTINCT FROM 'granted' THEN"}
    for needle in ("training_student_consent_effective(smp.source_record_id)", "training_staff_consent_effective(smp.owner_user_id)",
                   "training_staff_recording_effective(smp.owner_user_id, training_teacher_capture_time(smp.id))"):
        assert needle in new, needle


def test_the_version_guard_keeps_every_old_condition(mig) -> None:
    old = mig._old_function(OLD_FILE.name, "VERSION_GUARD_FN")
    assert _removed(old, mig.VERSION_GUARD_FN.strip()) == set()
    assert "training_staff_recording_effective(s.owner_user_id, training_teacher_capture_time(s.id))" in mig.VERSION_GUARD_FN


def test_d9_for_teacher_recordings_is_blocked_no_registration_sample_or_consent_time_is_used(mig) -> None:
    """Owner decision 2026-11-15: the registration/upload time is NOT accepted as the capture time. The capture-time function is a stub returning NULL (fail closed) and NO guard in the
    migration reads teacher_training_recordings or a created_at column to decide D9."""
    src = NEW_FILE.read_text(encoding="utf-8")
    stub = next(f for f in mig.FUNCS if "FUNCTION training_teacher_capture_time" in f)
    assert "SELECT NULL::timestamptz" in stub
    rec = next(f for f in mig.FUNCS if "FUNCTION training_staff_recording_effective" in f)
    assert "COALESCE(captured_at >=" in rec and "created_at" not in rec            # NULL capture time -> false
    assert "teacher_training_recordings" not in src.split("def upgrade", 1)[0].split("FUNCS = [", 1)[1]
    for guard in (mig._sample_guard(), mig._member_guard(), mig.VERSION_GUARD_FN):
        assert "teacher_training_recordings" not in guard
    assert "created_at" not in mig._member_guard().split("smp.source_type = 'teacher'", 1)[1].split("RETURN NEW", 1)[0]
    assert not hasattr(mig, "_recording_guard")                                       # the recording-row guard is no longer replaced


def test_adult_eligibility_is_rechecked_in_both_effectiveness_functions(mig) -> None:
    stu = next(f for f in mig.FUNCS if "FUNCTION training_student_consent_effective" in f)
    stf = next(f for f in mig.FUNCS if "FUNCTION training_staff_consent_effective" in f)
    for fn in (stu, stf):
        assert "training_adult_attestations" in fn and "ORDER BY a.seq DESC LIMIT 1" in fn and ") = 'adult'" in fn
    assert "a.user_id = l.user_id" in stu and "a.user_id = uid" in stf


def test_the_consent_guard_checks_type_existence_and_ownership_before_any_status(mig) -> None:
    fn = next(f for f in mig.FUNCS if "FUNCTION training_consents_guard" in f)
    pos = {k: fn.index(k) for k in ("unsupported consent source type", "the recording does not exist", "only the owner of the recording",
                                    "IF NEW.status = 'withdrawn'", "IF NEW.status = 'declined'", "currently approved student policy version")}
    assert pos["unsupported consent source type"] < pos["the recording does not exist"] < pos["only the owner of the recording"] < pos["IF NEW.status = 'withdrawn'"]
    assert pos["IF NEW.status = 'withdrawn'"] < pos["IF NEW.status = 'declined'"] < pos["currently approved student policy version"]


def test_the_downgrade_drops_every_function_the_upgrade_creates(mig) -> None:
    src = NEW_FILE.read_text(encoding="utf-8")
    created = [f.split("FUNCTION ", 1)[1].split("(", 1)[0] for f in mig.FUNCS]
    for name in created:
        assert name + "(" in src.split("def downgrade", 1)[1], f"downgrade does not drop {name}"
