"""separate, append-only storage for machine (ASR) transcripts of a training sample (Stage 3.1 / task D).

Revision ID: h9d4f6b8c3e5a
Revises: g8c3e5a7b2d4
Create Date: 2026-11-09

Why: a Teacher-task recording is created WITHOUT an `original_transcript` (Vosk runs in the worker and
`original_transcript` is immutable; wiring it in needs a worker restart = CR-14). This table gives the
ASR output its own home, so that for every sample the system can hold, side by side and never merged:
  * original transcript   -> training_samples.original_transcript (immutable, set at creation)
  * machine transcript(s) -> this table (one per engine + version, append-only)
  * teacher correction(s) -> training_sample_revisions (append-only, with history)
Nothing here overwrites anything; no engine is invoked by this migration or by the table.

ADDITIVE ONLY; NOT APPLIED to any database by the author (part of the unapproved chain, CR-11).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "h9d4f6b8c3e5a"
down_revision: Union[str, None] = "g8c3e5a7b2d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

GUARD_FN = """
CREATE OR REPLACE FUNCTION training_machine_transcripts_guard() RETURNS trigger AS $$
DECLARE st training_sample_status;
BEGIN
  IF TG_OP <> 'INSERT' THEN
    RAISE EXCEPTION 'training_machine_transcripts is append-only' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT status INTO st FROM training_samples WHERE id = NEW.sample_id;
  IF st = 'withdrawn' THEN
    RAISE EXCEPTION 'consent was withdrawn for this sample' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.create_table(
        "training_machine_transcripts",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("sample_id", pg.UUID(as_uuid=True), sa.ForeignKey("training_samples.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("engine", sa.String(50), nullable=False),
        sa.Column("engine_version", sa.String(100), nullable=False, server_default="unknown"),
        sa.Column("transcript", sa.Text(), nullable=False),
        sa.Column("words", pg.JSONB()),
        sa.Column("created_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="RESTRICT")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("sample_id", "engine", "engine_version", name="uq_training_machine_transcripts"),
    )
    op.execute(GUARD_FN)
    op.execute("CREATE TRIGGER trg_training_machine_transcripts_guard BEFORE INSERT OR UPDATE OR DELETE "
               "ON training_machine_transcripts FOR EACH ROW EXECUTE FUNCTION training_machine_transcripts_guard()")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_training_machine_transcripts_guard ON training_machine_transcripts")
    op.execute("DROP FUNCTION IF EXISTS training_machine_transcripts_guard()")
    op.drop_table("training_machine_transcripts")
