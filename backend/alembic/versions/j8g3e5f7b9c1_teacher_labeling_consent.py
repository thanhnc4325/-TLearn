"""Teacher participation consent for the AI data-labelling programme (Student Speaking -> Teacher review -> Admin approval).

ADDITIVE ONLY. No new table: the existing append-only `user_consents` history (identity, document version, SHA-256 of the exact text shown, status,
source, timestamp; UPDATE/DELETE refused by `training_append_only()`) is reused for one more consent type:

  * consent_type  `teacher_labeling`   a Teacher's own, voluntary participation in listening to / correcting / scoring ELIGIBLE, anonymised student
                                        recordings and sending the result to an Admin. It never replaces any student consent.
  * status        `declined`           only for `teacher_labeling` ("Không tham gia" is recorded, so the Teacher is not asked again on every visit).
  * source        `training_data_page` the modal on the Teacher "Dữ liệu huấn luyện" page.

The three CHECK constraints are widened; one new CHECK keeps `declined` to the new type. Existing rows are neither read for a decision nor changed.
Parent: i7f2d4e6a8b0. Downgrade refuses while any row uses a new value (consent evidence is never dropped).
"""
from typing import Sequence, Union

from alembic import op

revision: str = "j8g3e5f7b9c1"
down_revision: Union[str, None] = "i7f2d4e6a8b0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE user_consents DROP CONSTRAINT ck_user_consents_type")
    op.execute("ALTER TABLE user_consents ADD CONSTRAINT ck_user_consents_type CHECK (consent_type IN ('service_processing', 'ai_training', 'teacher_labeling'))")
    op.execute("ALTER TABLE user_consents DROP CONSTRAINT ck_user_consents_status")
    op.execute("ALTER TABLE user_consents ADD CONSTRAINT ck_user_consents_status CHECK (status IN ('granted', 'withdrawn', 'declined'))")
    op.execute("ALTER TABLE user_consents ADD CONSTRAINT ck_user_consents_declined_labeling CHECK (status <> 'declined' OR consent_type = 'teacher_labeling')")
    op.execute("ALTER TABLE user_consents DROP CONSTRAINT ck_user_consents_source")
    op.execute("ALTER TABLE user_consents ADD CONSTRAINT ck_user_consents_source CHECK (source IN ('login', 'register', 'settings', 'reconsent', 'training_data_page'))")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM user_consents WHERE consent_type = 'teacher_labeling' OR status = 'declined' OR source = 'training_data_page') THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of j8g3e5f7b9c1: user_consents holds teacher-labelling consent evidence. Nothing was changed.';
  END IF;
END $$""")
    op.execute("ALTER TABLE user_consents DROP CONSTRAINT ck_user_consents_source")
    op.execute("ALTER TABLE user_consents ADD CONSTRAINT ck_user_consents_source CHECK (source IN ('login', 'register', 'settings', 'reconsent'))")
    op.execute("ALTER TABLE user_consents DROP CONSTRAINT ck_user_consents_declined_labeling")
    op.execute("ALTER TABLE user_consents DROP CONSTRAINT ck_user_consents_status")
    op.execute("ALTER TABLE user_consents ADD CONSTRAINT ck_user_consents_status CHECK (status IN ('granted', 'withdrawn'))")
    op.execute("ALTER TABLE user_consents DROP CONSTRAINT ck_user_consents_type")
    op.execute("ALTER TABLE user_consents ADD CONSTRAINT ck_user_consents_type CHECK (consent_type IN ('service_processing', 'ai_training'))")
