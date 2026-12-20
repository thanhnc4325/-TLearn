"""Speaking evaluation run kinds, re-score results and execution correlation (production program, migration M4). NOT APPLIED ANYWHERE.

Design approved by the owner; EXECUTION is NOT approved (not even on scratch). Parent: k2g7b9d1e4f6. i0e5f7a9c1d3, j1f6a8b0d2e4 and k2g7b9d1e4f6 are UNCHANGED.

Why (verified against i0e5): speaking_evaluation_runs has the model identity, prompt/schema hashes, fallback facts and a status, but
  (a) no place for the evaluation a run PRODUCED (the official one lives in speaking_submissions.evaluation and must never be overwritten by a re-score),
  (b) no run kind, so a Student original, a Teacher self-score and a Teacher re-score of someone else's submission are indistinguishable,
  (c) a unique index allowing ONE live (in_progress/completed) run per submission, which makes a second run (re-score) impossible,
  (d) no execution correlation id and no record of the quota charge.

What this revision does (additive; no row of any existing table is modified):
  * ADD COLUMN run_kind ('original' | 'teacher_self' | 'teacher_rescore', default 'original'), evaluation JSONB, correlation_id UUID (unique, default gen_random_uuid()),
    serving_contract_hash, quota_charged, quota_refunded.
  * Replaces the one-live-run index by: one live PRIMARY run (original / teacher_self) per submission, and at most one IN-PROGRESS re-score per (submission, initiator);
    completed re-scores are unlimited and each is its own row. Two history indexes.
  * Adds an INSERT guard: a primary run must belong to the submission owner (original = student owner, teacher_self = teacher owner); a re-score must be initiated by an
    ACTIVE teacher/admin who is NOT the submission owner. (Course/enrolment authorisation is application logic and is not duplicated here.)
  * Replaces speaking_evaluation_runs_guard() so the new identity columns are frozen from INSERT like the existing serving decision; the produced evaluation can be set
    only while the run is in progress (finished rows stay immutable, as in i0e5).
Downgrade REFUSES (before any DDL) while any run of another kind, any produced evaluation, contract hash or quota record exists, so it cannot destroy re-score history;
otherwise it restores the i0e5 index and guard byte-for-byte and drops the columns.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "l3h8d0f2a4c6"
down_revision: Union[str, None] = "k2g7b9d1e4f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

T = "speaking_evaluation_runs"

ADD_COLUMNS = [
    f"ALTER TABLE {T} ADD COLUMN run_kind varchar(24) NOT NULL DEFAULT 'original'",
    f"ALTER TABLE {T} ADD COLUMN evaluation jsonb",
    f"ALTER TABLE {T} ADD COLUMN correlation_id uuid NOT NULL DEFAULT gen_random_uuid()",
    f"ALTER TABLE {T} ADD COLUMN serving_contract_hash varchar(64)",
    f"ALTER TABLE {T} ADD COLUMN quota_charged boolean NOT NULL DEFAULT false",
    f"ALTER TABLE {T} ADD COLUMN quota_refunded boolean NOT NULL DEFAULT false",
]
CONSTRAINTS = [
    f"ALTER TABLE {T} ADD CONSTRAINT ck_speaking_evaluation_runs_run_kind CHECK (run_kind IN ('original','teacher_self','teacher_rescore'))",
    f"ALTER TABLE {T} ADD CONSTRAINT ck_speaking_evaluation_runs_contract_hash CHECK (serving_contract_hash IS NULL OR serving_contract_hash ~ '^[0-9a-f]{{64}}$')",
    f"ALTER TABLE {T} ADD CONSTRAINT ck_speaking_evaluation_runs_rescore_result CHECK (run_kind <> 'teacher_rescore' OR status <> 'completed' OR evaluation IS NOT NULL)",
    f"ALTER TABLE {T} ADD CONSTRAINT ck_speaking_evaluation_runs_rescore_initiator CHECK (run_kind <> 'teacher_rescore' OR user_id IS NOT NULL)",
    f"ALTER TABLE {T} ADD CONSTRAINT ck_speaking_evaluation_runs_quota CHECK (NOT quota_refunded OR quota_charged)",
]
INDEXES_UP = [
    "DROP INDEX uq_speaking_evaluation_runs_live_submission",
    f"CREATE UNIQUE INDEX uq_speaking_evaluation_runs_correlation ON {T} (correlation_id)",
    f"CREATE UNIQUE INDEX uq_speaking_evaluation_runs_live_primary ON {T} (submission_id) WHERE status IN ('in_progress','completed') AND run_kind IN ('original','teacher_self')",
    f"CREATE UNIQUE INDEX uq_speaking_evaluation_runs_inflight_rescore ON {T} (submission_id, user_id) WHERE run_kind = 'teacher_rescore' AND status = 'in_progress'",
    f"CREATE INDEX ix_speaking_evaluation_runs_initiator_history ON {T} (user_id, created_at DESC)",
    f"CREATE INDEX ix_speaking_evaluation_runs_submission_kind ON {T} (submission_id, run_kind, created_at DESC)",
]

IDENTITY_FN = """
CREATE OR REPLACE FUNCTION speaking_evaluation_runs_identity_guard() RETURNS trigger AS $$
DECLARE owner_id uuid; owner_role text; init_role text; init_active boolean;
BEGIN
  SELECT s.user_id INTO owner_id FROM public.speaking_submissions s WHERE s.id = NEW.submission_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'speaking_evaluation_runs: unknown submission' USING ERRCODE = 'foreign_key_violation';
  END IF;
  IF NEW.run_kind IN ('original', 'teacher_self') THEN
    IF NEW.user_id IS DISTINCT FROM owner_id THEN
      RAISE EXCEPTION 'a primary evaluation run must belong to the submission owner' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT u.role::text INTO owner_role FROM public.users u WHERE u.id = owner_id;
    IF (NEW.run_kind = 'original' AND owner_role IS DISTINCT FROM 'student') OR (NEW.run_kind = 'teacher_self' AND owner_role IS DISTINCT FROM 'teacher') THEN
      RAISE EXCEPTION 'run_kind % does not match the role of the submission owner', NEW.run_kind USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  ELSE
    IF NEW.user_id IS NULL OR NEW.user_id = owner_id THEN
      RAISE EXCEPTION 'a re-score must be initiated by someone other than the submission owner' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT u.role::text, u.is_active INTO init_role, init_active FROM public.users u WHERE u.id = NEW.user_id;
    IF init_role IS NULL OR init_role NOT IN ('teacher', 'admin') OR NOT init_active THEN
      RAISE EXCEPTION 'a re-score must be initiated by an active teacher or admin' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql;
"""

NEW_GUARD_FN = """
CREATE OR REPLACE FUNCTION speaking_evaluation_runs_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'speaking_evaluation_runs rows cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.status IN ('completed','failed') THEN
    RAISE EXCEPTION 'a finished speaking_evaluation_runs row is immutable (corrections must be separate, audited records)'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.submission_id IS DISTINCT FROM OLD.submission_id OR NEW.user_id IS DISTINCT FROM OLD.user_id
     OR NEW.requested_model_version_id IS DISTINCT FROM OLD.requested_model_version_id OR NEW.model_option_id IS DISTINCT FROM OLD.model_option_id
     OR NEW.prompt_profile IS DISTINCT FROM OLD.prompt_profile OR NEW.prompt_hash IS DISTINCT FROM OLD.prompt_hash
     OR NEW.serialization_version IS DISTINCT FROM OLD.serialization_version OR NEW.schema_hash IS DISTINCT FROM OLD.schema_hash
     OR NEW.generation_options IS DISTINCT FROM OLD.generation_options OR NEW.created_at IS DISTINCT FROM OLD.created_at
     OR NEW.run_kind IS DISTINCT FROM OLD.run_kind OR NEW.correlation_id IS DISTINCT FROM OLD.correlation_id
     OR NEW.serving_contract_hash IS DISTINCT FROM OLD.serving_contract_hash THEN
    RAISE EXCEPTION 'the serving decision recorded at request creation is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF (OLD.actual_model_ref IS NOT NULL AND NEW.actual_model_ref IS DISTINCT FROM OLD.actual_model_ref)
     OR (OLD.actual_model_digest IS NOT NULL AND NEW.actual_model_digest IS DISTINCT FROM OLD.actual_model_digest)
     OR (OLD.actual_model_version_id IS NOT NULL AND NEW.actual_model_version_id IS DISTINCT FROM OLD.actual_model_version_id)
     OR (OLD.fallback_reason IS NOT NULL AND NEW.fallback_reason IS DISTINCT FROM OLD.fallback_reason)
     OR (OLD.fallback_used AND NOT NEW.fallback_used)
     OR (OLD.evaluation IS NOT NULL AND NEW.evaluation IS DISTINCT FROM OLD.evaluation)
     OR (OLD.quota_charged AND NOT NEW.quota_charged) THEN
    RAISE EXCEPTION 'the actual model, fallback, produced evaluation and quota facts are set once and cannot be changed' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql;
"""

# byte-for-byte the function created by i0e5f7a9c1d3 (restored by downgrade)
ORIGINAL_GUARD_FN = """
CREATE OR REPLACE FUNCTION speaking_evaluation_runs_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'speaking_evaluation_runs rows cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.status IN ('completed','failed') THEN
    RAISE EXCEPTION 'a finished speaking_evaluation_runs row is immutable (corrections must be separate, audited records)'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.submission_id IS DISTINCT FROM OLD.submission_id OR NEW.user_id IS DISTINCT FROM OLD.user_id
     OR NEW.requested_model_version_id IS DISTINCT FROM OLD.requested_model_version_id OR NEW.model_option_id IS DISTINCT FROM OLD.model_option_id
     OR NEW.prompt_profile IS DISTINCT FROM OLD.prompt_profile OR NEW.prompt_hash IS DISTINCT FROM OLD.prompt_hash
     OR NEW.serialization_version IS DISTINCT FROM OLD.serialization_version OR NEW.schema_hash IS DISTINCT FROM OLD.schema_hash
     OR NEW.generation_options IS DISTINCT FROM OLD.generation_options OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'the serving decision recorded at request creation is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF (OLD.actual_model_ref IS NOT NULL AND NEW.actual_model_ref IS DISTINCT FROM OLD.actual_model_ref)
     OR (OLD.actual_model_digest IS NOT NULL AND NEW.actual_model_digest IS DISTINCT FROM OLD.actual_model_digest)
     OR (OLD.actual_model_version_id IS NOT NULL AND NEW.actual_model_version_id IS DISTINCT FROM OLD.actual_model_version_id)
     OR (OLD.fallback_reason IS NOT NULL AND NEW.fallback_reason IS DISTINCT FROM OLD.fallback_reason)
     OR (OLD.fallback_used AND NOT NEW.fallback_used) THEN
    RAISE EXCEPTION 'the actual model and fallback facts are set once and cannot be changed' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql;
"""

DOWNGRADE_CHECK = f"""
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM {T} WHERE run_kind <> 'original' OR evaluation IS NOT NULL OR serving_contract_hash IS NOT NULL OR quota_charged OR quota_refunded) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of l3h8d0f2a4c6: {T} holds re-score / teacher-self / produced-evaluation / quota records that this downgrade would destroy; export them under a separate approved procedure first'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
END $$;
"""


def upgrade() -> None:
    for stmt in ADD_COLUMNS + CONSTRAINTS + INDEXES_UP:
        op.execute(stmt)
    op.execute(IDENTITY_FN.strip())
    op.execute(f"CREATE TRIGGER {T}_identity_guard BEFORE INSERT ON {T} FOR EACH ROW EXECUTE FUNCTION speaking_evaluation_runs_identity_guard()")
    op.execute(NEW_GUARD_FN.strip())


def downgrade() -> None:
    op.execute(f"LOCK TABLE {T} IN ACCESS EXCLUSIVE MODE")
    op.execute(DOWNGRADE_CHECK.strip())  # refuses before any DDL
    op.execute(ORIGINAL_GUARD_FN.strip())
    op.execute(f"DROP TRIGGER {T}_identity_guard ON {T}")
    op.execute("DROP FUNCTION speaking_evaluation_runs_identity_guard()")
    for ix in ("ix_speaking_evaluation_runs_submission_kind", "ix_speaking_evaluation_runs_initiator_history",
               "uq_speaking_evaluation_runs_inflight_rescore", "uq_speaking_evaluation_runs_live_primary", "uq_speaking_evaluation_runs_correlation"):
        op.execute(f"DROP INDEX {ix}")
    op.execute(f"CREATE UNIQUE INDEX uq_speaking_evaluation_runs_live_submission ON {T} (submission_id) WHERE status IN ('in_progress','completed')")
    for c in ("quota", "rescore_initiator", "rescore_result", "contract_hash", "run_kind"):
        op.execute(f"ALTER TABLE {T} DROP CONSTRAINT ck_speaking_evaluation_runs_{c}")
    for col in ("quota_refunded", "quota_charged", "serving_contract_hash", "correlation_id", "evaluation", "run_kind"):
        op.execute(f"ALTER TABLE {T} DROP COLUMN {col}")
