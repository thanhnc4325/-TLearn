"""Synthetic gold-label WORKFLOW (Round 7): teachers label TTS/research recordings, two independent blind annotations, adjudication on disagreement, Admin approval, versioned + locked datasets with leakage-safe splits.
ADDITIVE ONLY. Nothing here touches training_samples, students, consent or the D9 guards: these tables hold ONLY developer-made synthetic recordings (provenance 'synthetic_tts') and the datasets they produce are
labelled `synthetic_research` -- never production gold, never real speech, never a statement of model quality.

  synthetic_gold_items               immutable identity (audio sha256, reference transcript, CEFR level, topic, script_group = leakage unit, hidden design_intent); only the one-time rejection or the one-time
                                     Admin approval (approved_by/at + finalised_scores) may be written. Approval requires first+second annotations and, when they disagree by > 10 %, an adjudication.
  synthetic_gold_annotations         APPEND-ONLY, rounds first / second / adjudication, 4 rubric dimensions in 0.5 steps (content 40, grammar 25, vocabulary 20, fluency 15). The model output is never stored here.
  synthetic_gold_dataset_versions    draft -> locked (once). Locking requires every member to have a split and refuses leakage (same script_group or same normalised reference transcript in two splits).
  synthetic_gold_dataset_members     writable only while the version is draft; frozen after the lock.
Parent: s1o5k7m9h1j3. Downgrade REFUSES while any item exists (human labels are never destroyed by a downgrade)."""
from typing import Sequence, Union

from alembic import op

revision: str = "t2p6l8n0i2k4"
down_revision: Union[str, None] = "s1o5k7m9h1j3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = [
    """CREATE TABLE synthetic_gold_items (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  batch varchar(64) NOT NULL,
  cefr_level varchar(2) NOT NULL,
  topic varchar(255) NOT NULL,
  script_group varchar(120) NOT NULL,
  reference_transcript text NOT NULL,
  audio_ref varchar(512) NOT NULL,
  audio_sha256 varchar(64) NOT NULL UNIQUE,
  voice varchar(80) NOT NULL,
  design_intent jsonb NOT NULL,
  provenance varchar(30) NOT NULL DEFAULT 'synthetic_tts',
  created_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  rejected_reason text,
  rejected_at timestamptz,
  approved_by uuid REFERENCES users(id) ON DELETE RESTRICT,
  approved_at timestamptz,
  finalised_scores jsonb,
  CONSTRAINT ck_sg_items_level CHECK (cefr_level IN ('A1','A2','B1','B2','C1','C2')),
  CONSTRAINT ck_sg_items_prov CHECK (provenance IN ('synthetic_tts','synthetic_developer')),
  CONSTRAINT ck_sg_items_sha CHECK (char_length(audio_sha256) = 64),
  CONSTRAINT ck_sg_items_text CHECK (btrim(reference_transcript) <> '' AND btrim(topic) <> '' AND btrim(script_group) <> ''),
  CONSTRAINT ck_sg_items_rej CHECK ((rejected_reason IS NULL) = (rejected_at IS NULL)),
  CONSTRAINT ck_sg_items_appr CHECK ((approved_at IS NULL) = (approved_by IS NULL) AND (approved_at IS NULL) = (finalised_scores IS NULL)),
  CONSTRAINT ck_sg_items_excl CHECK (NOT (rejected_at IS NOT NULL AND approved_at IS NOT NULL))
)""",
    """CREATE TABLE synthetic_gold_annotations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  item_id uuid NOT NULL REFERENCES synthetic_gold_items(id) ON DELETE RESTRICT,
  annotator_user_id uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  round varchar(16) NOT NULL,
  version integer NOT NULL DEFAULT 1,
  content numeric(4,1) NOT NULL,
  grammar numeric(4,1) NOT NULL,
  vocabulary numeric(4,1) NOT NULL,
  fluency numeric(4,1) NOT NULL,
  comment text,
  reason text,
  rubric_version varchar(32) NOT NULL DEFAULT 'speaking_eval_v1',
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_sg_ann_round CHECK (round IN ('first','second','adjudication')),
  CONSTRAINT ck_sg_ann_version CHECK (version >= 1),
  CONSTRAINT ck_sg_ann_ranges CHECK (content BETWEEN 0 AND 40 AND grammar BETWEEN 0 AND 25 AND vocabulary BETWEEN 0 AND 20 AND fluency BETWEEN 0 AND 15),
  CONSTRAINT ck_sg_ann_steps CHECK (content * 2 = floor(content * 2) AND grammar * 2 = floor(grammar * 2) AND vocabulary * 2 = floor(vocabulary * 2) AND fluency * 2 = floor(fluency * 2)),
  CONSTRAINT ck_sg_ann_reason CHECK (round <> 'adjudication' OR (reason IS NOT NULL AND btrim(reason) <> '')),
  CONSTRAINT uq_sg_ann_version UNIQUE (item_id, annotator_user_id, round, version)
)""",
    """CREATE TABLE synthetic_gold_dataset_versions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name varchar(120) NOT NULL,
  version_no integer NOT NULL,
  status varchar(10) NOT NULL DEFAULT 'draft',
  label_kind varchar(30) NOT NULL DEFAULT 'synthetic_research',
  seed integer,
  ratios jsonb,
  content_sha256 varchar(64),
  created_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  locked_by uuid REFERENCES users(id) ON DELETE RESTRICT,
  locked_at timestamptz,
  CONSTRAINT ck_sg_ver_status CHECK (status IN ('draft','locked')),
  CONSTRAINT ck_sg_ver_kind CHECK (label_kind = 'synthetic_research'),
  CONSTRAINT ck_sg_ver_lock CHECK ((status = 'locked') = (locked_at IS NOT NULL AND content_sha256 IS NOT NULL AND locked_by IS NOT NULL)),
  CONSTRAINT uq_sg_ver UNIQUE (name, version_no)
)""",
    """CREATE TABLE synthetic_gold_dataset_members (
  version_id uuid NOT NULL REFERENCES synthetic_gold_dataset_versions(id) ON DELETE RESTRICT,
  item_id uuid NOT NULL REFERENCES synthetic_gold_items(id) ON DELETE RESTRICT,
  split varchar(12),
  final_scores jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (version_id, item_id),
  CONSTRAINT ck_sg_mem_split CHECK (split IS NULL OR split IN ('train','validation','test'))
)""",
    "CREATE INDEX ix_sg_ann_item ON synthetic_gold_annotations (item_id, round, version DESC)",
    "CREATE INDEX ix_sg_ann_annotator ON synthetic_gold_annotations (annotator_user_id, created_at DESC)",
]

# disagreement == app/services/gold_labels.py: any dimension > 10 % of its max, or the totals > 10 (of 100)
_DISAGREE = """(abs(f.content - s.content) > 4 OR abs(f.grammar - s.grammar) > 2.5 OR abs(f.vocabulary - s.vocabulary) > 2 OR abs(f.fluency - s.fluency) > 1.5
     OR abs((f.content + f.grammar + f.vocabulary + f.fluency) - (s.content + s.grammar + s.vocabulary + s.fluency)) > 10)"""

FUNCS = [
    """CREATE OR REPLACE FUNCTION synthetic_gold_items_guard() RETURNS trigger AS $$
DECLARE f record; s record; a record; disagree boolean;
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'synthetic_gold_items rows are never deleted'; END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.batch IS DISTINCT FROM OLD.batch OR NEW.cefr_level IS DISTINCT FROM OLD.cefr_level OR NEW.topic IS DISTINCT FROM OLD.topic
     OR NEW.script_group IS DISTINCT FROM OLD.script_group OR NEW.reference_transcript IS DISTINCT FROM OLD.reference_transcript OR NEW.audio_ref IS DISTINCT FROM OLD.audio_ref
     OR NEW.audio_sha256 IS DISTINCT FROM OLD.audio_sha256 OR NEW.voice IS DISTINCT FROM OLD.voice OR NEW.design_intent IS DISTINCT FROM OLD.design_intent
     OR NEW.provenance IS DISTINCT FROM OLD.provenance OR NEW.created_by IS DISTINCT FROM OLD.created_by OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'the identity of a synthetic gold item is immutable';
  END IF;
  IF OLD.rejected_at IS NOT NULL AND (NEW.rejected_at IS DISTINCT FROM OLD.rejected_at OR NEW.rejected_reason IS DISTINCT FROM OLD.rejected_reason) THEN RAISE EXCEPTION 'a rejection is final'; END IF;
  IF OLD.approved_at IS NOT NULL AND (NEW.approved_at IS DISTINCT FROM OLD.approved_at OR NEW.approved_by IS DISTINCT FROM OLD.approved_by OR NEW.finalised_scores IS DISTINCT FROM OLD.finalised_scores) THEN
    RAISE EXCEPTION 'an approved item is immutable'; END IF;
  IF NEW.approved_at IS NOT NULL AND OLD.approved_at IS NULL THEN
    IF (SELECT role::text FROM users WHERE id = NEW.approved_by) IS DISTINCT FROM 'admin' THEN RAISE EXCEPTION 'only an Admin approves a gold item'; END IF;
    SELECT * INTO f FROM synthetic_gold_annotations WHERE item_id = NEW.id AND round = 'first' ORDER BY version DESC LIMIT 1;
    SELECT * INTO s FROM synthetic_gold_annotations WHERE item_id = NEW.id AND round = 'second' ORDER BY version DESC LIMIT 1;
    IF f.id IS NULL OR s.id IS NULL THEN RAISE EXCEPTION 'approval needs two independent annotations'; END IF;
    disagree := """ + _DISAGREE + """;
    IF disagree AND NOT EXISTS (SELECT 1 FROM synthetic_gold_annotations WHERE item_id = NEW.id AND round = 'adjudication') THEN RAISE EXCEPTION 'the annotations disagree: an adjudication is required before approval'; END IF;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    """CREATE OR REPLACE FUNCTION synthetic_gold_annotations_guard() RETURNS trigger AS $$
DECLARE i record; role_txt text; active boolean; prev_version integer; f record; s record; other_id uuid; disagree boolean;
BEGIN
  IF TG_OP <> 'INSERT' THEN RAISE EXCEPTION 'synthetic_gold_annotations is append-only (corrections are new versions)'; END IF;
  SELECT * INTO i FROM synthetic_gold_items WHERE id = NEW.item_id;
  IF i.id IS NULL THEN RAISE EXCEPTION 'unknown gold item'; END IF;
  IF i.rejected_at IS NOT NULL OR i.approved_at IS NOT NULL THEN RAISE EXCEPTION 'the item is rejected or approved; no further annotations'; END IF;
  SELECT role::text, is_active INTO role_txt, active FROM users WHERE id = NEW.annotator_user_id;
  IF active IS NOT TRUE OR role_txt IS NULL THEN RAISE EXCEPTION 'the annotator must be an active user'; END IF;
  IF NEW.round = 'adjudication' THEN
    IF role_txt NOT IN ('teacher','admin') THEN RAISE EXCEPTION 'only a teacher or admin can adjudicate'; END IF;
  ELSIF role_txt <> 'teacher' THEN RAISE EXCEPTION 'only a teacher can annotate'; END IF;
  SELECT max(version) INTO prev_version FROM synthetic_gold_annotations WHERE item_id = NEW.item_id AND annotator_user_id = NEW.annotator_user_id AND round = NEW.round;
  IF COALESCE(prev_version, 0) + 1 <> NEW.version THEN RAISE EXCEPTION 'annotation versions must be consecutive (expected %)', COALESCE(prev_version, 0) + 1; END IF;
  IF NEW.round = 'first' THEN
    IF EXISTS (SELECT 1 FROM synthetic_gold_annotations WHERE item_id = NEW.item_id AND round = 'first' AND annotator_user_id <> NEW.annotator_user_id) THEN RAISE EXCEPTION 'the first annotation belongs to another annotator'; END IF;
    IF EXISTS (SELECT 1 FROM synthetic_gold_annotations WHERE item_id = NEW.item_id AND round IN ('second','adjudication')) THEN RAISE EXCEPTION 'the first annotation is closed once the second exists'; END IF;
  ELSIF NEW.round = 'second' THEN
    SELECT annotator_user_id INTO other_id FROM synthetic_gold_annotations WHERE item_id = NEW.item_id AND round = 'first' LIMIT 1;
    IF other_id IS NULL THEN RAISE EXCEPTION 'the second annotation needs the first'; END IF;
    IF other_id = NEW.annotator_user_id THEN RAISE EXCEPTION 'the second annotator must be a different person'; END IF;
    IF EXISTS (SELECT 1 FROM synthetic_gold_annotations WHERE item_id = NEW.item_id AND round = 'second' AND annotator_user_id <> NEW.annotator_user_id) THEN RAISE EXCEPTION 'the second annotation belongs to another annotator'; END IF;
    IF EXISTS (SELECT 1 FROM synthetic_gold_annotations WHERE item_id = NEW.item_id AND round = 'adjudication') THEN RAISE EXCEPTION 'the second annotation is closed once adjudicated'; END IF;
  ELSE
    IF EXISTS (SELECT 1 FROM synthetic_gold_annotations WHERE item_id = NEW.item_id AND round = 'adjudication' AND annotator_user_id <> NEW.annotator_user_id) THEN RAISE EXCEPTION 'the adjudication belongs to another person'; END IF;
    IF EXISTS (SELECT 1 FROM synthetic_gold_annotations WHERE item_id = NEW.item_id AND round IN ('first','second') AND annotator_user_id = NEW.annotator_user_id) THEN RAISE EXCEPTION 'the adjudicator must be a third person'; END IF;
    SELECT * INTO f FROM synthetic_gold_annotations WHERE item_id = NEW.item_id AND round = 'first' ORDER BY version DESC LIMIT 1;
    SELECT * INTO s FROM synthetic_gold_annotations WHERE item_id = NEW.item_id AND round = 'second' ORDER BY version DESC LIMIT 1;
    IF f.id IS NULL OR s.id IS NULL THEN RAISE EXCEPTION 'adjudication needs both annotations'; END IF;
    disagree := """ + _DISAGREE + """;
    IF NOT disagree THEN RAISE EXCEPTION 'adjudication is only for annotations that disagree by more than 10 percent'; END IF;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    """CREATE OR REPLACE FUNCTION synthetic_gold_versions_guard() RETURNS trigger AS $$
DECLARE n_members integer; n_unsplit integer; leak text;
BEGIN
  IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'dataset versions are never deleted'; END IF;
  IF OLD.status = 'locked' THEN RAISE EXCEPTION 'a locked dataset version is immutable'; END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.name IS DISTINCT FROM OLD.name OR NEW.version_no IS DISTINCT FROM OLD.version_no OR NEW.created_by IS DISTINCT FROM OLD.created_by THEN
    RAISE EXCEPTION 'the identity of a dataset version is immutable'; END IF;
  IF NEW.status = 'locked' THEN
    SELECT count(*), count(*) FILTER (WHERE split IS NULL) INTO n_members, n_unsplit FROM synthetic_gold_dataset_members WHERE version_id = NEW.id;
    IF n_members = 0 THEN RAISE EXCEPTION 'nothing to lock'; END IF;
    IF n_unsplit > 0 THEN RAISE EXCEPTION 'every member needs a split before the lock'; END IF;
    IF EXISTS (SELECT 1 FROM synthetic_gold_dataset_members m JOIN synthetic_gold_items i ON i.id = m.item_id WHERE m.version_id = NEW.id AND i.approved_at IS NULL) THEN
      RAISE EXCEPTION 'only Admin-approved items can be locked into a dataset'; END IF;
    SELECT string_agg(DISTINCT g, ', ') INTO leak FROM (
      SELECT i.script_group AS g FROM synthetic_gold_dataset_members m JOIN synthetic_gold_items i ON i.id = m.item_id WHERE m.version_id = NEW.id GROUP BY i.script_group HAVING count(DISTINCT m.split) > 1
      UNION ALL
      SELECT lower(btrim(i.reference_transcript)) FROM synthetic_gold_dataset_members m JOIN synthetic_gold_items i ON i.id = m.item_id WHERE m.version_id = NEW.id GROUP BY lower(btrim(i.reference_transcript)) HAVING count(DISTINCT m.split) > 1) q;
    IF leak IS NOT NULL THEN RAISE EXCEPTION 'split leakage: the same script group / reference transcript appears in more than one split (%)', left(leak, 200); END IF;
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql""",
    """CREATE OR REPLACE FUNCTION synthetic_gold_members_guard() RETURNS trigger AS $$
DECLARE st text; ap timestamptz;
BEGIN
  SELECT status INTO st FROM synthetic_gold_dataset_versions WHERE id = COALESCE(NEW.version_id, OLD.version_id);
  IF st IS DISTINCT FROM 'draft' THEN RAISE EXCEPTION 'the dataset version is locked; its members are frozen'; END IF;
  IF TG_OP = 'INSERT' THEN
    SELECT approved_at INTO ap FROM synthetic_gold_items WHERE id = NEW.item_id;
    IF ap IS NULL THEN RAISE EXCEPTION 'only Admin-approved items can join a dataset'; END IF;
  ELSIF TG_OP = 'UPDATE' THEN
    IF NEW.version_id IS DISTINCT FROM OLD.version_id OR NEW.item_id IS DISTINCT FROM OLD.item_id OR NEW.final_scores IS DISTINCT FROM OLD.final_scores THEN
      RAISE EXCEPTION 'only the split of a draft member can change'; END IF;
  END IF;
  RETURN COALESCE(NEW, OLD);
END $$ LANGUAGE plpgsql""",
]
TRIGGERS = [
    "CREATE TRIGGER trg_sg_items_guard BEFORE UPDATE OR DELETE ON synthetic_gold_items FOR EACH ROW EXECUTE FUNCTION synthetic_gold_items_guard()",
    "CREATE TRIGGER trg_sg_ann_guard BEFORE INSERT OR UPDATE OR DELETE ON synthetic_gold_annotations FOR EACH ROW EXECUTE FUNCTION synthetic_gold_annotations_guard()",
    "CREATE TRIGGER trg_sg_ver_guard BEFORE UPDATE OR DELETE ON synthetic_gold_dataset_versions FOR EACH ROW EXECUTE FUNCTION synthetic_gold_versions_guard()",
    "CREATE TRIGGER trg_sg_mem_guard BEFORE INSERT OR UPDATE OR DELETE ON synthetic_gold_dataset_members FOR EACH ROW EXECUTE FUNCTION synthetic_gold_members_guard()",
]


def upgrade() -> None:
    for stmt in TABLES + FUNCS + TRIGGERS:
        op.execute(stmt)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM synthetic_gold_items) THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of t2p6l8n0i2k4: synthetic gold items/annotations are human work. Nothing was changed.';
  END IF;
END $$""")
    for t in ("synthetic_gold_dataset_members", "synthetic_gold_dataset_versions", "synthetic_gold_annotations", "synthetic_gold_items"):
        op.execute(f"DROP TABLE {t}")
    for f in ("synthetic_gold_members_guard", "synthetic_gold_versions_guard", "synthetic_gold_annotations_guard", "synthetic_gold_items_guard"):
        op.execute(f"DROP FUNCTION IF EXISTS {f}()")
