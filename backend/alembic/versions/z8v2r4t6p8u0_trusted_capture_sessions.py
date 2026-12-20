"""Trusted capture sessions (D9 track, Round 11): the evidence tables for a SERVER-TIMED live capture. ADDITIVE and schema-only: no existing row is read, changed or back-filled.

THIS MIGRATION DOES NOT OPEN D9. `training_student_capture_time()` is untouched (still NULL). The function swap that would let a verified capture count lives in
`alembic_proposed/` and is a separate owner decision. These tables are inert until the feature flag CAPTURE_V2_ENABLED is on (default OFF).

What the tables prove (and what they do not):
  capture_sessions      one row per capture the server started: user, the 4 challenge words, issued_at and expires_at. issued_at / expires_at are written by a trigger from the DATABASE clock; a value sent by
                        the client or the application is overwritten. Append-only.
  capture_chunks        the audio arrives as numbered chunks. received_at is the database clock (overwritten by trigger). Chunks must be gap-free (0,1,2,...), inside the session window, one session at a time,
                        and the cumulative bytes must not exceed a REAL-TIME ceiling (bytes <= rate * (elapsed + slack)): a pre-recorded or bulk-uploaded file cannot be pushed in faster than it is spoken.
                        Identical chunk bytes can never appear twice (replay). Append-only.
  capture_proofs  the verifier's verdict per session (verified / rejected + reason codes). first/last chunk times and the chunk count are recomputed FROM THE CHUNK TABLE by the trigger (a
                        verifier cannot lie about them); capture_not_before is derived in the database. A verified attestation needs the same user for session and submission, and an audio hash never
                        verified before. Append-only.
It does NOT prove who is speaking (a second voice, a live relay or a replay through a loudspeaker in real time is not detectable): that stays an open owner decision.
Parent: y7u1q3s5o7t9. Downgrade REFUSES while any row exists."""
from typing import Sequence, Union

from alembic import op

revision: str = "z8v2r4t6p8u0"
down_revision: Union[str, None] = "y7u1q3s5o7t9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATEMENTS = [
    """CREATE TABLE capture_sessions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  challenge_words text[] NOT NULL,
  issued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '180 seconds',
  max_bytes_per_second integer NOT NULL DEFAULT 8000,           -- the recorder uses Opus at 32 kbit/s = 4 kB/s; the ceiling is 2x that
  chunk_interval_ms integer NOT NULL DEFAULT 1000,
  reveal_second_half_after_ms integer NOT NULL DEFAULT 5000,
  CONSTRAINT ck_capture_sessions_words CHECK (cardinality(challenge_words) = 4),
  CONSTRAINT ck_capture_sessions_rate CHECK (max_bytes_per_second BETWEEN 4000 AND 64000 AND chunk_interval_ms BETWEEN 250 AND 5000)
)""",
    "CREATE INDEX ix_capture_sessions_user ON capture_sessions (user_id, issued_at DESC)",
    """CREATE OR REPLACE FUNCTION capture_sessions_guard() RETURNS trigger AS $$
BEGIN
  NEW.issued_at := clock_timestamp();                       -- the database clock is the only authority (real clock, not the transaction start)
  NEW.expires_at := NEW.issued_at + interval '180 seconds';
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_capture_sessions_guard BEFORE INSERT ON capture_sessions FOR EACH ROW EXECUTE FUNCTION capture_sessions_guard()",
    "CREATE TRIGGER trg_capture_sessions_append_only BEFORE UPDATE OR DELETE ON capture_sessions FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    """CREATE TABLE capture_chunks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session_id uuid NOT NULL REFERENCES capture_sessions(id) ON DELETE RESTRICT,
  seq integer NOT NULL CHECK (seq >= 0),
  received_at timestamptz NOT NULL DEFAULT now(),
  byte_len integer NOT NULL CHECK (byte_len > 0 AND byte_len <= 262144),
  cum_bytes bigint NOT NULL,
  sha256 varchar(64) NOT NULL,
  CONSTRAINT uq_capture_chunks_seq UNIQUE (session_id, seq)
)""",
    "CREATE UNIQUE INDEX uq_capture_chunks_sha ON capture_chunks (sha256)",
    """CREATE OR REPLACE FUNCTION capture_chunks_guard() RETURNS trigger AS $$
DECLARE s record; prev_seq integer; prev_cum bigint; first_at timestamptz; elapsed numeric;
BEGIN
  SELECT * INTO s FROM capture_sessions WHERE id = NEW.session_id;
  IF s.id IS NULL THEN RAISE EXCEPTION 'unknown capture session'; END IF;
  NEW.received_at := clock_timestamp();                      -- never a client or application time
  IF NEW.received_at > s.expires_at THEN RAISE EXCEPTION 'capture session expired'; END IF;
  IF EXISTS (SELECT 1 FROM capture_proofs WHERE session_id = NEW.session_id) THEN RAISE EXCEPTION 'capture session already finished'; END IF;
  SELECT max(seq), min(received_at) INTO prev_seq, first_at FROM capture_chunks WHERE session_id = NEW.session_id;
  IF NEW.seq <> COALESCE(prev_seq + 1, 0) THEN RAISE EXCEPTION 'chunks must arrive in order without gaps'; END IF;
  SELECT COALESCE(max(cum_bytes), 0) INTO prev_cum FROM capture_chunks WHERE session_id = NEW.session_id;
  NEW.cum_bytes := prev_cum + NEW.byte_len;
  elapsed := CASE WHEN first_at IS NULL THEN 0 ELSE extract(epoch FROM (NEW.received_at - first_at)) END;
  -- real-time ceiling: what has been uploaded cannot exceed what could have been spoken (plus two chunk intervals of slack and a 1 s start-up burst)
  IF NEW.cum_bytes > s.max_bytes_per_second * (elapsed + 2 * s.chunk_interval_ms / 1000.0 + 1) THEN
    RAISE EXCEPTION 'audio arrived faster than real time';
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_capture_chunks_guard BEFORE INSERT ON capture_chunks FOR EACH ROW EXECUTE FUNCTION capture_chunks_guard()",
    "CREATE TRIGGER trg_capture_chunks_append_only BEFORE UPDATE OR DELETE ON capture_chunks FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    """CREATE TABLE capture_proofs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session_id uuid NOT NULL UNIQUE REFERENCES capture_sessions(id) ON DELETE RESTRICT,
  submission_id uuid NOT NULL UNIQUE REFERENCES speaking_submissions(id) ON DELETE RESTRICT,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  verdict varchar(10) NOT NULL,
  reasons text[] NOT NULL DEFAULT '{}',
  first_chunk_at timestamptz,
  last_chunk_at timestamptz,
  chunk_count integer NOT NULL,
  audio_sha256 varchar(64) NOT NULL,
  audio_ms integer NOT NULL CHECK (audio_ms >= 0),
  capture_not_before timestamptz,
  heard_words text[] NOT NULL DEFAULT '{}',
  asr_model varchar(64),
  verifier_version varchar(16) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_capture_proofs_verdict CHECK (verdict IN ('verified', 'rejected')),
  CONSTRAINT ck_capture_proofs_reasons CHECK ((verdict = 'verified') = (cardinality(reasons) = 0))
)""",
    "CREATE UNIQUE INDEX uq_capture_proofs_audio_verified ON capture_proofs (audio_sha256) WHERE verdict = 'verified'",
    """CREATE OR REPLACE FUNCTION capture_proofs_guard() RETURNS trigger AS $$
DECLARE s record; sub_user uuid; n integer; f timestamptz; l timestamptz;
BEGIN
  SELECT * INTO s FROM capture_sessions WHERE id = NEW.session_id;
  SELECT user_id INTO sub_user FROM speaking_submissions WHERE id = NEW.submission_id;
  IF s.user_id IS DISTINCT FROM sub_user OR s.user_id IS DISTINCT FROM NEW.user_id THEN RAISE EXCEPTION 'the capture session belongs to another user than the recording'; END IF;
  SELECT count(*), min(received_at), max(received_at) INTO n, f, l FROM capture_chunks WHERE session_id = NEW.session_id;
  NEW.chunk_count := n; NEW.first_chunk_at := f; NEW.last_chunk_at := l;       -- recomputed from the chunk table: the verifier cannot assert them
  IF NEW.verdict = 'verified' THEN
    IF n = 0 THEN RAISE EXCEPTION 'a capture without chunks cannot be verified'; END IF;
    IF l > s.expires_at THEN RAISE EXCEPTION 'the last chunk arrived after the session expired'; END IF;
    NEW.capture_not_before := GREATEST(s.issued_at, l - (NEW.audio_ms * interval '1 millisecond') - interval '3 seconds');
  ELSE
    NEW.capture_not_before := NULL;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_capture_proofs_guard BEFORE INSERT ON capture_proofs FOR EACH ROW EXECUTE FUNCTION capture_proofs_guard()",
    "CREATE TRIGGER trg_capture_proofs_append_only BEFORE UPDATE OR DELETE ON capture_proofs FOR EACH ROW EXECUTE FUNCTION training_append_only()",
]


def upgrade() -> None:
    for stmt in STATEMENTS:
        op.execute(stmt)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM capture_sessions) OR EXISTS (SELECT 1 FROM capture_chunks) OR EXISTS (SELECT 1 FROM capture_proofs) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of z8v2r4t6p8u0: capture evidence exists. Nothing was changed.';
  END IF;
END $$""")
    for stmt in ("DROP TABLE capture_proofs", "DROP TABLE capture_chunks", "DROP TABLE capture_sessions",
                 "DROP FUNCTION IF EXISTS capture_proofs_guard()", "DROP FUNCTION IF EXISTS capture_chunks_guard()", "DROP FUNCTION IF EXISTS capture_sessions_guard()"):
        op.execute(stmt)
