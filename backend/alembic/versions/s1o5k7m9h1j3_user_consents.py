"""Login consents (plan A): two independent, mandatory student consents recorded in an append-only history.
ADDITIVE ONLY (one new table + one trigger on the existing append-only function).

  * `user_consents`  one row per decision: consent_type (`service_processing` | `ai_training`), status (`granted` | `withdrawn`),
                     document version + SHA-256 of the exact text shown, source, timestamp, optional hashed client info.
                     The latest row per (user, type) is the current state. Rows are never updated or deleted.
Consent B (`ai_training`) does NOT make any recording training data; it only records the standing willingness. The per-recording
governance (training_participation / training_consents / review / approval) is unchanged.
Parent: r9n4j6l8g0i2. Downgrade refuses while the table holds rows.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "s1o5k7m9h1j3"
down_revision: Union[str, None] = "r9n4j6l8g0i2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""CREATE TABLE user_consents (
  seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  consent_type varchar(30) NOT NULL,
  status varchar(20) NOT NULL,
  document_version varchar(50) NOT NULL,
  document_sha256 varchar(64) NOT NULL,
  source varchar(20) NOT NULL,
  withdrawal_reason varchar(200),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_user_consents_type CHECK (consent_type IN ('service_processing', 'ai_training')),
  CONSTRAINT ck_user_consents_status CHECK (status IN ('granted', 'withdrawn')),
  CONSTRAINT ck_user_consents_source CHECK (source IN ('login', 'register', 'settings', 'reconsent')),
  CONSTRAINT ck_user_consents_sha_len CHECK (char_length(document_sha256) = 64)
)""")
    op.execute("CREATE INDEX ix_user_consents_user_type ON user_consents (user_id, consent_type, seq)")
    op.execute("CREATE TRIGGER trg_user_consents_append_only BEFORE UPDATE OR DELETE ON user_consents FOR EACH ROW EXECUTE FUNCTION training_append_only()")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM user_consents) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of s1o5k7m9h1j3: user_consents holds consent evidence. Nothing was changed.';
  END IF;
END $$""")
    op.execute("DROP TABLE user_consents")
