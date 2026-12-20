"""D9 SWITCH (Round 12): the single function swap that "opens D9" for a verified server-timed capture.

Replaces `training_student_capture_time(sub)`, which returns NULL today, with a function that returns a time ONLY for a submission that has a VERIFIED capture proof (table capture_proofs, written by the
server-side verifier of a server-timed live capture; see alembic/versions/z8v2r4t6p8u0 and app/services/capture). The value is `capture_not_before` = the earliest instant the audio can have been captured
(database clock; never a client time). A submission with no proof, a rejected proof, or no verified proof for the same user returns NULL, exactly as today: fail closed.

Opening D9 in this sense changes ONLY this function. It does not approve any consent policy, verify any adult, create any per-recording consent, or touch Master 4.2 (all of which stay separate, owner-only
decisions: without them no student recording can reach Teacher Review even after this swap). It does NOT prove who spoke (see the threat model: second voice / live relay / offline splice streamed in real time remain
undetected). The owner must accept that residual risk or require a speaker / device attestation BEFORE applying this.

Owner decision (final execution directive, 2026-11-19): D9 is opened on the basis of CAPTURE INTEGRITY only. Speaker identity is NOT verified and is never claimed to be (state SPEAKER_UNVERIFIED; the residual
risks above are recorded in the threat model and accepted by the owner for the purpose of reaching Teacher Review). Opening D9 here still does NOT approve any consent policy, verify any adult or create any consent:
without those, no student recording reaches Teacher Review. Applied to Dev after a backup; the student frontend streams the capture and the real-microphone end-to-end test exists (tools/browser_uat/capture_e2e_dev.mjs).
Downgrade restores the NULL function."""
from typing import Sequence, Union

from alembic import op

revision: str = "a9w3s5u7q9v1"
down_revision: Union[str, None] = "z8v2r4t6p8u0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""CREATE OR REPLACE FUNCTION training_student_capture_time(sub uuid) RETURNS timestamptz AS $$
  SELECT p.capture_not_before FROM capture_proofs p
   JOIN speaking_submissions s ON s.id = p.submission_id AND s.user_id = p.user_id
  WHERE p.submission_id = sub AND p.verdict = 'verified'
$$ LANGUAGE sql STABLE""")


def downgrade() -> None:
    op.execute("CREATE OR REPLACE FUNCTION training_student_capture_time(sub uuid) RETURNS timestamptz AS $$ SELECT NULL::timestamptz $$ LANGUAGE sql STABLE")
