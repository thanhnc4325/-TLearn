"""Account protection reduced to the 4 kept accounts; Primary Admin rule; refusal audit (owner decision 2026-12-07, DEV account cleanup).

Additive, schema only. Nothing is deleted from any table and no trigger is disabled.

* The protection list stays append-only: the 9 former UAT/demo/seed entries are NOT deleted from `account_deletion_protections`; they are
  marked as revoked in the new append-only table `account_deletion_protection_revocations` (policy history is kept). A CHECK makes it
  impossible to revoke the 4 kept accounts (admin@tlearn.edu.vn, student@tlearn.edu.vn, teacher@tlearn.com, thanh@tlearn.com).
* `account_deletion_assess` (CREATE OR REPLACE; the owner role tl_account_deleter and its grants are kept):
    - `admin@tlearn.edu.vn` is the Primary Admin: always refused (`PRIMARY_ADMIN`), whoever asks, whatever its role;
    - a protection counts only when it is not revoked;
    - an Admin target other than the Primary Admin is no longer refused for its role alone (owner decision: only the Primary Admin and the
      acting Admin's own account are excluded); it must still pass every D3 check, and the last remaining active Admin is never deletable
      (`LAST_ACTIVE_ADMIN`). The acting Admin's own account stays refused (`SELF_DELETE`, in the calling functions).
  The reviewed FK lists and every other rule are taken unchanged from g5d0b2c4e6f8 (same module constants), so the D3 allowlist and the
  fail-closed dependency gate are identical.
* `admin_account_deletion_record_refusal(actor, target, reason, operation_id)`: SECURITY DEFINER, audit-only. Lets the API record a refusal it
  made itself (Primary Admin / protected / self / last admin) in the append-only audit table. It re-validates the actor (active Admin) and
  that the reason is TRUE for the target (otherwise it raises), can never record `deleted`, and is idempotent per operation id.

Downgrade: drops the refusal function and the revocation table (the 9 entries are protected again) and restores the g5d0b2c4e6f8 assessment.
Audit rows written meanwhile are kept (the audit table belongs to g5d0b2c4e6f8). Parent: g5d0b2c4e6f8."""
import importlib.util
from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "h6e1c3d5f7a9"
down_revision: Union[str, None] = "g5d0b2c4e6f8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PRIMARY_ADMIN = "admin@tlearn.edu.vn"
KEPT_ACCOUNTS: tuple[str, ...] = ("admin@tlearn.edu.vn", "student@tlearn.edu.vn", "teacher@tlearn.com", "thanh@tlearn.com")
REVOKED_ACCOUNTS: tuple[str, ...] = (
    "r16.student@example.com", "r16.student2@example.com", "r16.teacher@example.com", "r16.teacher2@example.com", "r16.admin@example.com",
    "m41.teacher@example.com", "m41.student@example.com", "alex.nguyen@tlearn.edu.vn", "dr.sarah.jenkins@tlearn.edu.vn",
)
REVOCATION_REASON = "owner_policy_four_accounts_20261207"


def _parent():
    path = Path(__file__).resolve().parent / "g5d0b2c4e6f8_admin_account_deletion.py"
    spec = importlib.util.spec_from_file_location("mig_g5d0b2c4e6f8_for_h6e1", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _replace_once(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, f"expected exactly one occurrence of: {old[:80]!r}"
    return text.replace(old, new)


def _assess_v2(parent_assess: str) -> str:
    sql = _replace_once(parent_assess, "CREATE FUNCTION public.account_deletion_assess", "CREATE OR REPLACE FUNCTION public.account_deletion_assess")
    sql = _replace_once(
        sql,
        "  IF v_role = 'admin' THEN RETURN jsonb_build_object('status', 'blocked', 'reason_code', 'ADMIN_ACCOUNT', 'role', v_role); END IF;\n"
        "  IF EXISTS (SELECT 1 FROM public.account_deletion_protections p WHERE p.email_normalized = lower(btrim(v_email))) THEN\n"
        "    RETURN jsonb_build_object('status', 'protected', 'reason_code', 'PROTECTED', 'role', v_role);\n"
        "  END IF;\n",
        f"  IF lower(btrim(v_email)) = '{PRIMARY_ADMIN}' THEN\n"
        "    RETURN jsonb_build_object('status', 'protected', 'reason_code', 'PRIMARY_ADMIN', 'role', v_role);\n"
        "  END IF;\n"
        "  IF EXISTS (SELECT 1 FROM public.account_deletion_protections p WHERE p.email_normalized = lower(btrim(v_email))\n"
        "               AND NOT EXISTS (SELECT 1 FROM public.account_deletion_protection_revocations rv WHERE rv.email_normalized = p.email_normalized)) THEN\n"
        "    RETURN jsonb_build_object('status', 'protected', 'reason_code', 'PROTECTED', 'role', v_role);\n"
        "  END IF;\n"
        "  IF v_role = 'admin' AND NOT EXISTS (SELECT 1 FROM public.users u WHERE u.role::text = 'admin' AND u.is_active AND u.id <> p_target) THEN\n"
        "    RETURN jsonb_build_object('status', 'blocked', 'reason_code', 'LAST_ACTIVE_ADMIN', 'role', v_role);\n"
        "  END IF;\n",
    )
    return sql


RECORD_REFUSAL_FN = """
CREATE FUNCTION public.admin_account_deletion_record_refusal(p_actor uuid, p_target uuid, p_reason text, p_operation_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
DECLARE
  v_prev record; v_outcome text; v_assess jsonb;
BEGIN
  IF p_actor IS NULL OR p_target IS NULL OR p_reason IS NULL OR p_operation_id IS NULL THEN
    RAISE EXCEPTION 'ACCOUNT_DELETION_INVALID_ARGUMENT' USING ERRCODE = '22004';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = p_actor AND u.role::text = 'admin' AND u.is_active) THEN
    RAISE EXCEPTION 'ACCOUNT_DELETION_ACTOR_NOT_ADMIN' USING ERRCODE = 'P0001';
  END IF;
  IF p_reason NOT IN ('PRIMARY_ADMIN', 'PROTECTED', 'SELF_DELETE', 'LAST_ACTIVE_ADMIN') THEN
    RAISE EXCEPTION 'ACCOUNT_DELETION_INVALID_ARGUMENT' USING ERRCODE = '22023';
  END IF;
  SELECT e.outcome, e.reason_code, e.actor_user_id, e.target_user_id INTO v_prev
    FROM public.admin_account_deletion_events e WHERE e.operation_id = p_operation_id;
  IF FOUND THEN
    IF v_prev.actor_user_id <> p_actor OR v_prev.target_user_id <> p_target THEN
      RAISE EXCEPTION 'ACCOUNT_DELETION_OPERATION_REUSED' USING ERRCODE = 'P0001';
    END IF;
    RETURN jsonb_build_object('status', v_prev.outcome, 'reason_code', v_prev.reason_code, 'operation_id', p_operation_id, 'replayed', true);
  END IF;
  -- the reason must be true: an API-layer refusal can only be recorded when the database agrees (never a misleading audit row)
  IF p_reason = 'SELF_DELETE' THEN
    IF p_actor <> p_target THEN RAISE EXCEPTION 'ACCOUNT_DELETION_REFUSAL_MISMATCH' USING ERRCODE = 'P0001'; END IF;
    v_outcome := 'rejected';
  ELSE
    v_assess := public.account_deletion_assess(p_target);
    IF v_assess ->> 'reason_code' IS DISTINCT FROM p_reason THEN
      RAISE EXCEPTION 'ACCOUNT_DELETION_REFUSAL_MISMATCH' USING ERRCODE = 'P0001';
    END IF;
    v_outcome := v_assess ->> 'status';
  END IF;
  INSERT INTO public.admin_account_deletion_events (operation_id, actor_user_id, target_user_id, outcome, reason_code)
  VALUES (p_operation_id, p_actor, p_target, v_outcome, p_reason);
  RETURN jsonb_build_object('status', v_outcome, 'reason_code', p_reason, 'operation_id', p_operation_id, 'replayed', false);
END $fn$
"""


def _quoted(values) -> str:
    return ", ".join("'" + v.replace("'", "''") + "'" for v in values)


def upgrade() -> None:
    parent = _parent()
    assert set(KEPT_ACCOUNTS) | set(REVOKED_ACCOUNTS) == {e for e, _ in parent.PROTECTED_ACCOUNTS} and not set(KEPT_ACCOUNTS) & set(REVOKED_ACCOUNTS)
    op.execute(f"""CREATE TABLE public.account_deletion_protection_revocations (
  email_normalized varchar(320) PRIMARY KEY
    REFERENCES public.account_deletion_protections(email_normalized) ON DELETE RESTRICT,
  reason varchar(64) NOT NULL CONSTRAINT ck_account_deletion_protection_revocations_reason CHECK (reason IN ('{REVOCATION_REASON}')),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_account_deletion_protection_revocations_never_kept CHECK (email_normalized NOT IN ({_quoted(KEPT_ACCOUNTS)}))
)""")
    op.execute("INSERT INTO public.account_deletion_protection_revocations (email_normalized, reason) VALUES "
               + ", ".join(f"('{e}', '{REVOCATION_REASON}')" for e in REVOKED_ACCOUNTS))
    op.execute("CREATE TRIGGER trg_account_deletion_protection_revocations_append_only BEFORE UPDATE OR DELETE "
               "ON public.account_deletion_protection_revocations FOR EACH ROW EXECUTE FUNCTION public.training_append_only()")
    op.execute("REVOKE ALL ON public.account_deletion_protection_revocations FROM PUBLIC")
    op.execute(_assess_v2(parent.ASSESS_FN))
    op.execute(RECORD_REFUSAL_FN)
    op.execute("REVOKE ALL ON FUNCTION public.admin_account_deletion_record_refusal(uuid, uuid, text, uuid) FROM PUBLIC")


def downgrade() -> None:
    parent = _parent()
    op.execute("DROP FUNCTION IF EXISTS public.admin_account_deletion_record_refusal(uuid, uuid, text, uuid)")
    op.execute(_replace_once(parent.ASSESS_FN, "CREATE FUNCTION public.account_deletion_assess", "CREATE OR REPLACE FUNCTION public.account_deletion_assess"))
    op.execute("DROP TRIGGER IF EXISTS trg_account_deletion_protection_revocations_append_only ON public.account_deletion_protection_revocations")
    op.execute("DROP TABLE IF EXISTS public.account_deletion_protection_revocations")
