"""Account protection (owner policy 2026-12-07): the API-layer list (app.core.account_protection) must equal the database policy, i.e. the list
seeded by migration g5d0b2c4e6f8 minus the revocations of migration h6e1c3d5f7a9. STATIC: loads the migration modules (constants only), opens no
database."""
import importlib.util
from pathlib import Path

from app.core.account_protection import (
    PRIMARY_ADMIN_EMAIL,
    PROTECTED_ACCOUNT_EMAILS,
    is_deletion_protected,
    is_primary_admin,
)
from app.schemas.admin import AdminUserOut

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"mig_{name}", VERSIONS / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_api_list_equals_the_database_policy_exactly_4():
    seeded = {email for email, _reason in _load("g5d0b2c4e6f8_admin_account_deletion.py").PROTECTED_ACCOUNTS}
    h6 = _load("h6e1c3d5f7a9_account_protection_four_accounts.py")
    assert set(h6.REVOKED_ACCOUNTS) <= seeded and len(set(h6.REVOKED_ACCOUNTS)) == 9
    assert seeded - set(h6.REVOKED_ACCOUNTS) == set(PROTECTED_ACCOUNT_EMAILS) == set(h6.KEPT_ACCOUNTS)
    assert PROTECTED_ACCOUNT_EMAILS == {"admin@tlearn.edu.vn", "student@tlearn.edu.vn", "teacher@tlearn.com", "thanh@tlearn.com"}
    assert PRIMARY_ADMIN_EMAIL == h6.PRIMARY_ADMIN == "admin@tlearn.edu.vn"
    assert all(e == e.strip().lower() for e in PROTECTED_ACCOUNT_EMAILS)


def test_the_migration_refuses_the_primary_admin_and_never_revokes_a_kept_account():
    h6 = _load("h6e1c3d5f7a9_account_protection_four_accounts.py")
    g5 = _load("g5d0b2c4e6f8_admin_account_deletion.py")
    assess = h6._assess_v2(g5.ASSESS_FN)
    assert "'PRIMARY_ADMIN'" in assess and "lower(btrim(v_email)) = 'admin@tlearn.edu.vn'" in assess
    assert "'ADMIN_ACCOUNT'" not in assess and "'LAST_ACTIVE_ADMIN'" in assess
    assert assess.index("'PRIMARY_ADMIN'") < assess.index("'PROTECTED'")
    assert not set(h6.KEPT_ACCOUNTS) & set(h6.REVOKED_ACCOUNTS)


def test_matching_ignores_case_and_surrounding_spaces_like_the_database():
    assert is_deletion_protected("Student@TLearn.edu.vn")
    assert is_deletion_protected(" thanh@tlearn.com ")
    assert is_primary_admin(" ADMIN@tlearn.edu.vn ")
    assert not is_primary_admin("admin2@tlearn.edu.vn")
    # the 9 former UAT / demo / seed identities are no longer protected (owner policy 2026-12-07)
    assert not is_deletion_protected("R16.Student@Example.com")
    assert not is_deletion_protected("DR.SARAH.JENKINS@TLEARN.EDU.VN")
    assert not is_deletion_protected("")
    assert not is_deletion_protected(None)
    assert not is_primary_admin(None)


def test_admin_user_out_exposes_the_protection_flags_in_camel_case():
    base = {"id": "00000000-0000-0000-0000-000000000001", "full_name": "x", "role": "student", "is_active": True,
            "account_status": "active", "created_at": "2026-12-07T00:00:00Z"}
    kept = AdminUserOut.model_validate({**base, "email": "Teacher@tlearn.com"}).model_dump(by_alias=True)
    primary = AdminUserOut.model_validate({**base, "role": "admin", "email": "admin@tlearn.edu.vn"}).model_dump(by_alias=True)
    plain = AdminUserOut.model_validate({**base, "email": "m41.student@example.com"}).model_dump(by_alias=True)
    assert kept["deletionProtected"] is True and kept["primaryAdmin"] is False
    assert primary["deletionProtected"] is True and primary["primaryAdmin"] is True
    assert plain["deletionProtected"] is False and plain["primaryAdmin"] is False
