"""Final security remediation (2026-12-13): static checks of migration k9h4f6a8c0d2 and the audit-context helper (no database).
The behaviour is proven on a scratch PostgreSQL by tests/integration/test_final_security_remediation_pg.py; these tests pin the properties a later edit must not lose."""
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

from app.services import account_audit

MIG = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "k9h4f6a8c0d2_final_security_remediation.py"


def _mig():
    spec = importlib.util.spec_from_file_location("k9h4", MIG)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_revision_chain_follows_the_dev_head() -> None:
    m = _mig()
    assert m.revision == "k9h4f6a8c0d2" and m.down_revision == "j8g3e5f7b9c1"


def test_the_sod_guard_covers_every_way_of_taking_part_in_a_sample() -> None:
    sql = _mig().SOD_GUARD
    for table in ("training_sample_reviews", "training_sample_revisions", "training_sample_annotations", "training_ai_reveals",
                  "training_gold_evaluations", "training_sample_adjudications"):
        assert table in sql, table
    assert "owner_user_id = NEW.reviewer_user_id" in sql
    assert "u.role <> 'admin'" in sql and "NOT u.is_active OR u.account_status <> 'active'" in sql


def test_the_service_check_mirrors_the_database_guard() -> None:
    from app.services.training_data import service as svc

    sql = str(svc._TOOK_PART)
    for table in ("training_sample_reviews", "training_sample_revisions", "training_sample_annotations", "training_ai_reveals",
                  "training_gold_evaluations", "training_sample_adjudications", "owner_user_id"):
        assert table in sql, table


def test_audit_functions_are_security_definer_with_a_pinned_search_path_and_no_public_execute() -> None:
    m = _mig()
    for fn in (m.AUDIT_FN, m.REFUSAL_FN):
        assert "SECURITY DEFINER SET search_path = pg_catalog, public" in fn
    src = MIG.read_text(encoding="utf-8")
    assert "REVOKE ALL ON FUNCTION account_audit_users_trigger() FROM PUBLIC" in src
    assert "REVOKE ALL ON FUNCTION account_audit_record_refusal(uuid, uuid, text, text, text) FROM PUBLIC" in src
    assert "REVOKE ALL ON account_audit_events FROM PUBLIC" in src


def test_the_audit_table_is_append_only_and_copies_no_personal_data() -> None:
    m = _mig()
    src = MIG.read_text(encoding="utf-8")
    assert "BEFORE UPDATE OR DELETE ON account_audit_events FOR EACH ROW EXECUTE FUNCTION training_append_only()" in src
    stored = re.findall(r"jsonb_build_object\(([^)]*)\)", m.AUDIT_FN)
    assert stored and all("email" not in s and "full_name" not in s and "hashed_password" not in s for s in stored)
    assert "inet" not in m.AUDIT_TABLE.lower() and "email" not in m.AUDIT_TABLE.lower()


def test_a_declared_actor_is_recorded_with_what_it_really_is_and_refusals_need_an_admin() -> None:
    """Independent review 2026-12-13: the database cannot authenticate the actor id the application declares, so it records the actor's role
    at event time (a forged id stands out), and only an existing Admin can be recorded as refused."""
    m = _mig()
    assert "actor_role_at_event varchar(16)" in m.AUDIT_TABLE
    assert "SELECT u.role::text INTO arole FROM users u WHERE u.id = actor" in m.AUDIT_FN
    assert "IF arole IS DISTINCT FROM 'admin' THEN" in m.REFUSAL_FN and "ACCOUNT_AUDIT_REFUSAL_ACTOR" in m.REFUSAL_FN


def test_standing_participation_is_frozen_once_approved_and_defaults_to_false() -> None:
    m = _mig()
    assert "permits_standing_participation boolean NOT NULL DEFAULT false" in MIG.read_text(encoding="utf-8")
    assert "NEW.permits_standing_participation IS DISTINCT FROM OLD.permits_standing_participation" in m._policy_guard_sql(with_column=True)
    assert "permits_standing_participation" not in m._policy_guard_sql(with_column=False)


def test_downgrade_refuses_while_evidence_exists() -> None:
    src = MIG.read_text(encoding="utf-8")
    assert "REFUSING DOWNGRADE of k9h4f6a8c0d2: account_audit_events holds audit evidence" in src
    assert "REFUSING DOWNGRADE of k9h4f6a8c0d2: a policy version permits standing participation" in src


def test_request_id_accepts_only_a_safe_caller_value() -> None:
    req = lambda v: SimpleNamespace(headers={"x-request-id": v} if v is not None else {})  # noqa: E731
    assert account_audit.request_id_from(req("req-ABC_1.2:3")) == "req-ABC_1.2:3"
    for bad in ("", "a b", "x" * 65, "<script>", "id;drop", "é"):
        out = account_audit.request_id_from(req(bad))
        assert out != bad and re.fullmatch(r"[0-9a-f]{32}", out)
    assert re.fullmatch(r"[0-9a-f]{32}", account_audit.request_id_from(None))
