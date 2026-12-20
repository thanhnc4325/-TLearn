"""Consent & labeling workflow (2026-12-14): the Student's standing participation can be recorded from the Speaking entry dialog. PROPOSED - not applied to DEV.

ADDITIVE ONLY. No existing row is read for a decision, changed or deleted.

1. `training_participation.source` widens from varchar(20) to varchar(32) (the new value `student_speaking_entry` has 22 characters).
2. `ck_participation_source` accepts `student_speaking_entry` in addition to `first_login` and `settings`.

Nothing else changes: the append-only trigger, `training_participation_guard()` (approved policy + exact hash + adult attestation for a grant),
`training_participation_effective(uuid)`, the G-10 standing-participation lock and every privilege stay exactly as they are.

Parent: k9h4f6a8c0d2. Downgrade refuses while any participation row was recorded with the new source (history is never rewritten).
"""
from typing import Sequence, Union

from alembic import op

revision: str = "m3d6f8h0j2l4"
down_revision: Union[str, None] = "k9h4f6a8c0d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE training_participation ALTER COLUMN source TYPE varchar(32)")
    op.execute("ALTER TABLE training_participation DROP CONSTRAINT ck_participation_source")
    op.execute("ALTER TABLE training_participation ADD CONSTRAINT ck_participation_source "
               "CHECK (source IN ('first_login', 'settings', 'student_speaking_entry'))")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM training_participation WHERE source = 'student_speaking_entry') THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of m3d6f8h0j2l4: participation decisions were recorded from the Speaking entry dialog. Nothing was changed.';
  END IF;
END $$""")
    op.execute("ALTER TABLE training_participation DROP CONSTRAINT ck_participation_source")
    op.execute("ALTER TABLE training_participation ADD CONSTRAINT ck_participation_source CHECK (source IN ('first_login', 'settings'))")
    op.execute("ALTER TABLE training_participation ALTER COLUMN source TYPE varchar(20)")
