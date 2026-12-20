"""Round 17 (additive, schema only): persistent slide annotations + Admin-managed daily AI limit history. No existing table, row, function or trigger is changed.

1. `slide_annotations` - a Student's PERSONAL drawing on one slide page (pen / highlighter stroke, or a text note). Coordinates are the viewer's existing normalised
   0..1 page coordinates. Rows are never physically deleted by the application (the runtime role has no DELETE, decision D3): removing an annotation sets `deleted_at`.
   Ownership is a NOT NULL `user_id`; the service layer only ever reads/writes rows WHERE user_id = <caller>. Distinct from student_notes, teacher_notes,
   slide_page_feedback (like/dislike/report) and anything training-related.
2. `ai_daily_limit_settings` - APPEND-ONLY history of the per-user daily AI request limit chosen by an Admin. The effective limit is the newest row; `daily_limit`
   NULL means "use the environment default" (MAX_AI_REQUESTS_PER_DAY_PER_USER). No row exists after this migration, so the effective limit is unchanged.
   UPDATE/DELETE are refused by the existing `training_append_only()` trigger function (the same guard the capture tables use).
3. `password_reset_tokens` - one row per password-reset request. Only the SHA-256 of the random token is stored (the token itself exists only in the
   e-mail); `expires_at`, `used_at` and `invalidated_at` make every token short-lived and single-use, enforced by ONE atomic UPDATE in the database
   (previously: a stateless JWT whose single use depended on a Redis key). No row exists after this migration.
4. `auth_security_events` - APPEND-ONLY audit of password-reset events (requested / completed / rejected). It never stores an e-mail address, a token,
   a token hash or an IP address. Same `training_append_only()` guard.
Downgrade drops exactly these four tables (and the two triggers). Parent: e3b8z0a2w4c6."""
from typing import Sequence, Union

from alembic import op

revision: str = "f4c9a1b3d5e7"
down_revision: Union[str, None] = "e3b8z0a2w4c6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UP = [
    """CREATE TABLE slide_annotations (
  id uuid PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  slide_page_id uuid NOT NULL REFERENCES slide_pages(id) ON DELETE CASCADE,
  kind varchar(16) NOT NULL CONSTRAINT ck_slide_annotations_kind CHECK (kind IN ('pen', 'highlighter', 'text')),
  color varchar(7) NOT NULL CONSTRAINT ck_slide_annotations_color CHECK (color ~ '^#[0-9a-fA-F]{6}$'),
  size smallint NOT NULL CONSTRAINT ck_slide_annotations_size CHECK (size BETWEEN 1 AND 20),
  points jsonb NOT NULL CONSTRAINT ck_slide_annotations_points CHECK (jsonb_typeof(points) = 'array' AND jsonb_array_length(points) BETWEEN 1 AND 2000),
  text varchar(500),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  deleted_at timestamptz,
  CONSTRAINT ck_slide_annotations_text CHECK ((kind = 'text') = (text IS NOT NULL)),
  CONSTRAINT ck_slide_annotations_text_points CHECK (kind <> 'text' OR jsonb_array_length(points) = 1),
  CONSTRAINT ck_slide_annotations_text_nonblank CHECK (text IS NULL OR length(btrim(text)) > 0)
)""",
    "CREATE INDEX ix_slide_annotations_owner_page_live ON slide_annotations (user_id, slide_page_id) WHERE deleted_at IS NULL",
    "CREATE INDEX ix_slide_annotations_slide_page_id ON slide_annotations (slide_page_id)",
    """CREATE TABLE ai_daily_limit_settings (
  id uuid PRIMARY KEY,
  seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
  daily_limit integer CONSTRAINT ck_ai_daily_limit_range CHECK (daily_limit IS NULL OR daily_limit BETWEEN 1 AND 1000),
  changed_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  reason varchar(500) NOT NULL CONSTRAINT ck_ai_daily_limit_reason CHECK (length(btrim(reason)) >= 5),
  created_at timestamptz NOT NULL DEFAULT now()
)""",
    "CREATE TRIGGER trg_ai_daily_limit_settings_append_only BEFORE UPDATE OR DELETE ON ai_daily_limit_settings FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    """CREATE TABLE password_reset_tokens (
  id uuid PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  token_hash char(64) NOT NULL CONSTRAINT uq_password_reset_tokens_hash UNIQUE CONSTRAINT ck_password_reset_tokens_hash CHECK (token_hash ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  used_at timestamptz,
  invalidated_at timestamptz,
  CONSTRAINT ck_password_reset_tokens_expiry CHECK (expires_at > created_at AND expires_at <= created_at + interval '2 hours'),
  CONSTRAINT ck_password_reset_tokens_single_end CHECK (used_at IS NULL OR invalidated_at IS NULL)
)""",
    "CREATE INDEX ix_password_reset_tokens_user_open ON password_reset_tokens (user_id) WHERE used_at IS NULL AND invalidated_at IS NULL",
    """CREATE TABLE auth_security_events (
  id uuid PRIMARY KEY,
  user_id uuid REFERENCES users(id) ON DELETE RESTRICT,  -- RESTRICT, not SET NULL: the append-only trigger refuses UPDATEs
  event varchar(48) NOT NULL CONSTRAINT ck_auth_security_events_event CHECK (event IN (
    'password_reset_requested', 'password_reset_requested_unknown_account', 'password_reset_mail_not_sent',
    'password_reset_completed', 'password_reset_rejected')),
  detail varchar(200),
  created_at timestamptz NOT NULL DEFAULT now()
)""",
    "CREATE INDEX ix_auth_security_events_user_created ON auth_security_events (user_id, created_at)",
    "CREATE TRIGGER trg_auth_security_events_append_only BEFORE UPDATE OR DELETE ON auth_security_events FOR EACH ROW EXECUTE FUNCTION training_append_only()",
]

DOWN = [
    "DROP TRIGGER IF EXISTS trg_auth_security_events_append_only ON auth_security_events",
    "DROP TABLE IF EXISTS auth_security_events",
    "DROP TABLE IF EXISTS password_reset_tokens",
    "DROP TRIGGER IF EXISTS trg_ai_daily_limit_settings_append_only ON ai_daily_limit_settings",
    "DROP TABLE IF EXISTS ai_daily_limit_settings",
    "DROP TABLE IF EXISTS slide_annotations",
]


def upgrade() -> None:
    for stmt in UP:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWN:
        op.execute(stmt)
