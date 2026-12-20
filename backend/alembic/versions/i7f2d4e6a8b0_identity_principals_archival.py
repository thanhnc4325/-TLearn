"""Login identity separated from historical identity: identity principals, non-login archival, retired e-mails (owner directive 2026-12-08).

Problem solved: 82 foreign keys referenced `users(id)` directly (13 of them ON DELETE CASCADE), so a login account with any history could only be
kept as a login, or deleted together with consent / Speaking / audit / course / AI-lineage data. This migration separates the two meanings:

* `identity_principals(id)`: the PERMANENT historical identity of every account (append-only; seeded with every current users.id, same UUID).
  Every foreign key that referenced `users(id)` now references `identity_principals(id)` (same constraint name, same column, same delete rule).
  A historical row therefore never depends on the existence of a login row, and nothing cascades when a login row is removed.
* `users`: the LOGIN identity only. `users.id` references its principal; a BEFORE INSERT trigger creates the principal for every new account
  (ids are never reused: a principal can only be inserted once).
* `archived_identities`: append-only record of every login identity removed from authentication while its history is kept (original role,
  pseudonymous display label, when, how, by whom, operation id). Readable by the application for display of historical attribution.
* `archived_identity_contacts`: the original e-mail and name of an archived identity, SEALED (no application access); authorised provenance
  review goes through `admin_archived_identity_provenance` (active Admin only).
* `retired_login_emails`: SHA-256 of every e-mail that may never become a login again (archived identities + the accounts deleted before this
  migration). A trigger on `users` refuses INSERT / e-mail UPDATE to a retired address (registration, Admin creation, any path).
* `users_kept_account_guard` trigger: the 4 kept accounts can never be deleted by any path, and the Primary Admin (admin@tlearn.edu.vn) can never
  lose the admin role, be deactivated, have its account status or e-mail changed (also for direct SQL / superuser sessions).
* Archival functions (SECURITY DEFINER, owner tl_account_deleter, search_path pinned, no dynamic SQL):
    `account_archive_execute` (internal, nobody may EXECUTE it directly),
    `admin_archive_login_identity(actor, target, confirm_email, operation_id)` (entry for tl_app / the Admin API),
    `operator_archive_login_identity(target, confirm_email, operation_id)` (no grant: superuser maintenance runs only, recorded as `operator`).
  Archiving = refuse Primary Admin / protected / self / last active Admin / wrong e-mail; invalidate open password-reset tokens; seal the
  contact data; retire the e-mail; delete the login row. NO historical row is deleted, updated or re-attributed.
* `account_deletion_assess` (CREATE OR REPLACE): its fail-closed schema gate and blocker counts now read the foreign keys that reference
  `identity_principals` (the same reviewed list, plus the new archive columns), so the D3 deletion keeps exactly its previous behaviour.

Downgrade: refused while any archived identity exists (an archived login cannot be recreated without its credentials: restore the backup).
Otherwise every foreign key is pointed back to `users(id)` and the new objects are dropped. Parent: h6e1c3d5f7a9."""
import importlib.util
from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "i7f2d4e6a8b0"
down_revision: Union[str, None] = "h6e1c3d5f7a9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PRIMARY_ADMIN = "admin@tlearn.edu.vn"
KEPT_ACCOUNTS: tuple[str, ...] = ("admin@tlearn.edu.vn", "student@tlearn.edu.vn", "teacher@tlearn.com", "thanh@tlearn.com")
# SHA-256 (hex) of lower(btrim(e-mail)) of the 29 accounts deleted on DEV before this migration (26 cleanup + 2 owner UI deletions + 1 canary).
# Only hashes: no address is stored in code or in the database.
RETIRED_BEFORE_ARCHIVAL_SHA256: tuple[str, ...] = tuple(
    Path(__file__).with_name("i7f2d4e6a8b0_retired_sha256.txt").read_text(encoding="ascii").split()
)
# New reviewed FKs that reference identity_principals (gate of account_deletion_assess): table, column, rule, class.
NEW_PRINCIPAL_FKS: tuple[tuple[str, str, str, str], ...] = (
    ("users", "id", "r", "ALLOW"),                                # the login row itself (deleted explicitly by the deletion function)
    ("archived_identities", "principal_id", "r", "AUDIT_RECORDS"),
    ("archived_identities", "archived_by", "r", "AUDIT_RECORDS"),  # an Admin who archived someone keeps that history
)


def _load(name: str, mod: str):
    spec = importlib.util.spec_from_file_location(mod, Path(__file__).resolve().parent / name)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _replace(text: str, old: str, new: str, count: int = 1) -> str:
    assert text.count(old) == count, f"expected {count} occurrence(s) of: {old[:90]!r} (found {text.count(old)})"
    return text.replace(old, new)


def assess_v3() -> str:
    g5 = _load("g5d0b2c4e6f8_admin_account_deletion.py", "mig_g5d_for_i7f")
    h6 = _load("h6e1c3d5f7a9_account_protection_four_accounts.py", "mig_h6e_for_i7f")
    sql = h6._assess_v2(g5.ASSESS_FN)
    old_values = g5._values(g5.REVIEWED_USER_FKS)
    sql = _replace(sql, old_values, g5._values(g5.REVIEWED_USER_FKS + NEW_PRINCIPAL_FKS), count=2)
    sql = _replace(sql, "pc.relname IN ('users', ", "pc.relname IN ('identity_principals', 'users', ")
    sql = _replace(sql, "OR (fk.parent = 'users' AND NOT EXISTS (SELECT 1 FROM reviewed_user rv",
                   "OR (fk.parent = 'identity_principals' AND NOT EXISTS (SELECT 1 FROM reviewed_user rv")
    sql = _replace(sql, "OR (fk.parent <> 'users' AND NOT EXISTS (SELECT 1 FROM reviewed_child rv",
                   "OR (fk.parent <> 'identity_principals' AND NOT EXISTS (SELECT 1 FROM reviewed_child rv")
    sql = _replace(sql, "WHERE c.contype = 'f' AND c.confrelid = 'public.users'::regclass AND cc.relnamespace = 'public'::regnamespace",
                   "WHERE c.contype = 'f' AND c.confrelid = 'public.identity_principals'::regclass AND cc.relnamespace = 'public'::regnamespace")
    return sql


def assess_v2() -> str:
    g5 = _load("g5d0b2c4e6f8_admin_account_deletion.py", "mig_g5d_for_i7f_down")
    h6 = _load("h6e1c3d5f7a9_account_protection_four_accounts.py", "mig_h6e_for_i7f_down")
    return h6._assess_v2(g5.ASSESS_FN)


def _q(values) -> str:
    return ", ".join("'" + v.replace("'", "''") + "'" for v in values)


_KEPT = _q(KEPT_ACCOUNTS)

REPOINT_TO_PRINCIPALS = """
DO $$
DECLARE r record; v_def text; v_new text; n int := 0;
BEGIN
  FOR r IN SELECT c.oid, c.conname, c.conrelid::regclass AS tbl, cardinality(c.conkey) AS ncols FROM pg_catalog.pg_constraint c
            WHERE c.contype = 'f' AND c.confrelid = 'public.users'::regclass ORDER BY c.conrelid::regclass::text, c.conname LOOP
    IF r.ncols <> 1 THEN RAISE EXCEPTION 'unexpected multi-column FK % on %', r.conname, r.tbl; END IF;
    v_def := pg_catalog.pg_get_constraintdef(r.oid);
    v_new := regexp_replace(v_def, ' REFERENCES (public\\.)?users\\(id\\)', ' REFERENCES public.identity_principals(id)');
    IF v_new = v_def THEN RAISE EXCEPTION 'unexpected FK definition % on %: %', r.conname, r.tbl, v_def; END IF;
    EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', r.tbl, r.conname);
    EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I %s', r.tbl, r.conname, v_new);
    n := n + 1;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_constraint c WHERE c.contype = 'f' AND c.confrelid = 'public.users'::regclass) THEN
    RAISE EXCEPTION 'a foreign key still references users';
  END IF;
  RAISE NOTICE 'foreign keys moved to identity_principals: %', n;
END $$
"""

REPOINT_TO_USERS = """
DO $$
DECLARE r record; v_def text; v_new text;
BEGIN
  FOR r IN SELECT c.oid, c.conname, c.conrelid::regclass AS tbl FROM pg_catalog.pg_constraint c
            WHERE c.contype = 'f' AND c.confrelid = 'public.identity_principals'::regclass
              AND NOT (c.conrelid = 'public.users'::regclass) AND c.conrelid IS DISTINCT FROM pg_catalog.to_regclass('public.archived_identities')
            ORDER BY c.conrelid::regclass::text, c.conname LOOP
    v_def := pg_catalog.pg_get_constraintdef(r.oid);
    v_new := regexp_replace(v_def, ' REFERENCES (public\\.)?identity_principals\\(id\\)', ' REFERENCES public.users(id)');
    IF v_new = v_def THEN RAISE EXCEPTION 'unexpected FK definition % on %: %', r.conname, r.tbl, v_def; END IF;
    EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', r.tbl, r.conname);
    EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I %s', r.tbl, r.conname, v_new);
  END LOOP;
END $$
"""

CREATE_PRINCIPAL_FN = """
CREATE FUNCTION public.users_create_identity_principal() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $fn$
BEGIN
  -- every login identity has a permanent historical principal; ids are never reused (a second insert of the same id fails)
  INSERT INTO public.identity_principals (id) VALUES (NEW.id);
  RETURN NEW;
END $fn$
"""

RETIRED_GUARD_FN = f"""
CREATE FUNCTION public.users_retired_email_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $fn$
BEGIN
  -- a look-alike of a kept account (case / whitespace variant) can never become a second login identity next to it
  IF lower(btrim(NEW.email)) IN ({_KEPT})
     AND EXISTS (SELECT 1 FROM public.users o WHERE lower(btrim(o.email)) = lower(btrim(NEW.email)) AND o.id <> NEW.id) THEN
    RAISE EXCEPTION 'KEPT_ACCOUNT_EMAIL_RESERVED' USING ERRCODE = 'P0001';
  END IF;
  IF EXISTS (SELECT 1 FROM public.retired_login_emails r
              WHERE r.email_sha256 = pg_catalog.sha256(convert_to(lower(btrim(NEW.email)), 'UTF8'))) THEN
    RAISE EXCEPTION 'LOGIN_EMAIL_RETIRED' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $fn$
"""

KEPT_GUARD_FN = f"""
CREATE FUNCTION public.users_kept_account_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $fn$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF lower(btrim(OLD.email)) IN ({_KEPT}) THEN
      RAISE EXCEPTION 'KEPT_ACCOUNT_UNDELETABLE' USING ERRCODE = 'P0001';
    END IF;
    RETURN OLD;
  END IF;
  IF lower(btrim(OLD.email)) = '{PRIMARY_ADMIN}'
     AND (lower(btrim(NEW.email)) <> '{PRIMARY_ADMIN}' OR NEW.id <> OLD.id OR NEW.role::text <> 'admin' OR NOT NEW.is_active
          OR NEW.account_status IS DISTINCT FROM OLD.account_status) THEN
    RAISE EXCEPTION 'PRIMARY_ADMIN_IMMUTABLE' USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END $fn$
"""

RETIRE_ON_DELETE_FN = """
CREATE FUNCTION public.users_retire_deleted_login_email() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $fn$
BEGIN
  -- any removed login identity (archived, or deleted by the D3 deletion function) can never be registered again under the same e-mail;
  -- runs as the deleting role (tl_account_deleter holds INSERT on retired_login_emails); the archive function inserts 'archived' first
  INSERT INTO public.retired_login_emails (email_sha256, reason)
  VALUES (pg_catalog.sha256(convert_to(lower(btrim(OLD.email)), 'UTF8')), 'deleted')
  ON CONFLICT (email_sha256) DO NOTHING;
  RETURN OLD;
END $fn$
"""

ARCHIVE_EXECUTE_FN = f"""
CREATE FUNCTION public.account_archive_execute(p_actor uuid, p_target uuid, p_confirm_email text, p_operation_id uuid, p_via text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
DECLARE
  v_prev record; v_u record; v_status text; v_reason text; v_label text; n bigint;
BEGIN
  IF p_target IS NULL OR p_operation_id IS NULL OR p_via IS NULL THEN
    RAISE EXCEPTION 'ACCOUNT_ARCHIVE_INVALID_ARGUMENT' USING ERRCODE = '22004';
  END IF;
  IF p_via = 'admin_api' THEN
    IF p_actor IS NULL OR NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = p_actor AND u.role::text = 'admin' AND u.is_active) THEN
      RAISE EXCEPTION 'ACCOUNT_DELETION_ACTOR_NOT_ADMIN' USING ERRCODE = 'P0001';
    END IF;
  ELSIF p_via = 'operator' THEN
    IF p_actor IS NOT NULL THEN RAISE EXCEPTION 'ACCOUNT_ARCHIVE_INVALID_ARGUMENT' USING ERRCODE = '22023'; END IF;
  ELSE
    RAISE EXCEPTION 'ACCOUNT_ARCHIVE_INVALID_ARGUMENT' USING ERRCODE = '22023';
  END IF;

  -- Idempotency: the same operation id returns the recorded outcome (an archive record, or a recorded refusal).
  SELECT a.principal_id, a.archived_by INTO v_prev FROM public.archived_identities a WHERE a.operation_id = p_operation_id;
  IF FOUND THEN
    IF v_prev.principal_id <> p_target OR v_prev.archived_by IS DISTINCT FROM p_actor THEN
      RAISE EXCEPTION 'ACCOUNT_DELETION_OPERATION_REUSED' USING ERRCODE = 'P0001';
    END IF;
    RETURN jsonb_build_object('status', 'archived', 'reason_code', 'ARCHIVED', 'operation_id', p_operation_id, 'replayed', true);
  END IF;
  SELECT e.outcome, e.reason_code, e.actor_user_id, e.target_user_id INTO v_prev
    FROM public.admin_account_deletion_events e WHERE e.operation_id = p_operation_id;
  IF FOUND THEN
    IF v_prev.actor_user_id IS DISTINCT FROM p_actor OR v_prev.target_user_id <> p_target THEN
      RAISE EXCEPTION 'ACCOUNT_DELETION_OPERATION_REUSED' USING ERRCODE = 'P0001';
    END IF;
    RETURN jsonb_build_object('status', v_prev.outcome, 'reason_code', v_prev.reason_code, 'operation_id', p_operation_id, 'replayed', true);
  END IF;
  IF EXISTS (SELECT 1 FROM public.archived_identities a WHERE a.principal_id = p_target) THEN
    RETURN jsonb_build_object('status', 'already_archived', 'reason_code', 'ALREADY_ARCHIVED', 'operation_id', p_operation_id, 'replayed', false);
  END IF;

  SET LOCAL lock_timeout = '5s';
  SELECT u.id, u.email, u.full_name, u.role::text AS role, u.is_active, u.account_status::text AS account_status, u.created_at INTO v_u
    FROM public.users u WHERE u.id = p_target FOR UPDATE;
  IF NOT FOUND THEN
    v_status := 'rejected'; v_reason := 'NOT_FOUND';
  ELSIF lower(btrim(v_u.email)) = '{PRIMARY_ADMIN}' THEN
    v_status := 'protected'; v_reason := 'PRIMARY_ADMIN';
  ELSIF EXISTS (SELECT 1 FROM public.account_deletion_protections p WHERE p.email_normalized = lower(btrim(v_u.email))
                  AND NOT EXISTS (SELECT 1 FROM public.account_deletion_protection_revocations rv WHERE rv.email_normalized = p.email_normalized)) THEN
    v_status := 'protected'; v_reason := 'PROTECTED';
  ELSIF p_actor IS NOT NULL AND p_actor = p_target THEN
    v_status := 'rejected'; v_reason := 'SELF_DELETE';
  ELSIF v_u.role = 'admin' AND NOT EXISTS (SELECT 1 FROM public.users o WHERE o.role::text = 'admin' AND o.is_active AND o.id <> p_target) THEN
    v_status := 'blocked'; v_reason := 'LAST_ACTIVE_ADMIN';
  ELSIF p_confirm_email IS NULL OR btrim(p_confirm_email) IS DISTINCT FROM v_u.email THEN
    v_status := 'rejected'; v_reason := 'EMAIL_MISMATCH';
  END IF;
  IF v_status IS NOT NULL THEN
    IF p_via = 'admin_api' THEN
      INSERT INTO public.admin_account_deletion_events (operation_id, actor_user_id, target_user_id, outcome, reason_code)
      VALUES (p_operation_id, p_actor, p_target, v_status, v_reason);
    END IF;
    RETURN jsonb_build_object('status', v_status, 'reason_code', v_reason, 'operation_id', p_operation_id, 'replayed', false);
  END IF;

  v_label := 'Tài khoản đã lưu trữ · '
             || CASE v_u.role WHEN 'student' THEN 'Học viên' WHEN 'teacher' THEN 'Giảng viên' ELSE 'Quản trị viên' END
             || ' · ' || left(replace(p_target::text, '-', ''), 8);
  INSERT INTO public.archived_identities (principal_id, original_role, display_label, archived_by, archived_via, operation_id)
  VALUES (p_target, v_u.role, v_label, p_actor, p_via, p_operation_id);
  INSERT INTO public.archived_identity_contacts (principal_id, email, full_name, account_created_at, account_status_at_archive, was_active)
  VALUES (p_target, v_u.email, v_u.full_name, v_u.created_at, v_u.account_status, v_u.is_active);
  INSERT INTO public.retired_login_emails (email_sha256, reason)
  VALUES (pg_catalog.sha256(convert_to(lower(btrim(v_u.email)), 'UTF8')), 'archived')
  ON CONFLICT (email_sha256) DO NOTHING;
  UPDATE public.password_reset_tokens t SET invalidated_at = now()
   WHERE t.user_id = p_target AND t.used_at IS NULL AND t.invalidated_at IS NULL;
  GET DIAGNOSTICS n = ROW_COUNT;
  DELETE FROM public.users x WHERE x.id = p_target;      -- the login row only: every historical row references identity_principals
  IF NOT FOUND THEN RAISE EXCEPTION 'ACCOUNT_DELETION_CONCURRENT_CHANGE' USING ERRCODE = '40001'; END IF;
  RETURN jsonb_build_object('status', 'archived', 'reason_code', 'ARCHIVED', 'operation_id', p_operation_id, 'role', v_u.role,
                            'reset_tokens_invalidated', n, 'replayed', false);
END $fn$
"""

ADMIN_ARCHIVE_FN = """
CREATE FUNCTION public.admin_archive_login_identity(p_actor uuid, p_target uuid, p_confirm_email text, p_operation_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
BEGIN
  IF p_actor IS NULL THEN RAISE EXCEPTION 'ACCOUNT_ARCHIVE_INVALID_ARGUMENT' USING ERRCODE = '22004'; END IF;
  RETURN public.account_archive_execute(p_actor, p_target, p_confirm_email, p_operation_id, 'admin_api');
END $fn$
"""

OPERATOR_ARCHIVE_FN = """
CREATE FUNCTION public.operator_archive_login_identity(p_target uuid, p_confirm_email text, p_operation_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
BEGIN
  -- maintenance entry: EXECUTE is granted to nobody (superuser runs only); recorded as archived_via = 'operator', archived_by NULL
  RETURN public.account_archive_execute(NULL, p_target, p_confirm_email, p_operation_id, 'operator');
END $fn$
"""

PROVENANCE_FN = """
CREATE FUNCTION public.admin_archived_identity_provenance(p_actor uuid, p_principal uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $fn$
DECLARE v record;
BEGIN
  IF p_actor IS NULL OR p_principal IS NULL THEN RAISE EXCEPTION 'ACCOUNT_ARCHIVE_INVALID_ARGUMENT' USING ERRCODE = '22004'; END IF;
  IF NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = p_actor AND u.role::text = 'admin' AND u.is_active) THEN
    RAISE EXCEPTION 'ACCOUNT_DELETION_ACTOR_NOT_ADMIN' USING ERRCODE = 'P0001';
  END IF;
  SELECT a.principal_id, a.original_role, a.display_label, a.archived_at, a.archived_via, a.archived_by, c.email, c.full_name, c.account_created_at
    INTO v FROM public.archived_identities a JOIN public.archived_identity_contacts c ON c.principal_id = a.principal_id
   WHERE a.principal_id = p_principal;
  IF NOT FOUND THEN RETURN jsonb_build_object('status', 'not_found'); END IF;
  RETURN jsonb_build_object('status', 'found', 'principal_id', v.principal_id, 'original_role', v.original_role, 'display_label', v.display_label,
                            'archived_at', v.archived_at, 'archived_via', v.archived_via, 'archived_by', v.archived_by,
                            'email', v.email, 'full_name', v.full_name, 'account_created_at', v.account_created_at);
END $fn$
"""

USERS_TRIGGER_FUNCTIONS = ("users_create_identity_principal()", "users_retired_email_guard()", "users_kept_account_guard()",
                           "users_retire_deleted_login_email()")

NEW_FUNCTIONS = (
    "public.account_archive_execute(uuid, uuid, text, uuid, text)",
    "public.admin_archive_login_identity(uuid, uuid, text, uuid)",
    "public.operator_archive_login_identity(uuid, text, uuid)",
    "public.admin_archived_identity_provenance(uuid, uuid)",
)


def upgrade() -> None:
    assert len(RETIRED_BEFORE_ARCHIVAL_SHA256) == len(set(RETIRED_BEFORE_ARCHIVAL_SHA256)) == 29
    assert all(len(h) == 64 and all(ch in "0123456789abcdef" for ch in h) for h in RETIRED_BEFORE_ARCHIVAL_SHA256)
    # 1. permanent historical principals (same UUIDs as the login rows)
    op.execute("""CREATE TABLE public.identity_principals (
  id uuid PRIMARY KEY,
  created_at timestamptz NOT NULL DEFAULT now()
)""")
    op.execute("INSERT INTO public.identity_principals (id, created_at) SELECT u.id, u.created_at FROM public.users u")
    op.execute("CREATE TRIGGER trg_identity_principals_append_only BEFORE UPDATE OR DELETE ON public.identity_principals "
               "FOR EACH ROW EXECUTE FUNCTION public.training_append_only()")
    # 2. every historical foreign key moves from the login table to the principal (same name, column and delete rule)
    op.execute(REPOINT_TO_PRINCIPALS)
    op.execute("ALTER TABLE public.users ADD CONSTRAINT fk_users_identity_principal FOREIGN KEY (id) "
               "REFERENCES public.identity_principals(id) ON DELETE RESTRICT")
    # 3. archive records
    op.execute("""CREATE TABLE public.archived_identities (
  principal_id uuid PRIMARY KEY REFERENCES public.identity_principals(id) ON DELETE RESTRICT,
  original_role varchar(16) NOT NULL CONSTRAINT ck_archived_identities_role CHECK (original_role IN ('student', 'teacher', 'admin')),
  display_label varchar(120) NOT NULL,
  archived_at timestamptz NOT NULL DEFAULT now(),
  archived_by uuid NULL REFERENCES public.identity_principals(id) ON DELETE RESTRICT,
  archived_via varchar(16) NOT NULL CONSTRAINT ck_archived_identities_via CHECK (archived_via IN ('admin_api', 'operator')),
  operation_id uuid NOT NULL CONSTRAINT uq_archived_identities_operation UNIQUE,
  CONSTRAINT ck_archived_identities_actor CHECK ((archived_via = 'operator') = (archived_by IS NULL)),
  CONSTRAINT ck_archived_identities_not_self CHECK (archived_by IS DISTINCT FROM principal_id)
)""")
    op.execute("""CREATE TABLE public.archived_identity_contacts (
  principal_id uuid PRIMARY KEY REFERENCES public.archived_identities(principal_id) ON DELETE RESTRICT,
  email varchar(255) NOT NULL,
  full_name varchar(255) NOT NULL,
  account_created_at timestamptz NOT NULL,
  account_status_at_archive varchar(32) NOT NULL,
  was_active boolean NOT NULL
)""")
    kept_hashes = ", ".join(f"pg_catalog.sha256(convert_to('{e}', 'UTF8'))" for e in KEPT_ACCOUNTS)
    op.execute(f"""CREATE TABLE public.retired_login_emails (
  email_sha256 bytea PRIMARY KEY CONSTRAINT ck_retired_login_emails_len CHECK (octet_length(email_sha256) = 32),
  reason varchar(32) NOT NULL CONSTRAINT ck_retired_login_emails_reason CHECK (reason IN ('archived', 'deleted', 'deleted_before_archival')),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_retired_login_emails_never_kept CHECK (email_sha256 NOT IN ({kept_hashes}))
)""")
    op.execute("INSERT INTO public.retired_login_emails (email_sha256, reason) VALUES "
               + ", ".join(f"(decode('{h}', 'hex'), 'deleted_before_archival')" for h in RETIRED_BEFORE_ARCHIVAL_SHA256))
    for t in ("archived_identities", "archived_identity_contacts", "retired_login_emails"):
        op.execute(f"CREATE TRIGGER trg_{t}_append_only BEFORE UPDATE OR DELETE ON public.{t} FOR EACH ROW EXECUTE FUNCTION public.training_append_only()")
    for t in ("identity_principals", "archived_identities", "archived_identity_contacts", "retired_login_emails"):
        op.execute(f"REVOKE ALL ON public.{t} FROM PUBLIC")
    # 4. login-table guards
    op.execute(CREATE_PRINCIPAL_FN)
    op.execute(RETIRED_GUARD_FN)
    op.execute(KEPT_GUARD_FN)
    op.execute(RETIRE_ON_DELETE_FN)
    op.execute("CREATE TRIGGER trg_users_10_retired_email_guard BEFORE INSERT OR UPDATE OF email ON public.users "
               "FOR EACH ROW EXECUTE FUNCTION public.users_retired_email_guard()")
    op.execute("CREATE TRIGGER trg_users_20_create_identity_principal BEFORE INSERT ON public.users "
               "FOR EACH ROW EXECUTE FUNCTION public.users_create_identity_principal()")
    op.execute("CREATE TRIGGER trg_users_30_kept_account_guard BEFORE UPDATE OR DELETE ON public.users "
               "FOR EACH ROW EXECUTE FUNCTION public.users_kept_account_guard()")
    op.execute("CREATE TRIGGER trg_users_40_retire_deleted_login_email AFTER DELETE ON public.users "
               "FOR EACH ROW EXECUTE FUNCTION public.users_retire_deleted_login_email()")
    for fn in USERS_TRIGGER_FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION public.{fn} FROM PUBLIC")
    # 5. deletion gate follows the principals; archival + provenance functions
    op.execute(assess_v3())
    op.execute(ARCHIVE_EXECUTE_FN)
    op.execute(ADMIN_ARCHIVE_FN)
    op.execute(OPERATOR_ARCHIVE_FN)
    op.execute(PROVENANCE_FN)
    for fn in NEW_FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM public.archived_identities) THEN
    RAISE EXCEPTION 'downgrade refused: archived identities exist (their login rows cannot be recreated); restore the pre-migration backup instead';
  END IF;
  IF EXISTS (SELECT 1 FROM public.retired_login_emails WHERE reason <> 'deleted_before_archival') THEN
    RAISE EXCEPTION 'downgrade refused: login e-mails were retired after this migration; dropping the list would let them register again';
  END IF;
END $$""")
    for fn in NEW_FUNCTIONS:
        op.execute(f"DROP FUNCTION IF EXISTS {fn}")
    op.execute(assess_v2())
    for trg in ("trg_users_10_retired_email_guard", "trg_users_20_create_identity_principal", "trg_users_30_kept_account_guard",
                "trg_users_40_retire_deleted_login_email"):
        op.execute(f"DROP TRIGGER IF EXISTS {trg} ON public.users")
    for fn in USERS_TRIGGER_FUNCTIONS:
        op.execute(f"DROP FUNCTION IF EXISTS public.{fn}")
    op.execute("DROP TABLE IF EXISTS public.retired_login_emails")
    op.execute("DROP TABLE IF EXISTS public.archived_identity_contacts")
    op.execute("DROP TABLE IF EXISTS public.archived_identities")
    op.execute("ALTER TABLE public.users DROP CONSTRAINT IF EXISTS fk_users_identity_principal")
    op.execute(REPOINT_TO_USERS)
    op.execute("DROP TABLE IF EXISTS public.identity_principals")
