"""Consent & labeling workflow (2026-12-14): pure / static checks (no database).

  * the shared state vocabulary (NOT_DECIDED / GRANTED / DECLINED / WITHDRAWN / RECONSENT_REQUIRED) and the management actions
  * the eligibility reason codes: every automatic-submission reason maps to exactly one owner-directive code, every code has a category
  * the migration m3d6f8h0j2l4 is additive, chained on the DEV head and refuses a lossy downgrade
  * the new routes exist and are role-protected (Admin / Teacher), and the Student routes accept the new entry source
"""
import ast
import re
from pathlib import Path

import pytest

from app.services.training_data import consent_states as cst
from app.services.training_data import labeling_eligibility as le

APP = Path(__file__).resolve().parents[2] / "app"
ALEMBIC = Path(__file__).resolve().parents[2] / "alembic" / "versions"
V, SHA, SHA2 = "2026-12-v3", "a" * 64, "b" * 64


# ---------------------------------------------------------------- states
@pytest.mark.parametrize(("latest", "ver", "sha", "cur", "cur_sha", "expected"), [
    (None, None, None, V, SHA, cst.NOT_DECIDED),
    (None, None, None, None, None, cst.NOT_DECIDED),
    ("granted", V, SHA, V, SHA, cst.GRANTED),
    ("GRANTED", V, SHA.upper(), V, SHA, cst.GRANTED),
    ("granted", V, SHA, None, None, cst.GRANTED),                  # policy revoked: nothing newer to re-consent to (effectiveness is separate)
    ("granted", "old", SHA, V, SHA, cst.RECONSENT_REQUIRED),       # a new version was approved
    ("granted", V, SHA2, V, SHA, cst.RECONSENT_REQUIRED),          # same version label, different text
    ("declined", "old", SHA, V, SHA, cst.DECLINED),                # a "no" is never turned into a question again automatically
    ("withdrawn", V, SHA, V, SHA, cst.WITHDRAWN),
])
def test_state_derivation(latest, ver, sha, cur, cur_sha, expected) -> None:
    assert cst.derive(latest, ver, sha, cur, cur_sha) == expected


def test_unknown_status_is_refused() -> None:
    with pytest.raises(ValueError):
        cst.derive("maybe", V, SHA, V, SHA)


def test_actions_join_needs_an_open_programme_but_withdrawal_never_does() -> None:
    for st in cst.STATES:
        closed = cst.actions(st, program_open=False)
        assert closed["can_join"] is False and closed["can_decline"] is False and closed["can_view_text"] is True
        assert closed["can_withdraw"] is (st in (cst.GRANTED, cst.RECONSENT_REQUIRED))
    assert cst.actions(cst.NOT_DECIDED, program_open=True) == {"can_join": True, "can_decline": True, "can_withdraw": False, "can_view_text": True}
    assert cst.actions(cst.GRANTED, program_open=True)["can_join"] is False
    assert cst.actions(cst.DECLINED, program_open=True)["can_join"] is True and cst.actions(cst.DECLINED, program_open=True)["can_decline"] is False
    assert cst.actions(cst.WITHDRAWN, program_open=True)["can_join"] is True
    with pytest.raises(ValueError):
        cst.actions("X", program_open=True)


def test_source_normalisation_accepts_the_directive_name() -> None:
    assert cst.normalize_source("STUDENT_SPEAKING_ENTRY") == cst.STUDENT_SPEAKING_ENTRY == "student_speaking_entry"
    assert len(cst.STUDENT_SPEAKING_ENTRY) <= 32 and cst.normalize_source(None) is None


# ---------------------------------------------------------------- reason codes
DIRECTIVE_CODES = ("STUDENT_AI_TRAINING_CONSENT_MISSING", "STUDENT_AI_TRAINING_CONSENT_DECLINED", "STUDENT_CONSENT_WITHDRAWN", "CONSENT_VERSION_NOT_ACCEPTED",
                   "SUBMISSION_NOT_COMPLETED", "AUDIO_UNAVAILABLE", "LEGACY_SCORING_NOT_ELIGIBLE", "DUPLICATE_SUBMISSION", "RETENTION_POLICY_BLOCKED")


def test_every_directive_code_exists_with_a_category() -> None:
    for c in DIRECTIVE_CODES:
        assert c in le.CATEGORY
    assert set(le.CATEGORY.values()) == {"student", "submission", "governance", "system"}
    assert set(le.SYSTEM_ONLY) == {c for c, k in le.CATEGORY.items() if k == "system"}


def _auto_reasons() -> set[str]:
    """Every reason string the automatic submission can return or record, read from its source (so a new one cannot be added silently)."""
    src = (APP / "services" / "training_data" / "auto_submission_service.py").read_text(encoding="utf-8")
    found = set(re.findall(r'_exclude\(db, submission_id, user\.id, "([a-z_]+)"\)', src))
    found |= set(re.findall(r'"reason": "([a-z_]+)"', src))
    return found


def test_every_automatic_submission_reason_maps_to_one_code() -> None:
    reasons = _auto_reasons()
    assert len(reasons) >= 15
    missing = reasons - set(le.AUTO_REASON_TO_CODE)
    assert not missing, f"unmapped automatic-submission reasons: {missing}"
    assert set(le.AUTO_REASON_TO_CODE.values()) <= set(le.CATEGORY)


def test_result_shape_and_the_automatic_only_flag() -> None:
    r = le._result("00000000-0000-0000-0000-000000000001", ["AUTO_SUBMISSION_DISABLED", "STANDING_PARTICIPATION_NOT_PERMITTED"], facts={})
    assert r["eligible"] is False and r["blocks_only_automatic_path"] is True and r["already_candidate"] is False
    r = le._result("x", ["DUPLICATE_SUBMISSION"], facts={})
    assert r["already_candidate"] is True and r["eligible"] is False and r["blocks_only_automatic_path"] is False
    r = le._result("x", ["POLICY_NOT_APPROVED", "AUTO_SUBMISSION_DISABLED", "POLICY_NOT_APPROVED"], facts={})
    assert [x["code"] for x in r["reasons"]] == ["POLICY_NOT_APPROVED", "AUTO_SUBMISSION_DISABLED"] and r["blocks_only_automatic_path"] is False
    assert le._result("x", [], facts={})["eligible"] is True


def test_eligibility_module_never_writes() -> None:
    code = _code_only((APP / "services" / "training_data" / "labeling_eligibility.py").read_text(encoding="utf-8")).lower()
    for forbidden in ("db.add(", "db.commit(", "db.delete(", ".flush(", "insert into", "update ", "delete from", "read_bytes(", "record_consent(", "create_sample("):
        assert forbidden not in code, forbidden
    for f in ("consent_overview.py", "teacher_queue.py", "consent_states.py"):
        s = (APP / "services" / "training_data" / f).read_text(encoding="utf-8")
        assert "db.add(" not in s and "db.commit(" not in s and "db.delete(" not in s, f


def _code_only(src: str) -> str:
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)) and ast.get_docstring(node):
            node.body = node.body[1:]
    return ast.unparse(tree)


# ---------------------------------------------------------------- migration
def _mig() -> str:
    return (ALEMBIC / "m3d6f8h0j2l4_consent_entry_source.py").read_text(encoding="utf-8")


def test_migration_is_chained_on_the_dev_head_and_additive() -> None:
    src = _mig()
    assert 'revision: str = "m3d6f8h0j2l4"' in src and 'down_revision: Union[str, None] = "k9h4f6a8c0d2"' in src
    up = src.split("def upgrade")[1].split("def downgrade")[0]
    assert "student_speaking_entry" in up and "'first_login', 'settings'" in up and "varchar(32)" in up
    for bad in ("DROP TABLE", "DELETE", "TRUNCATE", "UPDATE ", "DROP TRIGGER", "DROP FUNCTION"):
        assert bad not in up.upper().replace("DROP CONSTRAINT", ""), bad
    down = src.split("def downgrade")[1]
    assert "REFUSING DOWNGRADE" in down and "student_speaking_entry" in down


def test_only_one_head() -> None:
    revs, downs = set(), set()
    for f in ALEMBIC.glob("*.py"):
        s = f.read_text(encoding="utf-8")
        r = re.search(r'^revision(?:: str)? = "([0-9a-z]+)"', s, re.M)
        d = re.search(r'^down_revision(?:: [^=]+)? = "([0-9a-z]+)"', s, re.M)
        if r:
            revs.add(r.group(1))
        if d:
            downs.add(d.group(1))
    assert revs - downs == {"o5f8h0j2l4n6"}  # 2026-12-16: the unified Speaking review follows n4e7g9i1k3m5, which follows m3d6f8h0j2l4


def test_model_and_schema_accept_the_longer_source() -> None:
    from app.models.training_governance import TrainingParticipation
    from app.schemas.training_data import ParticipationDeclineRequest, ParticipationRequest

    assert TrainingParticipation.__table__.c.source.type.length == 32
    assert ParticipationDeclineRequest(source="STUDENT_SPEAKING_ENTRY").source == "STUDENT_SPEAKING_ENTRY"
    assert ParticipationRequest(acknowledged=True, policy_version="v", policy_sha256="a" * 64, source="student_speaking_entry").source == "student_speaking_entry"


# ---------------------------------------------------------------- routes
def test_new_routes_are_role_protected() -> None:
    from app.api.v1 import training_admin, training_teacher

    admin_paths = {r.path for r in training_admin.router.routes}
    for p in ("/admin/training-data/consent-status/summary", "/admin/training-data/consent-status/users/{user_id}",
              "/admin/training-data/diagnostics/labeling-pipeline", "/admin/training-data/diagnostics/submissions/{submission_id}/eligibility"):
        assert p in admin_paths, p
    assert "/teacher/training-data/queue-overview" in {r.path for r in training_teacher.router.routes}
    src = (APP / "api" / "v1" / "training_admin.py").read_text(encoding="utf-8").split("Consent & labeling workflow (2026-12-14)")[1]
    assert src.count("admin: User = _admin()") == 4 and "@router.post" not in src and "@router.delete" not in src and "@router.put" not in src
