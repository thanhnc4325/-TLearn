"""Identity separation (migration i7f2d4e6a8b0, owner directive 2026-12-08). STATIC + mocked-session checks; the real database behaviour is
proven by tests/integration/test_identity_archival_pg.py on a disposable scratch database."""
import importlib.util
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.core.account_protection import PROTECTED_ACCOUNT_EMAILS
from app.models.enums import AccountStatus, UserRole
from app.services import auth_service

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"


def _mig():
    spec = importlib.util.spec_from_file_location("mig_i7f_unit", VERSIONS / "i7f2d4e6a8b0_identity_principals_archival.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_constants_match_the_four_account_policy():
    m = _mig()
    assert set(m.KEPT_ACCOUNTS) == set(PROTECTED_ACCOUNT_EMAILS) and m.PRIMARY_ADMIN == "admin@tlearn.edu.vn"
    assert len(m.RETIRED_BEFORE_ARCHIVAL_SHA256) == len(set(m.RETIRED_BEFORE_ARCHIVAL_SHA256)) == 29
    import hashlib
    kept = {hashlib.sha256(e.encode()).hexdigest() for e in m.KEPT_ACCOUNTS}
    assert not kept & set(m.RETIRED_BEFORE_ARCHIVAL_SHA256), "a kept account can never be retired"


def test_the_deletion_gate_follows_the_principals_and_keeps_its_reviewed_lists():
    sql = _mig().assess_v3()
    assert "c.confrelid = 'public.identity_principals'::regclass" in sql and "c.confrelid = 'public.users'::regclass" not in sql
    assert "pc.relname IN ('identity_principals', 'users', " in sql
    assert "('users', 'id', 'r', 'ALLOW')" in sql and "('archived_identities', 'archived_by', 'r', 'AUDIT_RECORDS')" in sql
    assert "'PRIMARY_ADMIN'" in sql and "'LAST_ACTIVE_ADMIN'" in sql


def test_archive_function_never_deletes_history_and_refuses_the_kept_accounts():
    m = _mig()
    body = m.ARCHIVE_EXECUTE_FN
    deletes = [line.strip() for line in body.splitlines() if "DELETE FROM" in line]
    assert deletes == ["DELETE FROM public.users x WHERE x.id = p_target;      -- the login row only: every historical row references identity_principals"]
    assert "v_reason := 'PRIMARY_ADMIN'" in body and "v_reason := 'PROTECTED'" in body and "v_reason := 'SELF_DELETE'" in body
    assert "SECURITY DEFINER SET search_path = pg_catalog, public" in body and "EXECUTE " not in body.replace("EXECUTE FUNCTION", "")
    assert "KEPT_ACCOUNT_UNDELETABLE" in m.KEPT_GUARD_FN and "PRIMARY_ADMIN_IMMUTABLE" in m.KEPT_GUARD_FN


def _db(scalars):
    db = MagicMock()
    db.scalar = AsyncMock(side_effect=scalars)
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    db.execute = AsyncMock()   # final security remediation (G-06): account_audit.set_context() sets the audit context with one execute()
    return db


async def test_registration_with_a_retired_email_is_refused_like_a_taken_one():
    db = _db([None, False, True])   # no login row; table present; address retired
    with pytest.raises(HTTPException) as exc:
        await auth_service.register_user(db, email="old.account@example.com", password="secret123", full_name="x",
                                         role=UserRole.STUDENT, account_status=AccountStatus.PENDING_ACTIVATION)
    assert exc.value.status_code == 409 and exc.value.detail == "Email này đã được đăng ký."
    db.add.assert_not_called()


async def test_registration_before_the_migration_is_unchanged():
    db = _db([None, True])          # table absent: nothing is retired
    user = await auth_service.register_user(db, email=f"new-{uuid.uuid4().hex[:6]}@example.com", password="secret123", full_name="x",
                                            role=UserRole.STUDENT, account_status=AccountStatus.PENDING_ACTIVATION)
    assert user.role == UserRole.STUDENT
    db.add.assert_called_once()
