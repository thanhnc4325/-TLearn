"""Capture finish SEAL (Round 12): a finished capture accepts no more chunks, and a verified proof must be about exactly the audio that was finished. ADDITIVE: one new table + two replaced trigger functions.

Found by the HTTP security test H5c: after `finish` the session still accepted chunks until the worker wrote its proof. A late chunk would not change the audio (assembled at finish) but would move `last_chunk_at`
and so stretch the observed upload time and push `capture_not_before` later. Now:
  capture_finishes   one row per finished session (session, user, chunk count, SHA-256 of the assembled audio, finish time from the DATABASE clock). Append-only. The insert is refused if the session belongs to
                     another user, has no chunk, or its chunk count differs from what the caller assembled (a chunk arrived meanwhile).
  capture_chunks_guard   (replaced) also refuses a chunk once the session has a finish row.
  capture_proofs_guard   (replaced) a VERIFIED proof needs the finish row, with the same audio hash and the same chunk count; every other rule of z8v2 is unchanged.
Nothing existing is read or changed. Downgrade refuses while capture_finishes holds a row, then restores the z8v2 functions. Parent: a9w3s5u7q9v1 (D9 switch)."""
import importlib.util
from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "b0x4u6w8s0y2"
down_revision: Union[str, None] = "a9w3s5u7q9v1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _z8v2():
    path = next(Path(__file__).parent.glob("z8v2r4t6p8u0_*.py"))
    spec = importlib.util.spec_from_file_location("z8v2_mod", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


UP = [
    """CREATE TABLE capture_finishes (
  session_id uuid PRIMARY KEY REFERENCES capture_sessions(id) ON DELETE RESTRICT,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  chunk_count integer NOT NULL CHECK (chunk_count > 0),
  audio_sha256 varchar(64) NOT NULL,
  finished_at timestamptz NOT NULL DEFAULT clock_timestamp()
)""",
    """CREATE OR REPLACE FUNCTION capture_finishes_guard() RETURNS trigger AS $$
DECLARE s record; n integer;
BEGIN
  SELECT * INTO s FROM capture_sessions WHERE id = NEW.session_id;
  IF s.id IS NULL THEN RAISE EXCEPTION 'unknown capture session'; END IF;
  IF s.user_id IS DISTINCT FROM NEW.user_id THEN RAISE EXCEPTION 'the capture session belongs to another user'; END IF;
  SELECT count(*) INTO n FROM capture_chunks WHERE session_id = NEW.session_id;
  IF n = 0 THEN RAISE EXCEPTION 'a capture without chunks cannot be finished'; END IF;
  IF n <> NEW.chunk_count THEN RAISE EXCEPTION 'the chunks changed while the capture was being finished'; END IF;
  NEW.finished_at := clock_timestamp();                       -- database clock only
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_capture_finishes_guard BEFORE INSERT ON capture_finishes FOR EACH ROW EXECUTE FUNCTION capture_finishes_guard()",
    "CREATE TRIGGER trg_capture_finishes_append_only BEFORE UPDATE OR DELETE ON capture_finishes FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    """CREATE OR REPLACE FUNCTION capture_chunks_guard() RETURNS trigger AS $$
DECLARE s record; prev_seq integer; prev_cum bigint; first_at timestamptz; elapsed numeric;
BEGIN
  SELECT * INTO s FROM capture_sessions WHERE id = NEW.session_id;
  IF s.id IS NULL THEN RAISE EXCEPTION 'unknown capture session'; END IF;
  NEW.received_at := clock_timestamp();                      -- never a client or application time
  IF NEW.received_at > s.expires_at THEN RAISE EXCEPTION 'capture session expired'; END IF;
  IF EXISTS (SELECT 1 FROM capture_finishes WHERE session_id = NEW.session_id)
     OR EXISTS (SELECT 1 FROM capture_proofs WHERE session_id = NEW.session_id) THEN RAISE EXCEPTION 'capture session already finished'; END IF;
  SELECT max(seq), min(received_at) INTO prev_seq, first_at FROM capture_chunks WHERE session_id = NEW.session_id;
  IF NEW.seq <> COALESCE(prev_seq + 1, 0) THEN RAISE EXCEPTION 'chunks must arrive in order without gaps'; END IF;
  SELECT COALESCE(max(cum_bytes), 0) INTO prev_cum FROM capture_chunks WHERE session_id = NEW.session_id;
  NEW.cum_bytes := prev_cum + NEW.byte_len;
  elapsed := CASE WHEN first_at IS NULL THEN 0 ELSE extract(epoch FROM (NEW.received_at - first_at)) END;
  IF NEW.cum_bytes > s.max_bytes_per_second * (elapsed + 2 * s.chunk_interval_ms / 1000.0 + 1) THEN
    RAISE EXCEPTION 'audio arrived faster than real time';
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    """CREATE OR REPLACE FUNCTION capture_proofs_guard() RETURNS trigger AS $$
DECLARE s record; fin record; sub_user uuid; n integer; f timestamptz; l timestamptz;
BEGIN
  SELECT * INTO s FROM capture_sessions WHERE id = NEW.session_id;
  SELECT user_id INTO sub_user FROM speaking_submissions WHERE id = NEW.submission_id;
  IF s.user_id IS DISTINCT FROM sub_user OR s.user_id IS DISTINCT FROM NEW.user_id THEN RAISE EXCEPTION 'the capture session belongs to another user than the recording'; END IF;
  SELECT * INTO fin FROM capture_finishes WHERE session_id = NEW.session_id;
  SELECT count(*), min(received_at), max(received_at) INTO n, f, l FROM capture_chunks WHERE session_id = NEW.session_id;
  NEW.chunk_count := n; NEW.first_chunk_at := f; NEW.last_chunk_at := l;       -- recomputed from the chunk table: the verifier cannot assert them
  IF NEW.verdict = 'verified' THEN
    IF n = 0 THEN RAISE EXCEPTION 'a capture without chunks cannot be verified'; END IF;
    IF fin.session_id IS NULL THEN RAISE EXCEPTION 'a capture that was never finished cannot be verified'; END IF;
    IF fin.chunk_count <> n OR fin.audio_sha256 IS DISTINCT FROM NEW.audio_sha256 THEN RAISE EXCEPTION 'the verified audio is not the audio that was finished'; END IF;
    IF l > s.expires_at THEN RAISE EXCEPTION 'the last chunk arrived after the session expired'; END IF;
    NEW.capture_not_before := GREATEST(s.issued_at, l - (NEW.audio_ms * interval '1 millisecond') - interval '3 seconds');
  ELSE
    NEW.capture_not_before := NULL;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
]


def upgrade() -> None:
    for stmt in UP:
        op.execute(stmt)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM capture_finishes) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of b0x4u6w8s0y2: finished-capture evidence exists. Nothing was changed.';
  END IF;
END $$""")
    old = _z8v2().STATEMENTS
    for fn in ("capture_chunks_guard", "capture_proofs_guard"):
        op.execute(next(s for s in old if f"FUNCTION {fn}()" in s))
    op.execute("DROP TABLE capture_finishes")
    op.execute("DROP FUNCTION IF EXISTS capture_finishes_guard()")
