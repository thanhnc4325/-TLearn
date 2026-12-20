"""Speaking evaluation ATTEMPT audit (Round 10): one append-only row per model call inside a speaking evaluation run.
ADDITIVE and schema-only: no existing row is read, updated, deleted or back-filled.

  speaking_evaluation_attempts  APPEND-ONLY. attempt_no 1 = the first model call, attempt_no 2 = the single bounded format retry
                                (only ever after a malformed first answer). Records why a retry happened, when each attempt started and
                                finished, its outcome and (content-free) problem codes. A run without rows simply predates this table or
                                ran on a path that has no run row; that is never reconstructed.
Rules in the database: attempt_no is 1 or 2; attempt 2 must be a format_retry with a reason; attempt 1 must be 'initial' without one;
(run_id, attempt_no) is unique, so a retry can never be recorded twice and a third attempt cannot exist.
Parent: w5s9o1q3m5r7. Downgrade REFUSES while any row exists (audit evidence)."""
from typing import Sequence, Union

from alembic import op

revision: str = "x6t0p2r4n6s8"
down_revision: Union[str, None] = "w5s9o1q3m5r7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DDL = [
    """CREATE TABLE speaking_evaluation_attempts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id uuid NOT NULL REFERENCES speaking_evaluation_runs(id) ON DELETE RESTRICT,
  attempt_no smallint NOT NULL CHECK (attempt_no IN (1, 2)),
  kind varchar(16) NOT NULL CHECK (kind IN ('initial', 'format_retry')),
  retry_reason varchar(24) CHECK (retry_reason IN ('invalid_json', 'truncated', 'schema')),
  problems jsonb NOT NULL DEFAULT '[]'::jsonb,
  started_at timestamptz NOT NULL,
  completed_at timestamptz,
  outcome varchar(16) NOT NULL CHECK (outcome IN ('valid', 'malformed', 'failed', 'interrupted')),
  failure_reason text,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_speaking_eval_attempt UNIQUE (run_id, attempt_no),
  CONSTRAINT ck_attempt_kind_matches_no CHECK ((attempt_no = 1 AND kind = 'initial' AND retry_reason IS NULL) OR (attempt_no = 2 AND kind = 'format_retry' AND retry_reason IS NOT NULL))
)""",
    "CREATE INDEX ix_speaking_eval_attempts_outcome ON speaking_evaluation_attempts (kind, outcome, started_at DESC)",
    "CREATE TRIGGER trg_speaking_eval_attempts_append_only BEFORE UPDATE OR DELETE ON speaking_evaluation_attempts FOR EACH ROW EXECUTE FUNCTION training_append_only()",
]


def upgrade() -> None:
    for stmt in DDL:
        op.execute(stmt)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM speaking_evaluation_attempts) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of x6t0p2r4n6s8: speaking_evaluation_attempts rows are audit evidence. Nothing was changed.';
  END IF;
END $$""")
    op.execute("DROP TABLE speaking_evaluation_attempts")
