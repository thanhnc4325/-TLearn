"""AI training job lineage: a new job may continue a finished (cancelled/failed) parent job from a verified checkpoint.

Revision ID: j1f6a8b0d2e4
Revises: i0e5f7a9c1d3
Create Date: 2026-11-12

ADDITIVE: three nullable columns + one self-referencing FK + one CHECK on ai_training_jobs, and a REPLACEMENT of the
ai_training_jobs_guard() function that additionally makes the lineage columns immutable. Downgrade restores the previous
guard and drops the columns. Like i0e5f7a9c1d3 this is scratch/UAT only until the Day-5 review and explicit approval.
The parent row is never modified by creating a child (it stays cancelled/failed and immutable).

Day-5 remediation (M-3): downgrade() REFUSES, before any DDL, when any training job carries resume lineage (dropping the columns would silently destroy
resume provenance). There is no override flag; removing lineage is a separate, separately approved procedure outside Alembic. This is the ONLY change
to this file; the upgrade is byte-for-byte unchanged and still depends on i0e5f7a9c1d3.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "j1f6a8b0d2e4"
down_revision: Union[str, None] = "i0e5f7a9c1d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

GUARD_NEW = """
CREATE OR REPLACE FUNCTION ai_training_jobs_guard() RETURNS trigger AS $$
DECLARE ok boolean;
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'ai_training_jobs rows cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.dataset_version_id <> OLD.dataset_version_id OR NEW.dataset_sha256 <> OLD.dataset_sha256
     OR NEW.config_sha256 <> OLD.config_sha256 OR NEW.base_model_ref <> OLD.base_model_ref
     OR NEW.base_model_revision <> OLD.base_model_revision OR NEW.seed <> OLD.seed
     OR NEW.parent_job_id IS DISTINCT FROM OLD.parent_job_id
     OR NEW.resume_from_step IS DISTINCT FROM OLD.resume_from_step
     OR NEW.resume_checkpoint_sha256 IS DISTINCT FROM OLD.resume_checkpoint_sha256 THEN
    RAISE EXCEPTION 'training job identity/config/lineage columns are immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.status <> OLD.status THEN
    ok := (OLD.status = 'queued'  AND NEW.status IN ('running','cancelled'))
       OR (OLD.status = 'running' AND NEW.status IN ('completed','failed','cancelled'));
    IF NOT ok THEN
      RAISE EXCEPTION 'invalid training job transition % -> %', OLD.status, NEW.status USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  ELSIF OLD.status IN ('completed','failed','cancelled') THEN
    RAISE EXCEPTION 'a finished training job is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql;
"""

GUARD_OLD = GUARD_NEW.replace("""
     OR NEW.parent_job_id IS DISTINCT FROM OLD.parent_job_id
     OR NEW.resume_from_step IS DISTINCT FROM OLD.resume_from_step
     OR NEW.resume_checkpoint_sha256 IS DISTINCT FROM OLD.resume_checkpoint_sha256 THEN""", " THEN").replace("/lineage columns", " columns").replace("identity/config columns", "identity/config columns")


# M-3: pre-check that runs first in downgrade(), in the same transaction as the rest of the run (so a refusal changes nothing; works in --sql mode too)
LINEAGE_EVIDENCE_CHECK = """
DO $$
DECLARE n bigint;
BEGIN
  SELECT count(*) INTO n FROM ai_training_jobs WHERE parent_job_id IS NOT NULL;
  IF n > 0 THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of j1f6a8b0d2e4: % training job(s) carry resume lineage (parent_job_id / resume_from_step / resume_checkpoint_sha256). Nothing was changed. Take a logical backup and handle removal under a separate approved procedure outside Alembic.', n
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
END $$;
"""


def upgrade() -> None:
    op.add_column("ai_training_jobs", sa.Column("parent_job_id", pg.UUID(as_uuid=True), sa.ForeignKey("ai_training_jobs.id", ondelete="RESTRICT")))
    op.add_column("ai_training_jobs", sa.Column("resume_from_step", sa.Integer))
    op.add_column("ai_training_jobs", sa.Column("resume_checkpoint_sha256", sa.String(64)))
    op.create_check_constraint(
        "ck_ai_training_jobs_lineage", "ai_training_jobs",
        "(parent_job_id IS NULL AND resume_from_step IS NULL AND resume_checkpoint_sha256 IS NULL) OR "
        "(parent_job_id IS NOT NULL AND resume_from_step IS NOT NULL AND resume_from_step >= 1 AND resume_checkpoint_sha256 IS NOT NULL "
        "AND parent_job_id <> id)")
    op.create_index("ix_ai_training_jobs_parent", "ai_training_jobs", ["parent_job_id"])
    op.execute(GUARD_NEW.strip())


def downgrade() -> None:
    # Day-5C F-04: lock the table first (held until the migration transaction ends), then check, then drop
    op.execute("LOCK TABLE ai_training_jobs IN ACCESS EXCLUSIVE MODE")
    op.execute(LINEAGE_EVIDENCE_CHECK.strip())
    op.execute(GUARD_OLD.strip())
    op.drop_index("ix_ai_training_jobs_parent", table_name="ai_training_jobs")
    op.drop_constraint("ck_ai_training_jobs_lineage", "ai_training_jobs", type_="check")
    for c in ("resume_checkpoint_sha256", "resume_from_step", "parent_job_id"):
        op.drop_column("ai_training_jobs", c)
