"""D9 function requires the finish seal (Round 12). `training_student_capture_time(sub)` now returns a time ONLY for a VERIFIED proof whose capture was SEALED at finish (table capture_finishes, same session, same user,
same audio hash). Proofs written BEFORE the seal existed (b0x4u6w8s0y2) carry weaker evidence (their session could still receive chunks after finish) and therefore yield NULL: fail closed. One function replaced;
no table or row is read or changed. Downgrade restores the a9w3 function. Parent: b0x4u6w8s0y2."""
from typing import Sequence, Union

from alembic import op

revision: str = "c1y5v7x9t1z3"
down_revision: Union[str, None] = "b0x4u6w8s0y2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""CREATE OR REPLACE FUNCTION training_student_capture_time(sub uuid) RETURNS timestamptz AS $$
  SELECT p.capture_not_before FROM capture_proofs p
   JOIN speaking_submissions s ON s.id = p.submission_id AND s.user_id = p.user_id
   JOIN capture_finishes f ON f.session_id = p.session_id AND f.user_id = p.user_id AND f.audio_sha256 = p.audio_sha256
  WHERE p.submission_id = sub AND p.verdict = 'verified'
$$ LANGUAGE sql STABLE""")


def downgrade() -> None:
    op.execute("""CREATE OR REPLACE FUNCTION training_student_capture_time(sub uuid) RETURNS timestamptz AS $$
  SELECT p.capture_not_before FROM capture_proofs p
   JOIN speaking_submissions s ON s.id = p.submission_id AND s.user_id = p.user_id
  WHERE p.submission_id = sub AND p.verdict = 'verified'
$$ LANGUAGE sql STABLE""")
