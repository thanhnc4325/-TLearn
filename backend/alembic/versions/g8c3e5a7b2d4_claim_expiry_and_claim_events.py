"""claim expiry, release reasons and an append-only claim event log (Stage 3.1 audit of D-S1).

Revision ID: g8c3e5a7b2d4
Revises: f7a1c3d5e8b9
Create Date: 2026-11-09

Findings of the Stage 3.1 claim audit that this revision closes:
  * a claim never expired, so an abandoned claim kept a sample hidden from every other teacher
    until an Admin noticed -> `expires_at` (default 48 h); an expired claim grants NO access and is
    released (reason 'expired') by whoever next claims the sample;
  * a release recorded only who/when -> `release_reason` ('teacher' | 'admin' | 'expired'), with the
    reason's own invariants enforced by the guard trigger (teacher releases their own claim, only an
    Admin can release with 'admin', 'expired' only after expires_at);
  * claim history was only recoverable from the mutable claims row -> `training_claim_events`, an
    append-only log written by a trigger (so no code path can claim/release without leaving a record).

ADDITIVE ONLY (+ replacement of the guard function); NOT APPLIED to any database by the author
(part of the unapproved chain, CR-11).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "g8c3e5a7b2d4"
down_revision: Union[str, None] = "f7a1c3d5e8b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CLAIM_GUARD_FN = """
CREATE OR REPLACE FUNCTION training_claims_guard() RETURNS trigger AS $$
DECLARE
  smp training_samples%ROWTYPE;
  consent_status training_consent_status;
  releaser_role text;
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
    IF NEW.released_at IS NOT NULL OR NEW.released_by IS NOT NULL OR NEW.release_reason IS NOT NULL THEN
      RAISE EXCEPTION 'a new claim cannot be created released' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.expires_at <= NEW.claimed_at THEN
      RAISE EXCEPTION 'a claim must expire after it starts' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.sample_id IS DISTINCT FROM OLD.sample_id OR NEW.teacher_user_id IS DISTINCT FROM OLD.teacher_user_id
     OR NEW.claimed_at IS DISTINCT FROM OLD.claimed_at OR NEW.expires_at IS DISTINCT FROM OLD.expires_at THEN
    RAISE EXCEPTION 'claim identity is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.released_at IS NOT NULL OR NEW.released_at IS NULL OR NEW.release_reason IS NULL THEN
    RAISE EXCEPTION 'a claim can only be released once, with a reason' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.release_reason = 'expired' THEN
    IF NEW.expires_at > NEW.released_at THEN
      RAISE EXCEPTION 'a claim cannot be released as expired before it expires'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  ELSE
    IF NEW.released_by IS NULL THEN
      RAISE EXCEPTION 'a manual release must record who released it' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    SELECT role::text INTO releaser_role FROM users WHERE id = NEW.released_by;
    IF NEW.release_reason = 'teacher' AND NEW.released_by <> NEW.teacher_user_id THEN
      RAISE EXCEPTION 'only the claimant can release as teacher' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.release_reason = 'admin' AND COALESCE(releaser_role, '') <> 'admin' THEN
      RAISE EXCEPTION 'only an admin can release as admin' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

# The reason column of the PREVIOUS guard did not exist; restore it on downgrade.
OLD_GUARD_FN = """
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

EVENT_FN = """
CREATE OR REPLACE FUNCTION training_claim_event_writer() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO training_claim_events (claim_id, sample_id, teacher_user_id, event, actor_user_id)
    VALUES (NEW.id, NEW.sample_id, NEW.teacher_user_id, 'claimed', NEW.teacher_user_id);
  ELSE
    INSERT INTO training_claim_events (claim_id, sample_id, teacher_user_id, event, actor_user_id, reason)
    VALUES (NEW.id, NEW.sample_id, NEW.teacher_user_id,
            CASE NEW.release_reason WHEN 'expired' THEN 'expired' ELSE 'released' END,
            NEW.released_by, NEW.release_reason);
  END IF;
  RETURN NULL;
END;
$$ LANGUAGE plpgsql;
"""

EVENT_APPEND_ONLY_FN = """
CREATE OR REPLACE FUNCTION training_claim_events_append_only() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'training_claim_events is append-only' USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.add_column("training_review_claims", sa.Column(
        "expires_at", sa.DateTime(timezone=True), server_default=sa.text("now() + interval '48 hours'"), nullable=False))
    op.add_column("training_review_claims", sa.Column("release_reason", sa.String(16)))
    op.create_check_constraint("ck_training_claims_release_reason", "training_review_claims",
                               "release_reason IS NULL OR release_reason IN ('teacher','admin','expired')")
    op.create_check_constraint("ck_training_claims_release_consistent", "training_review_claims",
                               "(released_at IS NULL) = (release_reason IS NULL)")
    op.create_table(
        "training_claim_events",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("claim_id", pg.UUID(as_uuid=True), sa.ForeignKey("training_review_claims.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("sample_id", pg.UUID(as_uuid=True), sa.ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("teacher_user_id", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("event", sa.String(16), nullable=False),
        sa.Column("actor_user_id", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT")),
        sa.Column("reason", sa.String(16)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("clock_timestamp()"), nullable=False),
        sa.CheckConstraint("event IN ('claimed','released','expired')", name="ck_training_claim_events_event"),
    )
    op.create_index("ix_training_claim_events_sample", "training_claim_events", ["sample_id", "created_at"])
    op.execute(CLAIM_GUARD_FN)
    op.execute(EVENT_FN)
    op.execute(EVENT_APPEND_ONLY_FN)
    op.execute("CREATE TRIGGER trg_training_claim_events_append_only BEFORE UPDATE OR DELETE ON training_claim_events "
               "FOR EACH ROW EXECUTE FUNCTION training_claim_events_append_only()")
    op.execute("CREATE TRIGGER trg_training_claims_event AFTER INSERT OR UPDATE ON training_review_claims "
               "FOR EACH ROW EXECUTE FUNCTION training_claim_event_writer()")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_training_claims_event ON training_review_claims")
    op.execute("DROP TRIGGER IF EXISTS trg_training_claim_events_append_only ON training_claim_events")
    op.execute("DROP FUNCTION IF EXISTS training_claim_event_writer()")
    op.execute("DROP FUNCTION IF EXISTS training_claim_events_append_only()")
    op.drop_table("training_claim_events")
    op.drop_constraint("ck_training_claims_release_consistent", "training_review_claims")
    op.drop_constraint("ck_training_claims_release_reason", "training_review_claims")
    op.drop_column("training_review_claims", "release_reason")
    op.drop_column("training_review_claims", "expires_at")
    op.execute(OLD_GUARD_FN)
