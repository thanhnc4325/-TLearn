"""Admin AI Center (Master 3): append-only audit of Admin AI actions and a queue of evaluation requests. ADDITIVE ONLY: two new tables, no existing object is altered.

  ai_center_audit_events   append-only (UPDATE/DELETE/TRUNCATE refused by trigger). One row per important Admin action on datasets/jobs/evaluations/models, with
                           the acting Admin, the entity, an outcome ('ok' | 'rejected') and a small JSON detail. `idempotency_key` is UNIQUE when present, so a repeated
                           request (double click, client retry) cannot produce a second side effect: the second INSERT violates the index and the service replays the first result.
  ai_evaluation_requests   queue consumed by the operator-side evaluation runner (GPU host). The API only inserts / cancels; the runner moves queued -> running -> completed|failed
                           and records the produced ai_evaluation_runs. Identity columns are frozen by trigger, a finished request is immutable, rows are never deleted.

Parent: m4i9e1g3b5d7. Privilege policy (backend/db_roles/30_privilege_policy.sql): ai_center_audit_events = append_only, ai_evaluation_requests = mutable.
Downgrade refuses while either table holds rows (audit evidence is never removed by Alembic).
"""
from typing import Sequence, Union

from alembic import op

revision: str = "n5j0f2h4c6e8"
down_revision: Union[str, None] = "m4i9e1g3b5d7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

AUDIT = "ai_center_audit_events"
REQ = "ai_evaluation_requests"

CREATE_AUDIT = f"""
CREATE TABLE {AUDIT} (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts timestamptz NOT NULL DEFAULT now(),
  actor_user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  action varchar(48) NOT NULL,
  entity_type varchar(32) NOT NULL,
  entity_id varchar(64),
  outcome varchar(12) NOT NULL DEFAULT 'ok',
  idempotency_key varchar(80),
  detail jsonb NOT NULL DEFAULT '{{}}'::jsonb,
  CONSTRAINT ck_ai_center_audit_outcome CHECK (outcome IN ('ok','rejected')),
  CONSTRAINT ck_ai_center_audit_entity CHECK (entity_type IN ('dataset_version','training_job','evaluation_request','evaluation_run','model_version','registry'))
)"""
AUDIT_INDEXES = [
    f"CREATE UNIQUE INDEX uq_ai_center_audit_idem ON {AUDIT} (actor_user_id, action, idempotency_key) WHERE idempotency_key IS NOT NULL",
    f"CREATE INDEX ix_ai_center_audit_entity ON {AUDIT} (entity_type, entity_id, ts DESC)",
    f"CREATE INDEX ix_ai_center_audit_ts ON {AUDIT} (ts DESC)",
]
CREATE_REQ = f"""
CREATE TABLE {REQ} (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  requested_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  candidate_version_id uuid NOT NULL REFERENCES ai_model_versions(id) ON DELETE RESTRICT,
  baseline_version_id uuid NOT NULL REFERENCES ai_model_versions(id) ON DELETE RESTRICT,
  dataset_version_id uuid NOT NULL REFERENCES ai_dataset_versions(id) ON DELETE RESTRICT,
  split varchar(8) NOT NULL,
  eval_config jsonb NOT NULL,
  eval_config_sha256 varchar(64) NOT NULL,
  status varchar(12) NOT NULL DEFAULT 'queued',
  cancel_requested boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  heartbeat_at timestamptz,
  finished_at timestamptz,
  failure_reason text,
  candidate_run_id uuid REFERENCES ai_evaluation_runs(id) ON DELETE RESTRICT,
  baseline_run_id uuid REFERENCES ai_evaluation_runs(id) ON DELETE RESTRICT,
  CONSTRAINT ck_ai_eval_requests_status CHECK (status IN ('queued','running','completed','failed','cancelled')),
  CONSTRAINT ck_ai_eval_requests_split CHECK (split IN ('train','val','test')),
  CONSTRAINT ck_ai_eval_requests_distinct CHECK (candidate_version_id <> baseline_version_id),
  CONSTRAINT ck_ai_eval_requests_sha CHECK (eval_config_sha256 ~ '^[0-9a-f]{{64}}$')
)"""
REQ_INDEXES = [
    f"CREATE INDEX ix_ai_eval_requests_status ON {REQ} (status, created_at)",
    # one live request per candidate: a second request while one is queued/running would only create duplicate side effects
    f"CREATE UNIQUE INDEX uq_ai_eval_requests_live_candidate ON {REQ} (candidate_version_id) WHERE status IN ('queued','running')",
]
REQ_GUARD_FN = """
CREATE OR REPLACE FUNCTION ai_evaluation_requests_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'ai_evaluation_requests rows are never deleted' USING ERRCODE = 'integrity_constraint_violation'; END IF;
  IF OLD.status IN ('completed','failed','cancelled') THEN
    RAISE EXCEPTION 'a finished evaluation request is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.requested_by IS DISTINCT FROM OLD.requested_by OR NEW.candidate_version_id IS DISTINCT FROM OLD.candidate_version_id
     OR NEW.baseline_version_id IS DISTINCT FROM OLD.baseline_version_id OR NEW.dataset_version_id IS DISTINCT FROM OLD.dataset_version_id
     OR NEW.split IS DISTINCT FROM OLD.split OR NEW.eval_config IS DISTINCT FROM OLD.eval_config OR NEW.eval_config_sha256 IS DISTINCT FROM OLD.eval_config_sha256
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'the identity of an evaluation request is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.status <> OLD.status AND NOT ((OLD.status = 'queued' AND NEW.status IN ('running','cancelled'))
                                       OR (OLD.status = 'running' AND NEW.status IN ('completed','failed','cancelled'))) THEN
    RAISE EXCEPTION 'invalid evaluation request transition % -> %', OLD.status, NEW.status USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql"""
DOWNGRADE_CHECK = f"""
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM {AUDIT}) OR EXISTS (SELECT 1 FROM {REQ}) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of n5j0f2h4c6e8: {AUDIT} / {REQ} hold audit evidence. Nothing was changed.';
  END IF;
END $$"""


def upgrade() -> None:
    op.execute(CREATE_AUDIT)
    for stmt in AUDIT_INDEXES:
        op.execute(stmt)
    op.execute(f"CREATE TRIGGER {AUDIT}_guard BEFORE UPDATE OR DELETE ON {AUDIT} FOR EACH ROW EXECUTE FUNCTION ai_append_only_guard()")
    op.execute(f"CREATE TRIGGER {AUDIT}_no_truncate BEFORE TRUNCATE ON {AUDIT} FOR EACH STATEMENT EXECUTE FUNCTION ai_no_truncate_guard()")
    op.execute(CREATE_REQ)
    for stmt in REQ_INDEXES:
        op.execute(stmt)
    op.execute(REQ_GUARD_FN)
    op.execute(f"CREATE TRIGGER {REQ}_guard BEFORE UPDATE OR DELETE ON {REQ} FOR EACH ROW EXECUTE FUNCTION ai_evaluation_requests_guard()")
    op.execute(f"CREATE TRIGGER {REQ}_no_truncate BEFORE TRUNCATE ON {REQ} FOR EACH STATEMENT EXECUTE FUNCTION ai_no_truncate_guard()")


def downgrade() -> None:
    op.execute(f"LOCK TABLE {AUDIT} IN ACCESS EXCLUSIVE MODE")
    op.execute(f"LOCK TABLE {REQ} IN ACCESS EXCLUSIVE MODE")
    op.execute(DOWNGRADE_CHECK)
    op.execute(f"DROP TABLE {REQ}")
    op.execute("DROP FUNCTION ai_evaluation_requests_guard()")
    op.execute(f"DROP TABLE {AUDIT}")
