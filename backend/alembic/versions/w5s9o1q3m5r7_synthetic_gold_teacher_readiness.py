"""Synthetic gold TEACHER READINESS (Round 9): assignments, guide acknowledgement, "cannot assess" declarations, and a database rule that research items can only be labelled by attested humans.
ADDITIVE. Nothing here touches students, consent, D9 or training_samples.

  synthetic_gold_assignments   APPEND-ONLY. An Admin assigns / unassigns an item to an attested human teacher; the latest row per (item, teacher) wins. When an item has at least one active assignment
                               only the assigned teachers can see it. An assignment never creates a label.
  synthetic_gold_guide_acks    APPEND-ONLY. A teacher acknowledges a version of the labelling guide (required before labelling research items).
  synthetic_gold_skips         APPEND-ONLY. A teacher declares an item "cannot assess reliably" with a reason (nobody is forced to label what they cannot judge); it never counts as a label.
  trg_sg_ann_human             an annotation on a `research` item must come from an account whose latest Admin attestation is human_teacher (rounds first/second) or human_teacher/human_admin
                               (adjudication). Without it an unattested/scripted account could burn a labelling round for ever (annotations are append-only).
Parent: v4r8n0p2k4m6. Downgrade REFUSES while any of these rows exist."""
from typing import Sequence, Union

from alembic import op

revision: str = "w5s9o1q3m5r7"
down_revision: Union[str, None] = "v4r8n0p2k4m6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DDL = [
    """CREATE TABLE synthetic_gold_assignments (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  item_id uuid NOT NULL REFERENCES synthetic_gold_items(id) ON DELETE RESTRICT,
  teacher_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  action varchar(10) NOT NULL CHECK (action IN ('assign','unassign')),
  assigned_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  note text,
  created_at timestamptz NOT NULL DEFAULT now()
)""",
    "CREATE INDEX ix_sg_assign_item ON synthetic_gold_assignments (item_id, teacher_id, created_at DESC)",
    """CREATE TABLE synthetic_gold_guide_acks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  guide_version varchar(32) NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
)""",
    "CREATE INDEX ix_sg_ack_user ON synthetic_gold_guide_acks (user_id, guide_version)",
    """CREATE TABLE synthetic_gold_skips (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  item_id uuid NOT NULL REFERENCES synthetic_gold_items(id) ON DELETE RESTRICT,
  teacher_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  reason text NOT NULL CHECK (length(btrim(reason)) > 0),
  created_at timestamptz NOT NULL DEFAULT now()
)""",
    "CREATE INDEX ix_sg_skip_item ON synthetic_gold_skips (item_id)",
    """CREATE OR REPLACE FUNCTION synthetic_gold_assignments_guard() RETURNS trigger AS $$
DECLARE k text;
BEGIN
  IF TG_OP <> 'INSERT' THEN RAISE EXCEPTION 'synthetic_gold_assignments is append-only'; END IF;
  IF (SELECT role::text FROM users WHERE id = NEW.assigned_by) IS DISTINCT FROM 'admin' THEN RAISE EXCEPTION 'only an Admin assigns items'; END IF;
  IF NEW.action = 'assign' THEN
    SELECT r.kind INTO k FROM synthetic_gold_annotator_registry r WHERE r.user_id = NEW.teacher_id ORDER BY r.declared_at DESC, r.id DESC LIMIT 1;
    IF k IS DISTINCT FROM 'human_teacher' THEN RAISE EXCEPTION 'an item can only be assigned to an Admin-attested human teacher'; END IF;
    IF EXISTS (SELECT 1 FROM synthetic_gold_items WHERE id = NEW.item_id AND (rejected_at IS NOT NULL OR approved_at IS NOT NULL)) THEN RAISE EXCEPTION 'the item is already decided'; END IF;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_sg_assign_guard BEFORE INSERT OR UPDATE OR DELETE ON synthetic_gold_assignments FOR EACH ROW EXECUTE FUNCTION synthetic_gold_assignments_guard()",
    "CREATE TRIGGER trg_sg_ack_append_only BEFORE UPDATE OR DELETE ON synthetic_gold_guide_acks FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    "CREATE TRIGGER trg_sg_skip_append_only BEFORE UPDATE OR DELETE ON synthetic_gold_skips FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    """CREATE OR REPLACE FUNCTION synthetic_gold_annotations_human() RETURNS trigger AS $$
DECLARE restr text; k text;
BEGIN
  SELECT usage_restriction INTO restr FROM synthetic_gold_items WHERE id = NEW.item_id;
  IF restr = 'research' THEN
    SELECT r.kind INTO k FROM synthetic_gold_annotator_registry r WHERE r.user_id = NEW.annotator_user_id ORDER BY r.declared_at DESC, r.id DESC LIMIT 1;
    IF NEW.round = 'adjudication' THEN
      IF k IS NULL OR k NOT IN ('human_teacher','human_admin') THEN RAISE EXCEPTION 'a research item can only be adjudicated by an Admin-attested human'; END IF;
    ELSIF k IS DISTINCT FROM 'human_teacher' THEN
      RAISE EXCEPTION 'a research item can only be labelled by an Admin-attested human teacher (scripted or unregistered accounts are refused)';
    END IF;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_sg_ann_human BEFORE INSERT ON synthetic_gold_annotations FOR EACH ROW EXECUTE FUNCTION synthetic_gold_annotations_human()",
]


def upgrade() -> None:
    for stmt in DDL:
        op.execute(stmt)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM synthetic_gold_assignments) OR EXISTS (SELECT 1 FROM synthetic_gold_guide_acks) OR EXISTS (SELECT 1 FROM synthetic_gold_skips) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of w5s9o1q3m5r7: assignments, acknowledgements and skips are evidence. Nothing was changed.';
  END IF;
END $$""")
    for stmt in ("DROP TRIGGER trg_sg_ann_human ON synthetic_gold_annotations", "DROP TABLE synthetic_gold_skips", "DROP TABLE synthetic_gold_guide_acks", "DROP TABLE synthetic_gold_assignments"):
        op.execute(stmt)
    for f in ("synthetic_gold_annotations_human", "synthetic_gold_assignments_guard"):
        op.execute(f"DROP FUNCTION IF EXISTS {f}()")
