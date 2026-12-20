"""Synthetic gold GOVERNANCE (Round 8): human-vs-scripted annotator registry, usage restriction for workflow-demo items, workflow audit trail.
ADDITIVE. Nothing here touches students, consent, D9 or training_samples.

  synthetic_gold_annotator_registry  APPEND-ONLY attestations by an Admin that an account is a real human (human_teacher / human_admin) or a scripted demo identity (scripted_demo). The latest row wins.
                                     An Admin cannot attest themselves; human_teacher needs a teacher account, human_admin an admin account.
  synthetic_gold_items.usage_restriction  'research' | 'workflow_demo_only'. Workflow-demo / UI-test batches are restricted and can only ever join a `WORKFLOW-DEMO*` dataset.
  trg_sg_ver_human                   a dataset version that is NOT a WORKFLOW-DEMO* one cannot be locked unless EVERY annotation of EVERY member was written by an account whose latest attestation is human_*.
  synthetic_gold_audit               APPEND-ONLY workflow audit events (actor, role, action, item/version, detail).
Parent: t2p6l8n0i2k4. Existing demo rows are classified (restricted) by this migration; no annotation is modified. Downgrade REFUSES while registry/audit rows exist."""
from typing import Sequence, Union

from alembic import op

revision: str = "v4r8n0p2k4m6"
down_revision: Union[str, None] = "t2p6l8n0i2k4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DDL = [
    """CREATE TABLE synthetic_gold_annotator_registry (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  kind varchar(16) NOT NULL CHECK (kind IN ('human_teacher','human_admin','scripted_demo')),
  declared_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  note text NOT NULL CHECK (length(btrim(note)) > 0),
  declared_at timestamptz NOT NULL DEFAULT now()
)""",
    "CREATE INDEX ix_sg_registry_user ON synthetic_gold_annotator_registry (user_id, declared_at DESC)",
    """CREATE TABLE synthetic_gold_audit (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  at timestamptz NOT NULL DEFAULT now(),
  actor_user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  actor_role varchar(16) NOT NULL,
  action varchar(40) NOT NULL,
  item_id uuid REFERENCES synthetic_gold_items(id) ON DELETE RESTRICT,
  version_id uuid REFERENCES synthetic_gold_dataset_versions(id) ON DELETE RESTRICT,
  detail jsonb NOT NULL DEFAULT '{}'::jsonb
)""",
    "CREATE INDEX ix_sg_audit_at ON synthetic_gold_audit (at DESC)",
    "ALTER TABLE synthetic_gold_items ADD COLUMN usage_restriction varchar(24) NOT NULL DEFAULT 'research' CHECK (usage_restriction IN ('research','workflow_demo_only'))",
    "UPDATE synthetic_gold_items SET usage_restriction = 'workflow_demo_only' WHERE batch ILIKE '%WORKFLOW-DEMO%' OR batch ILIKE '%UI-TEST%'",
    """CREATE OR REPLACE FUNCTION synthetic_gold_registry_guard() RETURNS trigger AS $$
DECLARE r text;
BEGIN
  IF TG_OP <> 'INSERT' THEN RAISE EXCEPTION 'synthetic_gold_annotator_registry is append-only (a change is a new attestation)'; END IF;
  IF (SELECT role::text FROM users WHERE id = NEW.declared_by) IS DISTINCT FROM 'admin' THEN RAISE EXCEPTION 'only an Admin attests an annotator'; END IF;
  IF NEW.declared_by = NEW.user_id THEN RAISE EXCEPTION 'nobody attests themselves'; END IF;
  SELECT role::text INTO r FROM users WHERE id = NEW.user_id;
  IF NEW.kind = 'human_teacher' AND r IS DISTINCT FROM 'teacher' THEN RAISE EXCEPTION 'human_teacher needs a teacher account'; END IF;
  IF NEW.kind = 'human_admin' AND r IS DISTINCT FROM 'admin' THEN RAISE EXCEPTION 'human_admin needs an admin account'; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_sg_registry_guard BEFORE INSERT OR UPDATE OR DELETE ON synthetic_gold_annotator_registry FOR EACH ROW EXECUTE FUNCTION synthetic_gold_registry_guard()",
    "CREATE TRIGGER trg_sg_audit_append_only BEFORE UPDATE OR DELETE ON synthetic_gold_audit FOR EACH ROW EXECUTE FUNCTION training_append_only()",
    """CREATE OR REPLACE FUNCTION synthetic_gold_items_restrict() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND NEW.usage_restriction IS DISTINCT FROM OLD.usage_restriction THEN RAISE EXCEPTION 'the usage restriction of an item never changes'; END IF;
  IF (NEW.batch ILIKE '%WORKFLOW-DEMO%' OR NEW.batch ILIKE '%UI-TEST%') AND NEW.usage_restriction <> 'workflow_demo_only' THEN
    RAISE EXCEPTION 'workflow-demo / UI-test items must be workflow_demo_only'; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_sg_items_restrict BEFORE INSERT OR UPDATE ON synthetic_gold_items FOR EACH ROW EXECUTE FUNCTION synthetic_gold_items_restrict()",
    """CREATE OR REPLACE FUNCTION synthetic_gold_members_restrict() RETURNS trigger AS $$
DECLARE vname text; restr text;
BEGIN
  SELECT name INTO vname FROM synthetic_gold_dataset_versions WHERE id = NEW.version_id;
  SELECT usage_restriction INTO restr FROM synthetic_gold_items WHERE id = NEW.item_id;
  IF restr = 'workflow_demo_only' AND vname NOT LIKE 'WORKFLOW-DEMO%' THEN
    RAISE EXCEPTION 'a workflow-demo item can never join a training / validation / evaluation dataset'; END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_sg_mem_restrict BEFORE INSERT OR UPDATE ON synthetic_gold_dataset_members FOR EACH ROW EXECUTE FUNCTION synthetic_gold_members_restrict()",
    """CREATE OR REPLACE FUNCTION synthetic_gold_versions_human() RETURNS trigger AS $$
BEGIN
  IF NEW.status = 'locked' AND OLD.status <> 'locked' AND NEW.name NOT LIKE 'WORKFLOW-DEMO%' THEN
    IF EXISTS (SELECT 1 FROM synthetic_gold_dataset_members m JOIN synthetic_gold_items i ON i.id = m.item_id
               WHERE m.version_id = NEW.id AND i.usage_restriction = 'workflow_demo_only') THEN
      RAISE EXCEPTION 'a workflow-demo item can never join a training / validation / evaluation dataset'; END IF;
    IF EXISTS (SELECT 1 FROM synthetic_gold_dataset_members m JOIN synthetic_gold_annotations a ON a.item_id = m.item_id
               WHERE m.version_id = NEW.id AND COALESCE((SELECT r.kind FROM synthetic_gold_annotator_registry r WHERE r.user_id = a.annotator_user_id
                                                         ORDER BY r.declared_at DESC, r.id DESC LIMIT 1), 'unregistered') NOT IN ('human_teacher','human_admin')) THEN
      RAISE EXCEPTION 'every annotation in a non-demo dataset must come from an Admin-attested human annotator (scripted / unregistered accounts are refused)'; END IF;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    "CREATE TRIGGER trg_sg_ver_human BEFORE UPDATE ON synthetic_gold_dataset_versions FOR EACH ROW EXECUTE FUNCTION synthetic_gold_versions_human()",
]


def upgrade() -> None:
    for stmt in DDL:
        op.execute(stmt)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM synthetic_gold_annotator_registry) OR EXISTS (SELECT 1 FROM synthetic_gold_audit) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of v4r8n0p2k4m6: attestations and audit events are evidence. Nothing was changed.';
  END IF;
END $$""")
    for stmt in ("DROP TRIGGER trg_sg_ver_human ON synthetic_gold_dataset_versions", "DROP TRIGGER trg_sg_mem_restrict ON synthetic_gold_dataset_members",
                 "DROP TRIGGER trg_sg_items_restrict ON synthetic_gold_items", "ALTER TABLE synthetic_gold_items DROP COLUMN usage_restriction",
                 "DROP TABLE synthetic_gold_audit", "DROP TABLE synthetic_gold_annotator_registry"):
        op.execute(stmt)
    for f in ("synthetic_gold_versions_human", "synthetic_gold_members_restrict", "synthetic_gold_items_restrict", "synthetic_gold_registry_guard"):
        op.execute(f"DROP FUNCTION IF EXISTS {f}()")
