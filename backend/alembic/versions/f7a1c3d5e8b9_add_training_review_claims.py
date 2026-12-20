"""add training review claims (DS-1 gap: controlled teacher access to consented student samples).

Revision ID: f7a1c3d5e8b9
Revises: e6c4f8b02d37
Create Date: 2026-11-09

Gap found while auditing Student Training Data for the HTTP layer: nothing decided WHICH teacher may
hear a consented student recording (topic-based submissions belong to no course owner). Instead of
letting every teacher open every consented recording, a teacher must CLAIM a sample from a queue that
shows metadata only; only the claimant (and an Admin) can then open its audio/transcript. At most one
active claim per sample; claims are never deleted (released, not removed).

ADDITIVE ONLY; NOT APPLIED to any database by the author (part of the unapproved chain, CR-11).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "f7a1c3d5e8b9"
down_revision: Union[str, None] = "e6c4f8b02d37"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CLAIM_GUARD_FN = """
CREATE OR REPLACE FUNCTION training_claims_guard() RETURNS trigger AS $$
DECLARE
  smp training_samples%ROWTYPE;
  consent_status training_consent_status;
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'training_review_claims rows cannot be deleted (release instead)'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF TG_OP = 'INSERT' THEN
    SELECT * INTO smp FROM training_samples WHERE id = NEW.sample_id;
    IF smp.source_type <> 'student' OR smp.status <> 'pending_teacher_review' THEN
      RAISE EXCEPTION 'only student samples awaiting teacher review can be claimed'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT status INTO consent_status FROM training_consents
      WHERE source_record_type = 'speaking_submission' AND source_record_id = smp.source_record_id
      ORDER BY seq DESC LIMIT 1;
    IF consent_status IS DISTINCT FROM 'granted' THEN
      RAISE EXCEPTION 'no effective consent for this recording' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF COALESCE((SELECT role::text FROM users WHERE id = NEW.teacher_user_id), '') <> 'teacher' THEN
      RAISE EXCEPTION 'only teachers can claim samples' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.released_at IS NOT NULL OR NEW.released_by IS NOT NULL THEN
      RAISE EXCEPTION 'a new claim cannot be created released' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.sample_id IS DISTINCT FROM OLD.sample_id OR NEW.teacher_user_id IS DISTINCT FROM OLD.teacher_user_id
     OR NEW.claimed_at IS DISTINCT FROM OLD.claimed_at THEN
    RAISE EXCEPTION 'claim identity is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.released_at IS NOT NULL OR NEW.released_at IS NULL OR NEW.released_by IS NULL THEN
    RAISE EXCEPTION 'a claim can only be released once, by someone' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.create_table(
        "training_review_claims",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("sample_id", pg.UUID(as_uuid=True), sa.ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("teacher_user_id", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("released_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT")),
    )
    op.create_index("uq_training_claims_active_sample", "training_review_claims", ["sample_id"], unique=True,
                    postgresql_where=sa.text("released_at IS NULL"))
    op.create_index("ix_training_claims_teacher_active", "training_review_claims", ["teacher_user_id"],
                    postgresql_where=sa.text("released_at IS NULL"))
    op.execute(CLAIM_GUARD_FN)
    op.execute("CREATE TRIGGER trg_training_claims_guard BEFORE INSERT OR UPDATE OR DELETE ON training_review_claims "
               "FOR EACH ROW EXECUTE FUNCTION training_claims_guard()")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_training_claims_guard ON training_review_claims")
    op.execute("DROP FUNCTION IF EXISTS training_claims_guard()")
    op.drop_table("training_review_claims")
