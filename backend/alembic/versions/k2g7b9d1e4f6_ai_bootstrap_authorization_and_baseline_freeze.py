"""AI registry hardening (Day 5M, migration strategy "Option C"): R-07 legacy-row precheck, R-02 bootstrap authorization, baseline freeze.

Revision ID: k2g7b9d1e4f6
Revises: j1f6a8b0d2e4
Create Date: 2026-11-13

NOT APPLIED to any shared database (dev / staging / UAT / production). Validated on isolated scratch databases only. i0e5f7a9c1d3 and j1f6a8b0d2e4 are
UNCHANGED (their manifest hashes are still valid); everything below is a NEW revision after them. A run `alembic upgrade head` from h9d4f6b8c3e5a executes
i0e5 -> j1f6 -> this revision in ONE transaction (env.py: transactional DDL), so a failure here rolls the two earlier revisions back as well.

What this revision does
  * R-07  The FIRST statement is a read-only precheck of every ai_model_versions row against the invariants the guard enforces only on UPDATE
          (evidence for evaluation_passed / approved / active, artifact digest, training lineage, legitimate bootstrap shape). A violating row stops the
          migration with the offending ids; the migration never retires, re-labels, fills in or deletes anything.
  * R-02  ai_bootstrap_authorizations: an append-only table in which an operator (a DB role that is NOT the application role) authorizes ONE bootstrap
          (model key + artifact reference + artifact digest). A BEFORE INSERT trigger on ai_model_versions consumes it, once, and refuses a bootstrap
          without a matching open authorization or without an active Admin as actor (app.actor_id == registered_by).
  * N-1   A bootstrap baseline is never "evaluated": a freeze trigger refuses any change to its evaluation status, evidence references, origin and baseline
          flag, and any move into registered / evaluating / evaluation_passed. Retirement (disabled / archived) and the existing re-enable path stay possible.
  * H4    Explicit privileges (only when the role split exists): the application role may only SELECT the authorization table; no role other than the
          authorizer may INSERT; the revoker may only update revoked_at/revoked_by.

downgrade() refuses (before any DDL, same transaction) when any authorization exists: authorizations are audit evidence; removing them is a separate, separately
approved procedure outside Alembic. There is no override flag.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "k2g7b9d1e4f6"
down_revision: Union[str, None] = "j1f6a8b0d2e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "ai_bootstrap_authorizations"
FUNCTIONS = ("ai_bootstrap_auth_guard", "ai_bootstrap_consume", "ai_bootstrap_row_freeze")

# --- R-07: first statement of upgrade(). Read-only. Collects EVERY violation (up to 10 are printed) and refuses with the row ids. ------------------------
R07_PRECHECK = r"""
DO $$
DECLARE
  r record; msg text; n int := 0; detail text := ''; legacy_bootstrap int;
BEGIN
  FOR r IN SELECT v.id, v.version_label, v.status::text AS status, v.origin::text AS origin, v.evaluation_status::text AS evaluation_status, v.bootstrap, v.is_baseline,
                  v.artifact_digest, v.artifact_sha256, v.passed_run_id, v.training_run_ref, v.dataset_version_ref, v.fingerprint, m.key AS model_key
             FROM ai_model_versions v JOIN ai_models m ON m.id = v.model_id ORDER BY v.registered_at, v.id LOOP
    msg := NULL;
    IF r.bootstrap THEN
      -- legitimate bootstrap shape (what the guard demands at INSERT): active, external, baseline, not evaluated, with digest, no evidence/lineage
      IF NOT (r.status = 'active' OR r.status IN ('disabled', 'archived')) THEN msg := 'bootstrap row must be active (or later retired), found ' || r.status;
      ELSIF r.origin <> 'external_pull' THEN msg := 'bootstrap row must be external_pull';
      ELSIF r.evaluation_status <> 'not_evaluated' THEN msg := 'bootstrap row must be not_evaluated, found ' || r.evaluation_status;
      ELSIF r.artifact_digest IS NULL THEN msg := 'bootstrap row has no artifact digest';
      ELSIF r.passed_run_id IS NOT NULL OR r.training_run_ref IS NOT NULL OR r.dataset_version_ref IS NOT NULL THEN msg := 'bootstrap row carries evidence/lineage references';
      END IF;
    ELSE
      IF r.status IN ('evaluation_passed', 'approved', 'active') THEN
        IF r.passed_run_id IS NULL THEN
          msg := r.status || ' without a passed evaluation run (evidence missing)';
        ELSIF r.artifact_digest IS NULL AND r.artifact_sha256 IS NULL THEN
          msg := r.status || ' without an artifact digest';
        ELSE
          BEGIN
            PERFORM ai_check_passed_run(r.id, r.fingerprint, r.artifact_digest, r.artifact_sha256, r.passed_run_id);
          EXCEPTION WHEN OTHERS THEN msg := r.status || ': ' || SQLERRM;
          END;
        END IF;
        IF msg IS NULL AND r.origin = 'training_output' AND (r.training_run_ref IS NULL OR r.dataset_version_ref IS NULL) THEN
          msg := r.status || ' training_output without its training job / dataset version';
        END IF;
      ELSIF r.status IN ('disabled', 'archived', 'rejected') THEN
        -- a retired row that WAS approved/active in its history must still carry the evidence it was approved with
        IF r.passed_run_id IS NULL AND EXISTS (SELECT 1 FROM ai_model_status_events e WHERE e.version_id = r.id AND e.to_status::text IN ('evaluation_passed', 'approved', 'active')) THEN
          msg := r.status || ' but its status history shows evaluation_passed/approved/active and no passed evaluation run is recorded';
        ELSIF r.passed_run_id IS NOT NULL THEN
          BEGIN
            PERFORM ai_check_passed_run(r.id, r.fingerprint, r.artifact_digest, r.artifact_sha256, r.passed_run_id);
          EXCEPTION WHEN OTHERS THEN msg := r.status || ': ' || SQLERRM;
          END;
        END IF;
      ELSIF r.status IN ('registered', 'evaluating') THEN  -- nothing may claim evaluation success yet
        IF r.evaluation_status = 'passed' AND r.passed_run_id IS NULL THEN msg := r.status || ' row claims evaluation_status=passed without a passed run';
        END IF;
      END IF;
    END IF;
    IF msg IS NOT NULL THEN
      n := n + 1;
      IF n <= 10 THEN detail := detail || format(E'\n  id=%s model=%s label=%s: %s', r.id, r.model_key, r.version_label, msg); END IF;
    END IF;
  END LOOP;
  IF n > 0 THEN
    RAISE EXCEPTION 'R-07 precheck failed: % ai_model_versions row(s) violate the evidence invariants (first 10 listed):%', n, detail
      USING ERRCODE = 'integrity_constraint_violation',
            HINT = 'Nothing was changed: this migration never retires, re-labels, fills in or deletes rows. Review the rows, remediate under a separately approved procedure, then re-run.';
  END IF;
  SELECT count(*) INTO legacy_bootstrap FROM ai_model_versions WHERE bootstrap;
  RAISE NOTICE 'R-07 precheck passed (% bootstrap row(s) pre-date R-02 and are accepted as they are)', legacy_bootstrap;
END $$;
"""

# --- R-02 table ----------------------------------------------------------------------------------------------------------------------------------------
CREATE_TABLE = """
CREATE TABLE ai_bootstrap_authorizations (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  model_key           varchar(255) NOT NULL CHECK (btrim(model_key) <> ''),
  artifact_ref        varchar(512) NOT NULL CHECK (btrim(artifact_ref) <> ''),
  artifact_digest     varchar(128) NOT NULL CHECK (artifact_digest ~ '^(sha256:)?[0-9a-f]{64}$'),
  approval_reference  varchar(255) NOT NULL CHECK (btrim(approval_reference) <> ''),
  operator_note       text NOT NULL CHECK (btrim(operator_note) <> ''),
  authorized_by       text NOT NULL DEFAULT session_user,
  authorized_at       timestamptz NOT NULL DEFAULT now(),
  consumed_at         timestamptz,
  consumed_version_id uuid REFERENCES ai_model_versions(id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED,
  consumed_by         text,
  consumed_actor      uuid,
  revoked_at          timestamptz,
  revoked_by          text,
  CONSTRAINT ck_ai_bootstrap_auth_not_both CHECK (NOT (consumed_at IS NOT NULL AND revoked_at IS NOT NULL)),
  CONSTRAINT ck_ai_bootstrap_auth_consumed CHECK ((consumed_at IS NULL) = (consumed_version_id IS NULL) AND (consumed_at IS NULL) = (consumed_actor IS NULL)),
  CONSTRAINT ck_ai_bootstrap_auth_revoked CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
);
"""
INDEXES = (
    "CREATE UNIQUE INDEX uq_ai_bootstrap_one_open ON ai_bootstrap_authorizations ((true)) WHERE consumed_at IS NULL AND revoked_at IS NULL",
    "CREATE UNIQUE INDEX uq_ai_bootstrap_consumed_version ON ai_bootstrap_authorizations (consumed_version_id) WHERE consumed_version_id IS NOT NULL",
)

GUARD_FN = """
CREATE OR REPLACE FUNCTION ai_bootstrap_auth_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'ai_bootstrap_authorizations is append-only (DELETE refused)' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.consumed_at IS NOT NULL OR NEW.revoked_at IS NOT NULL OR NEW.consumed_version_id IS NOT NULL OR NEW.consumed_by IS NOT NULL
       OR NEW.consumed_actor IS NOT NULL OR NEW.revoked_by IS NOT NULL THEN
      RAISE EXCEPTION 'a new bootstrap authorization must be open' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    NEW.authorized_by := session_user;   -- the database, not the caller, records who and when
    NEW.authorized_at := now();
    RETURN NEW;
  END IF;
  -- UPDATE: only the two set-once transitions of an OPEN row; every other column is frozen
  IF OLD.consumed_at IS NOT NULL OR OLD.revoked_at IS NOT NULL THEN
    RAISE EXCEPTION 'a closed bootstrap authorization is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF (to_jsonb(NEW) - 'consumed_at' - 'consumed_version_id' - 'consumed_by' - 'consumed_actor' - 'revoked_at' - 'revoked_by')
     IS DISTINCT FROM (to_jsonb(OLD) - 'consumed_at' - 'consumed_version_id' - 'consumed_by' - 'consumed_actor' - 'revoked_at' - 'revoked_by') THEN
    RAISE EXCEPTION 'only consumption or revocation may change an authorization' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.revoked_at IS NOT NULL THEN NEW.revoked_by := session_user; NEW.revoked_at := now(); END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

# SECURITY DEFINER: runs as the owner (tl_owner) so the application role never needs UPDATE on the authorization table. search_path is pinned.
CONSUME_FN = """
CREATE OR REPLACE FUNCTION ai_bootstrap_consume() RETURNS trigger AS $$
DECLARE a uuid; k text; actor_txt text; actor uuid;
BEGIN
  actor_txt := nullif(current_setting('app.actor_id', true), '');
  IF actor_txt IS NULL OR actor_txt !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
    RAISE EXCEPTION 'a bootstrap needs the authenticated Admin id (transaction setting app.actor_id)' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  actor := actor_txt::uuid;
  IF NEW.registered_by IS DISTINCT FROM actor THEN
    RAISE EXCEPTION 'the bootstrap actor must be the registering user' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = actor AND u.role::text = 'admin' AND u.is_active) THEN
    RAISE EXCEPTION 'the bootstrap actor is not an active Admin' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT key INTO k FROM public.ai_models WHERE id = NEW.model_id;
  SELECT id INTO a FROM public.ai_bootstrap_authorizations
   WHERE consumed_at IS NULL AND revoked_at IS NULL
     AND model_key = k AND artifact_ref = NEW.artifact_ref
     AND regexp_replace(artifact_digest, '^sha256:', '') = regexp_replace(NEW.artifact_digest, '^sha256:', '')
   FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'no open bootstrap authorization matches this model key, artifact reference and digest' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  UPDATE public.ai_bootstrap_authorizations
     SET consumed_at = now(), consumed_version_id = NEW.id, consumed_by = session_user, consumed_actor = actor
   WHERE id = a;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public;
"""

# N-1: a bootstrap baseline is never "evaluated". Separate trigger; ai_model_versions_guard() keeps its hash-reviewed text.
FREEZE_FN = """
CREATE OR REPLACE FUNCTION ai_bootstrap_row_freeze() RETURNS trigger AS $$
BEGIN
  IF NEW.evaluation_status::text <> 'not_evaluated' OR NEW.passed_run_id IS NOT NULL OR NEW.training_run_ref IS NOT NULL
     OR NEW.dataset_version_ref IS NOT NULL OR NOT NEW.is_baseline OR NEW.origin::text <> 'external_pull'
     OR NEW.status::text IN ('registered', 'evaluating', 'evaluation_passed') THEN
    RAISE EXCEPTION 'the bootstrap baseline is never evaluated: its evaluation status, evidence, lineage, origin, baseline flag and any evaluation-related status are frozen (register a normal version for an evaluated model)'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

# H4: explicit privileges. Without them the role split's default privileges would give the application SELECT/INSERT/UPDATE on this new table and
# let it authorize its own bootstrap. Roles that do not exist (single-superuser environments) are skipped; PUBLIC is always cleaned.
PRIVILEGES = """
DO $$
BEGIN
  EXECUTE 'REVOKE ALL ON ai_bootstrap_authorizations FROM PUBLIC';
  EXECUTE 'REVOKE ALL ON FUNCTION ai_bootstrap_consume() FROM PUBLIC';
  EXECUTE 'REVOKE ALL ON FUNCTION ai_bootstrap_auth_guard() FROM PUBLIC';
  EXECUTE 'REVOKE ALL ON FUNCTION ai_bootstrap_row_freeze() FROM PUBLIC';
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tl_app') THEN
    EXECUTE 'REVOKE ALL ON ai_bootstrap_authorizations FROM tl_app';
    EXECUTE 'GRANT SELECT ON ai_bootstrap_authorizations TO tl_app';
    EXECUTE 'REVOKE ALL ON FUNCTION ai_bootstrap_consume() FROM tl_app';
    EXECUTE 'REVOKE ALL ON FUNCTION ai_bootstrap_auth_guard() FROM tl_app';
    EXECUTE 'REVOKE ALL ON FUNCTION ai_bootstrap_row_freeze() FROM tl_app';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tl_bootstrap_authorizer') THEN
    EXECUTE 'REVOKE ALL ON ai_bootstrap_authorizations FROM tl_bootstrap_authorizer';
    EXECUTE 'GRANT SELECT, INSERT ON ai_bootstrap_authorizations TO tl_bootstrap_authorizer';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tl_bootstrap_revoker') THEN
    EXECUTE 'REVOKE ALL ON ai_bootstrap_authorizations FROM tl_bootstrap_revoker';
    EXECUTE 'GRANT SELECT ON ai_bootstrap_authorizations TO tl_bootstrap_revoker';
    EXECUTE 'GRANT UPDATE (revoked_at, revoked_by) ON ai_bootstrap_authorizations TO tl_bootstrap_revoker';
  END IF;
END $$;
"""

DOWNGRADE_CHECK = """
DO $$
DECLARE n bigint;
BEGIN
  SELECT count(*) INTO n FROM ai_bootstrap_authorizations;
  IF n > 0 THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of k2g7b9d1e4f6: % bootstrap authorization(s) exist (audit evidence). Nothing was changed. Export them and remove them only under a separate approved procedure outside Alembic.', n
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
END $$;
"""


def upgrade() -> None:
    op.execute(R07_PRECHECK.strip())  # R-07: first statement, read-only, fail-closed
    op.execute(CREATE_TABLE.strip())
    for ddl in INDEXES:
        op.execute(ddl)
    op.execute(GUARD_FN.strip())
    op.execute(f"CREATE TRIGGER ai_bootstrap_auth_guard BEFORE INSERT OR UPDATE OR DELETE ON {TABLE} FOR EACH ROW EXECUTE FUNCTION ai_bootstrap_auth_guard()")
    op.execute(f"CREATE TRIGGER {TABLE}_no_truncate BEFORE TRUNCATE ON {TABLE} FOR EACH STATEMENT EXECUTE FUNCTION ai_no_truncate_guard()")
    op.execute(CONSUME_FN.strip())
    op.execute("CREATE TRIGGER ai_model_versions_bootstrap_consume BEFORE INSERT ON ai_model_versions FOR EACH ROW WHEN (NEW.bootstrap) EXECUTE FUNCTION ai_bootstrap_consume()")
    op.execute(FREEZE_FN.strip())
    op.execute("CREATE TRIGGER ai_model_versions_bootstrap_row_freeze BEFORE UPDATE ON ai_model_versions FOR EACH ROW WHEN (OLD.bootstrap) EXECUTE FUNCTION ai_bootstrap_row_freeze()")
    op.execute(PRIVILEGES.strip())


def downgrade() -> None:
    op.execute(f"LOCK TABLE ai_model_versions, {TABLE} IN ACCESS EXCLUSIVE MODE")
    op.execute(DOWNGRADE_CHECK.strip())  # refuse BEFORE any DDL; the whole migration run is one transaction
    op.execute("DROP TRIGGER IF EXISTS ai_model_versions_bootstrap_row_freeze ON ai_model_versions")
    op.execute("DROP TRIGGER IF EXISTS ai_model_versions_bootstrap_consume ON ai_model_versions")
    op.execute(f"DROP TABLE {TABLE}")
    for fn in FUNCTIONS:
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
