"""Teacher verification REJECTION (Round 10): lets an Admin record that a person was checked and NOT accepted as a human teacher.
ADDITIVE and schema-only (one CHECK constraint is widened; no row is read, changed or back-filled).

The attestation registry is append-only and the LATEST row per user decides. A new kind 'rejected' means "verification declined": the account is never
treated as an attested human teacher (labelling, assignment and adjudication all require human_teacher / human_admin), exactly like an unregistered
account, but the Admin's decision and note are kept as evidence and the history is visible. A later human_teacher row (a new, noted Admin decision) supersedes it.
Parent: x6t0p2r4n6s8. Downgrade REFUSES while any 'rejected' row exists."""
from typing import Sequence, Union

from alembic import op

revision: str = "y7u1q3s5o7t9"
down_revision: Union[str, None] = "x6t0p2r4n6s8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CON = "synthetic_gold_annotator_registry_kind_check"


def upgrade() -> None:
    op.execute(f"ALTER TABLE synthetic_gold_annotator_registry DROP CONSTRAINT {CON}")
    op.execute(f"ALTER TABLE synthetic_gold_annotator_registry ADD CONSTRAINT {CON} CHECK (kind IN ('human_teacher','human_admin','scripted_demo','rejected'))")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM synthetic_gold_annotator_registry WHERE kind = 'rejected') THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of y7u1q3s5o7t9: rejection decisions are evidence. Nothing was changed.';
  END IF;
END $$""")
    op.execute(f"ALTER TABLE synthetic_gold_annotator_registry DROP CONSTRAINT {CON}")
    op.execute(f"ALTER TABLE synthetic_gold_annotator_registry ADD CONSTRAINT {CON} CHECK (kind IN ('human_teacher','human_admin','scripted_demo'))")
