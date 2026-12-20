"""Runner audit integrity (Master 4 closure): an append-only event log of EVERY transition of the evaluation and resume request queues, written by the database itself. ADDITIVE ONLY.

Why a trigger: the request rows carry only the CURRENT state (the next transition overwrites phase / lease / last_error). With an AFTER UPDATE trigger on both queues, a transition cannot happen
without its event (same transaction), whichever code path performs it (runner, stale-lease recovery, Admin cancel, an operator with psql), and a runner cannot "forget" or rewrite one.
  * table ai_runner_audit_events: append-only (UPDATE / DELETE / TRUNCATE refused by trigger), the application role gets SELECT only (policy class read_only): rows are written exclusively by the
    SECURITY DEFINER trigger function ai_runner_audit_event() (owned by the schema owner, search_path pinned);
  * actor identity is mandatory and stable: `system:evaluation-runner`, `system:resume-runner`, or `admin:<uuid>` (an Admin cancelling a queued request). A transition without an actor setting
    (transaction-local `app.runner_actor` / `app.actor_id`) is REFUSED, and the CHECK constraint refuses any other actor string; `instance` records the lease owner / host process;
  * every event carries queue, request id, job id (parent job; child job when created), candidate / baseline model version and fingerprint, the digest in force (candidate artifact sha256 or the
    verified checkpoint sha256), from/to status, phase, attempt, timestamp and a small JSON payload (no model text, no paths);
  * duplicates are impossible by construction: UNIQUE (queue, request_id, attempt, event_type) and the trigger inserts with ON CONFLICT DO NOTHING (a repeated identical transition adds nothing).
Event types: claimed, phase:<name>, cancel_requested, retry_wait, lease_expired_requeued, completed, failed, timed_out, cancelled.
Parent: o6k1g3i5d7f9. Downgrade refuses while any event exists (audit evidence is never removed by Alembic).
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p7l2h4j6e8g0"
down_revision: Union[str, None] = "o6k1g3i5d7f9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

T = "ai_runner_audit_events"

CREATE = f"""
CREATE TABLE {T} (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  ts timestamptz NOT NULL DEFAULT now(),
  actor varchar(64) NOT NULL,
  instance varchar(80),
  queue varchar(12) NOT NULL,
  request_id uuid NOT NULL,
  event_type varchar(40) NOT NULL,
  from_status varchar(12),
  to_status varchar(12) NOT NULL,
  phase varchar(24),
  attempt integer NOT NULL,
  job_id uuid,
  child_job_id uuid,
  model_version_id uuid,
  baseline_version_id uuid,
  model_fingerprint varchar(64),
  digest varchar(128),
  digest_kind varchar(24),
  payload jsonb NOT NULL DEFAULT '{{}}'::jsonb,
  CONSTRAINT ck_ai_runner_audit_actor CHECK (actor ~ '^(system:(evaluation|resume)-runner|admin:[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}})$'),
  CONSTRAINT ck_ai_runner_audit_queue CHECK (queue IN ('evaluation','resume')),
  CONSTRAINT ck_ai_runner_audit_status CHECK (to_status IN ('queued','running','completed','failed','cancelled')),
  CONSTRAINT ck_ai_runner_audit_digest_kind CHECK (digest_kind IS NULL OR digest_kind IN ('artifact_sha256','artifact_digest','checkpoint_sha256'))
)"""
INDEXES = [
    f"CREATE UNIQUE INDEX uq_ai_runner_audit_once ON {T} (queue, request_id, attempt, event_type)",
    f"CREATE INDEX ix_ai_runner_audit_request ON {T} (queue, request_id, id)",
    f"CREATE INDEX ix_ai_runner_audit_ts ON {T} (ts DESC)",
]
FN = f"""
CREATE OR REPLACE FUNCTION ai_runner_audit_event() RETURNS trigger AS $$
DECLARE
  q text := TG_ARGV[0];
  actor text; inst text; ev text; admin_id text;
  v_model uuid; v_base uuid; v_fp text; v_job uuid; v_child uuid; v_digest text; v_kind text;
BEGIN
  IF NEW.status IS NOT DISTINCT FROM OLD.status AND NEW.phase IS NOT DISTINCT FROM OLD.phase AND NEW.cancel_requested IS NOT DISTINCT FROM OLD.cancel_requested THEN
    RETURN NEW;                                   -- heartbeat / lease renewal only: not a transition
  END IF;
  actor := nullif(current_setting('app.runner_actor', true), '');
  admin_id := nullif(current_setting('app.actor_id', true), '');
  IF actor IS NULL AND admin_id IS NOT NULL THEN actor := 'admin:' || admin_id; END IF;
  IF actor IS NULL THEN
    RAISE EXCEPTION 'a % request transition needs an actor (transaction setting app.runner_actor or app.actor_id)', q USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  inst := nullif(current_setting('app.runner_instance', true), '');
  IF NEW.status <> OLD.status THEN
    ev := CASE
      WHEN OLD.status = 'queued' AND NEW.status = 'running' THEN 'claimed'
      WHEN NEW.status = 'completed' THEN 'completed'
      WHEN NEW.status = 'failed' THEN CASE WHEN NEW.failure_reason = 'timed_out' THEN 'timed_out' ELSE 'failed' END
      WHEN NEW.status = 'cancelled' THEN 'cancelled'
      WHEN OLD.status = 'running' AND NEW.status = 'queued' THEN CASE WHEN NEW.last_error = 'lease_expired' THEN 'lease_expired_requeued' ELSE 'retry_wait' END
      ELSE 'transition' END;
  ELSIF NEW.phase IS DISTINCT FROM OLD.phase THEN
    ev := 'phase:' || NEW.phase;
  ELSE
    ev := 'cancel_requested';
  END IF;
  IF q = 'evaluation' THEN
    v_model := NEW.candidate_version_id; v_base := NEW.baseline_version_id;
    SELECT fingerprint, coalesce(artifact_sha256, artifact_digest), CASE WHEN artifact_sha256 IS NOT NULL THEN 'artifact_sha256' ELSE 'artifact_digest' END, training_run_ref
      INTO v_fp, v_digest, v_kind, v_job FROM public.ai_model_versions WHERE id = NEW.candidate_version_id;
    IF NEW.actual_candidate_digest IS NOT NULL THEN v_digest := NEW.actual_candidate_digest; END IF;
  ELSE
    v_job := NEW.parent_job_id; v_child := NEW.child_job_id; v_digest := NEW.checkpoint_sha256; v_kind := CASE WHEN NEW.checkpoint_sha256 IS NULL THEN NULL ELSE 'checkpoint_sha256' END;
  END IF;
  INSERT INTO public.{T} (actor, instance, queue, request_id, event_type, from_status, to_status, phase, attempt, job_id, child_job_id, model_version_id, baseline_version_id, model_fingerprint,
                          digest, digest_kind, payload)
  VALUES (actor, inst, q, NEW.id, ev, OLD.status, NEW.status, NEW.phase, NEW.attempt, v_job, v_child, v_model, v_base, v_fp, v_digest, v_kind,
          jsonb_build_object('from_phase', OLD.phase, 'max_attempts', NEW.max_attempts, 'lease_owner', coalesce(NEW.lease_owner, OLD.lease_owner), 'last_error', NEW.last_error,
                             'failure_reason', NEW.failure_reason, 'next_attempt_at', NEW.next_attempt_at, 'cancel_requested', NEW.cancel_requested))
  ON CONFLICT (queue, request_id, attempt, event_type) DO NOTHING;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public"""
DOWNGRADE_CHECK = f"""
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM {T}) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of p7l2h4j6e8g0: {T} holds audit evidence. Nothing was changed.';
  END IF;
END $$"""


def upgrade() -> None:
    op.execute(CREATE)
    for stmt in INDEXES:
        op.execute(stmt)
    op.execute(f"CREATE TRIGGER {T}_guard BEFORE UPDATE OR DELETE ON {T} FOR EACH ROW EXECUTE FUNCTION ai_append_only_guard()")
    op.execute(f"CREATE TRIGGER {T}_no_truncate BEFORE TRUNCATE ON {T} FOR EACH STATEMENT EXECUTE FUNCTION ai_no_truncate_guard()")
    op.execute(FN)
    op.execute("CREATE TRIGGER ai_evaluation_requests_audit AFTER UPDATE ON ai_evaluation_requests FOR EACH ROW EXECUTE FUNCTION ai_runner_audit_event('evaluation')")
    op.execute("CREATE TRIGGER ai_training_resume_requests_audit AFTER UPDATE ON ai_training_resume_requests FOR EACH ROW EXECUTE FUNCTION ai_runner_audit_event('resume')")


def downgrade() -> None:
    op.execute(f"LOCK TABLE {T} IN ACCESS EXCLUSIVE MODE")
    op.execute(DOWNGRADE_CHECK)
    op.execute("DROP TRIGGER ai_training_resume_requests_audit ON ai_training_resume_requests")
    op.execute("DROP TRIGGER ai_evaluation_requests_audit ON ai_evaluation_requests")
    op.execute("DROP FUNCTION ai_runner_audit_event()")
    op.execute(f"DROP TABLE {T}")
