"""AI request runners (Master 4): lease/attempt columns on the evaluation request queue and a queue of training resume requests. ADDITIVE ONLY.

The existing state machine of ai_evaluation_requests (queued -> running -> completed | failed | cancelled, cancel_requested, heartbeat_at) is EXTENDED, not duplicated:
  * new columns: phase, attempt, max_attempts, lease_owner, lease_expires_at, next_attempt_at, last_error, actual_candidate_digest, actual_baseline_digest, result_summary;
  * the guard function is replaced so that (a) a claim (queued -> running) must set an unexpired lease and increment `attempt` by exactly one, within max_attempts,
    (b) a failed attempt may return to `queued` ("retry wait": next_attempt_at set, lease cleared, attempt NOT reset) only while attempts remain,
    (c) while running only phase / heartbeat / lease expiry / last_error may change, (d) max_attempts and every identity column stay immutable, finished rows stay immutable.
New table ai_training_resume_requests uses the same vocabulary (queued/running/completed/failed/cancelled + phase) and the same lease columns: the request carries the resume
of ONE failed/cancelled parent job from ONE recorded checkpoint step; the runner validates the checkpoint with the trainer's own code and enqueues the child job; it never trains.
Mapping of the lifecycle names asked for in the brief: PENDING = queued/pending, CLAIMED = running/claimed, RUNNING|VALIDATING_CHECKPOINT = running/<phase>, QUEUED (child job) = running/child_enqueued,
SUCCEEDED = completed, FAILED = failed, RETRY_WAIT = queued with next_attempt_at in the future and attempt > 0, CANCELLED = cancelled, TIMED_OUT = failed with failure_reason 'timed_out'.
Privilege policy: ai_training_resume_requests = mutable (backend/db_roles/30 and 40). Parent: n5j0f2h4c6e8. Downgrade refuses while any resume request exists or any evaluation request used the new columns.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "o6k1g3i5d7f9"
down_revision: Union[str, None] = "n5j0f2h4c6e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EVAL = "ai_evaluation_requests"
RES = "ai_training_resume_requests"

ADD_EVAL_COLUMNS = [
    f"ALTER TABLE {EVAL} ADD COLUMN phase varchar(24) NOT NULL DEFAULT 'pending'",
    f"ALTER TABLE {EVAL} ADD COLUMN attempt integer NOT NULL DEFAULT 0",
    f"ALTER TABLE {EVAL} ADD COLUMN max_attempts integer NOT NULL DEFAULT 2",
    f"ALTER TABLE {EVAL} ADD COLUMN lease_owner varchar(80)",
    f"ALTER TABLE {EVAL} ADD COLUMN lease_expires_at timestamptz",
    f"ALTER TABLE {EVAL} ADD COLUMN next_attempt_at timestamptz",
    f"ALTER TABLE {EVAL} ADD COLUMN last_error varchar(200)",
    f"ALTER TABLE {EVAL} ADD COLUMN actual_candidate_digest varchar(128)",
    f"ALTER TABLE {EVAL} ADD COLUMN actual_baseline_digest varchar(128)",
    f"ALTER TABLE {EVAL} ADD COLUMN result_summary jsonb",
    f"ALTER TABLE {EVAL} ADD CONSTRAINT ck_ai_eval_requests_attempts CHECK (attempt >= 0 AND max_attempts BETWEEN 1 AND 5 AND attempt <= max_attempts)",
    f"ALTER TABLE {EVAL} ADD CONSTRAINT ck_ai_eval_requests_phase CHECK (phase IN ('pending','claimed','verifying','running','recording','done','failed'))",
    f"ALTER TABLE {EVAL} ADD CONSTRAINT ck_ai_eval_requests_lease CHECK (status <> 'running' OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL))",
]

CREATE_RES = f"""
CREATE TABLE {RES} (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  requested_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  parent_job_id uuid NOT NULL REFERENCES ai_training_jobs(id) ON DELETE RESTRICT,
  resume_from_step integer NOT NULL,
  status varchar(12) NOT NULL DEFAULT 'queued',
  phase varchar(24) NOT NULL DEFAULT 'pending',
  cancel_requested boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  heartbeat_at timestamptz,
  finished_at timestamptz,
  attempt integer NOT NULL DEFAULT 0,
  max_attempts integer NOT NULL DEFAULT 2,
  lease_owner varchar(80),
  lease_expires_at timestamptz,
  next_attempt_at timestamptz,
  failure_reason text,
  last_error varchar(200),
  checkpoint_sha256 varchar(64),
  child_job_id uuid REFERENCES ai_training_jobs(id) ON DELETE RESTRICT,
  CONSTRAINT ck_ai_resume_requests_status CHECK (status IN ('queued','running','completed','failed','cancelled')),
  CONSTRAINT ck_ai_resume_requests_phase CHECK (phase IN ('pending','claimed','validating_checkpoint','child_enqueued','done','failed')),
  CONSTRAINT ck_ai_resume_requests_step CHECK (resume_from_step >= 1),
  CONSTRAINT ck_ai_resume_requests_attempts CHECK (attempt >= 0 AND max_attempts BETWEEN 1 AND 5 AND attempt <= max_attempts),
  CONSTRAINT ck_ai_resume_requests_lease CHECK (status <> 'running' OR (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL)),
  CONSTRAINT ck_ai_resume_requests_done CHECK (status <> 'completed' OR (child_job_id IS NOT NULL AND checkpoint_sha256 ~ '^[0-9a-f]{{64}}$')),
  CONSTRAINT ck_ai_resume_requests_sha CHECK (checkpoint_sha256 IS NULL OR checkpoint_sha256 ~ '^[0-9a-f]{{64}}$')
)"""
RES_INDEXES = [
    f"CREATE INDEX ix_ai_resume_requests_status ON {RES} (status, next_attempt_at, created_at)",
    # one live request per parent job: a second request while one is queued/running would only create duplicate children
    f"CREATE UNIQUE INDEX uq_ai_resume_requests_live_parent ON {RES} (parent_job_id) WHERE status IN ('queued','running')",
    # a child job is the product of exactly one request
    f"CREATE UNIQUE INDEX uq_ai_resume_requests_child ON {RES} (child_job_id) WHERE child_job_id IS NOT NULL",
]

# the common lifecycle rules, written once and spliced into both guard functions
COMMON = """
  IF OLD.status IN ('completed','failed','cancelled') THEN
    RAISE EXCEPTION 'a finished request is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.max_attempts IS DISTINCT FROM OLD.max_attempts THEN
    RAISE EXCEPTION 'max_attempts is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.status = OLD.status THEN
    IF NEW.attempt IS DISTINCT FROM OLD.attempt THEN
      RAISE EXCEPTION 'attempt changes only when a request is claimed' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF OLD.status = 'running' AND NEW.lease_owner IS DISTINCT FROM OLD.lease_owner THEN
      RAISE EXCEPTION 'the lease owner of a running request cannot change' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  ELSIF OLD.status = 'queued' AND NEW.status = 'running' THEN
    IF OLD.cancel_requested THEN
      RAISE EXCEPTION 'a cancelled-requested request cannot be claimed' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.attempt <> OLD.attempt + 1 OR NEW.lease_owner IS NULL OR NEW.lease_expires_at IS NULL OR NEW.lease_expires_at <= now() THEN
      RAISE EXCEPTION 'a claim must increment attempt by one and set an unexpired lease' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  ELSIF OLD.status = 'queued' AND NEW.status = 'cancelled' THEN
    NULL;
  ELSIF OLD.status = 'running' AND NEW.status IN ('completed','failed','cancelled') THEN
    IF NEW.attempt <> OLD.attempt THEN RAISE EXCEPTION 'attempt cannot change when a request finishes' USING ERRCODE = 'integrity_constraint_violation'; END IF;
  ELSIF OLD.status = 'running' AND NEW.status = 'queued' THEN
    IF NEW.attempt <> OLD.attempt OR NEW.attempt >= NEW.max_attempts OR NEW.next_attempt_at IS NULL OR NEW.lease_owner IS NOT NULL OR NEW.lease_expires_at IS NOT NULL THEN
      RAISE EXCEPTION 'a retry needs attempts left, a next_attempt_at, a cleared lease and an unchanged attempt count' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  ELSE
    RAISE EXCEPTION 'invalid request transition % -> %', OLD.status, NEW.status USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
"""
EVAL_GUARD = f"""
CREATE OR REPLACE FUNCTION ai_evaluation_requests_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'ai_evaluation_requests rows are never deleted' USING ERRCODE = 'integrity_constraint_violation'; END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.requested_by IS DISTINCT FROM OLD.requested_by OR NEW.candidate_version_id IS DISTINCT FROM OLD.candidate_version_id
     OR NEW.baseline_version_id IS DISTINCT FROM OLD.baseline_version_id OR NEW.dataset_version_id IS DISTINCT FROM OLD.dataset_version_id
     OR NEW.split IS DISTINCT FROM OLD.split OR NEW.eval_config IS DISTINCT FROM OLD.eval_config OR NEW.eval_config_sha256 IS DISTINCT FROM OLD.eval_config_sha256
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'the identity of an evaluation request is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
{COMMON}
END; $$ LANGUAGE plpgsql"""
EVAL_GUARD_PREVIOUS = """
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
RES_GUARD = f"""
CREATE OR REPLACE FUNCTION ai_training_resume_requests_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'ai_training_resume_requests rows are never deleted' USING ERRCODE = 'integrity_constraint_violation'; END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.requested_by IS DISTINCT FROM OLD.requested_by OR NEW.parent_job_id IS DISTINCT FROM OLD.parent_job_id
     OR NEW.resume_from_step IS DISTINCT FROM OLD.resume_from_step OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'the identity of a resume request is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.checkpoint_sha256 IS NOT NULL AND NEW.checkpoint_sha256 IS DISTINCT FROM OLD.checkpoint_sha256 THEN
    RAISE EXCEPTION 'the verified checkpoint digest is write-once' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
{COMMON}
END; $$ LANGUAGE plpgsql"""
DOWNGRADE_CHECK = f"""
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM {RES}) OR EXISTS (SELECT 1 FROM {EVAL} WHERE attempt > 0 OR result_summary IS NOT NULL OR actual_candidate_digest IS NOT NULL OR lease_owner IS NOT NULL) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of o6k1g3i5d7f9: runner evidence exists ({RES} / {EVAL} attempts and results). Nothing was changed.';
  END IF;
END $$"""


def upgrade() -> None:
    for stmt in ADD_EVAL_COLUMNS:
        op.execute(stmt)
    op.execute(EVAL_GUARD)
    op.execute(CREATE_RES)
    for stmt in RES_INDEXES:
        op.execute(stmt)
    op.execute(RES_GUARD)
    op.execute(f"CREATE TRIGGER {RES}_guard BEFORE UPDATE OR DELETE ON {RES} FOR EACH ROW EXECUTE FUNCTION ai_training_resume_requests_guard()")
    op.execute(f"CREATE TRIGGER {RES}_no_truncate BEFORE TRUNCATE ON {RES} FOR EACH STATEMENT EXECUTE FUNCTION ai_no_truncate_guard()")


def downgrade() -> None:
    op.execute(f"LOCK TABLE {EVAL} IN ACCESS EXCLUSIVE MODE")
    op.execute(f"LOCK TABLE {RES} IN ACCESS EXCLUSIVE MODE")
    op.execute(DOWNGRADE_CHECK)
    op.execute(f"DROP TABLE {RES}")
    op.execute("DROP FUNCTION ai_training_resume_requests_guard()")
    op.execute(EVAL_GUARD_PREVIOUS)
    for c in ("ck_ai_eval_requests_lease", "ck_ai_eval_requests_phase", "ck_ai_eval_requests_attempts"):
        op.execute(f"ALTER TABLE {EVAL} DROP CONSTRAINT {c}")
    for col in ("result_summary", "actual_baseline_digest", "actual_candidate_digest", "last_error", "next_attempt_at", "lease_expires_at", "lease_owner", "max_attempts", "attempt", "phase"):
        op.execute(f"ALTER TABLE {EVAL} DROP COLUMN {col}")
