"""add training data core (DS-1): consents, samples, revisions, scores, annotations, reviews,
AI reveals, benchmark exclusions, datasets, immutable dataset versions/members.

Revision ID: b3e8c1f45d92
Revises: a1c4e9d27b30
Create Date: 2026-11-09

ADDITIVE ONLY -- new enums/tables/functions/triggers; no existing table is touched; the 27
historical speaking_submissions are NOT copied or linked (they have no consent and cannot enter).
NOT APPLIED to any database by the author: needs an approved change request (fresh backup, review
of `alembic upgrade --sql`, rehearsal on a scratch database -- already done once, see
docs/TLEARN_TRAINING_DATA_IMPLEMENTATION_REPORT.md). Hand-written (no autogenerate).
Chained after the model-registry migration (a1c4e9d27b30), which is also unapplied.

downgrade() drops exactly what this revision created.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "b3e8c1f45d92"
down_revision: Union[str, None] = "a1c4e9d27b30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ENUMS = {
    "training_source_type": ("student", "teacher", "external"),
    "training_task_type": ("asr", "speaking_scoring", "pronunciation", "dialogue_evaluation"),
    "training_sample_status": (
        "pending_teacher_review", "pending_admin", "needs_correction", "approved", "rejected", "withdrawn",
    ),
    "training_consent_status": ("granted", "withdrawn"),
    "training_review_stage": ("teacher", "admin"),
    "training_review_decision": ("submitted", "approved", "rejected", "needs_correction"),
    "training_dataset_version_status": ("draft", "locked"),
    "training_split": ("train", "validation", "test"),
}


def E(name: str) -> pg.ENUM:
    return pg.ENUM(*ENUMS[name], name=name, create_type=False)


def uuid_pk() -> sa.Column:
    return sa.Column("id", pg.UUID(as_uuid=True), primary_key=True)


def ts(name: str = "created_at") -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def fk(table: str, col: str = "id", ondelete: str = "RESTRICT") -> sa.ForeignKey:
    return sa.ForeignKey(f"{table}.{col}", ondelete=ondelete)


APPEND_ONLY_FN = """
CREATE OR REPLACE FUNCTION training_append_only() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION '% is append-only (% rejected)', TG_TABLE_NAME, TG_OP
    USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;
"""

SAMPLE_GUARD_FN = """
CREATE OR REPLACE FUNCTION training_samples_guard() RETURNS trigger AS $$
DECLARE
  consent_status training_consent_status;
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'training_samples rows cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;

  IF TG_OP = 'INSERT' THEN
    IF NEW.source_type = 'external' AND NEW.status <> 'pending_admin' THEN
      RAISE EXCEPTION 'external samples must start as pending_admin' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.source_type IN ('student', 'teacher') AND NEW.status <> 'pending_teacher_review' THEN
      RAISE EXCEPTION 'student/teacher samples must start as pending_teacher_review' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.source_type = 'student' THEN
      SELECT status INTO consent_status FROM training_consents
        WHERE source_record_type = 'speaking_submission' AND source_record_id = NEW.source_record_id
        ORDER BY seq DESC LIMIT 1;
      IF consent_status IS DISTINCT FROM 'granted' THEN
        RAISE EXCEPTION 'a student sample requires an effective granted consent for this recording'
          USING ERRCODE = 'integrity_constraint_violation';
      END IF;
    END IF;
    RETURN NEW;
  END IF;

  -- UPDATE: originals are immutable; only status may change
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.source_type IS DISTINCT FROM OLD.source_type
     OR NEW.task_type IS DISTINCT FROM OLD.task_type OR NEW.source_record_id IS DISTINCT FROM OLD.source_record_id
     OR NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id OR NEW.source_group IS DISTINCT FROM OLD.source_group
     OR NEW.language IS DISTINCT FROM OLD.language OR NEW.difficulty IS DISTINCT FROM OLD.difficulty
     OR NEW.audio_ref IS DISTINCT FROM OLD.audio_ref OR NEW.audio_sha256 IS DISTINCT FROM OLD.audio_sha256
     OR NEW.original_transcript IS DISTINCT FROM OLD.original_transcript
     OR NEW.original_transcript_words IS DISTINCT FROM OLD.original_transcript_words
     OR NEW.ai_evaluation IS DISTINCT FROM OLD.ai_evaluation
     OR NEW.ai_model_snapshot IS DISTINCT FROM OLD.ai_model_snapshot
     OR NEW.context IS DISTINCT FROM OLD.context
     OR NEW.original_sha256 IS DISTINCT FROM OLD.original_sha256
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'training_samples original columns are immutable (corrections are revisions)'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;

  IF NEW.status IS DISTINCT FROM OLD.status THEN
    IF NOT (
         (OLD.status = 'pending_teacher_review' AND NEW.status IN ('pending_admin', 'withdrawn'))
      OR (OLD.status = 'pending_admin' AND NEW.status IN ('approved', 'rejected', 'needs_correction', 'withdrawn'))
      OR (OLD.status = 'needs_correction' AND NEW.status IN ('pending_teacher_review', 'withdrawn'))
      OR (OLD.status = 'approved' AND NEW.status = 'withdrawn')
    ) THEN
      RAISE EXCEPTION 'illegal training_samples transition % -> %', OLD.status, NEW.status
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'pending_admin' AND OLD.status = 'pending_teacher_review' AND NEW.source_type = 'external' THEN
      RAISE EXCEPTION 'external samples have no teacher stage' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'approved' THEN
      IF NOT EXISTS (SELECT 1 FROM training_sample_reviews WHERE sample_id = NEW.id
                     AND stage = 'admin' AND decision = 'approved') THEN
        RAISE EXCEPTION 'approval requires an admin approval review row' USING ERRCODE = 'integrity_constraint_violation';
      END IF;
      IF NEW.source_type <> 'external' AND NOT EXISTS (
           SELECT 1 FROM training_sample_reviews WHERE sample_id = NEW.id
           AND stage = 'teacher' AND decision = 'submitted') THEN
        RAISE EXCEPTION 'approval requires a teacher submission' USING ERRCODE = 'integrity_constraint_violation';
      END IF;
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

REVISION_GUARD_FN = """
CREATE OR REPLACE FUNCTION training_revisions_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP <> 'INSERT' THEN
    RAISE EXCEPTION 'training_sample_revisions is append-only' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.independent AND EXISTS (SELECT 1 FROM training_ai_reveals
                                 WHERE sample_id = NEW.sample_id AND user_id = NEW.author_user_id) THEN
    RAISE EXCEPTION 'an independent revision cannot be recorded after the AI result was revealed to the author'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

REVEAL_GUARD_FN = """
CREATE OR REPLACE FUNCTION training_reveals_guard() RETURNS trigger AS $$
DECLARE
  task training_task_type;
BEGIN
  IF TG_OP <> 'INSERT' THEN
    RAISE EXCEPTION 'training_ai_reveals is append-only' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT task_type INTO task FROM training_samples WHERE id = NEW.sample_id;
  IF task = 'speaking_scoring' AND NOT EXISTS (
       SELECT 1 FROM training_sample_revisions r
       WHERE r.sample_id = NEW.sample_id AND r.author_user_id = NEW.user_id AND r.independent
         AND (SELECT count(*) FROM training_sample_scores s WHERE s.revision_id = r.id) = 4) THEN
    RAISE EXCEPTION 'AI result cannot be revealed before the reviewer recorded complete independent scores'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

VERSION_GUARD_FN = """
CREATE OR REPLACE FUNCTION training_versions_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status = 'locked' THEN
      RAISE EXCEPTION 'a locked dataset version cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE' THEN
    IF OLD.status = 'locked' THEN
      RAISE EXCEPTION 'a locked dataset version is immutable' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'locked' AND (NEW.content_sha256 IS NULL OR COALESCE(NEW.member_count, 0) < 1
                                  OR NEW.locked_at IS NULL) THEN
      RAISE EXCEPTION 'locking requires content hash, members and a lock time' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

MEMBER_GUARD_FN = """
CREATE OR REPLACE FUNCTION training_members_guard() RETURNS trigger AS $$
DECLARE
  v training_dataset_versions%ROWTYPE;
  ds_task training_task_type;
  smp training_samples%ROWTYPE;
  consent_status training_consent_status;
  vid uuid;
BEGIN
  vid := CASE WHEN TG_OP = 'DELETE' THEN OLD.version_id ELSE NEW.version_id END;
  SELECT * INTO v FROM training_dataset_versions WHERE id = vid;
  IF v.status = 'locked' THEN
    RAISE EXCEPTION 'members of a locked dataset version are immutable (%)', TG_OP
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  IF TG_OP = 'UPDATE' THEN
    IF NEW.sample_id IS DISTINCT FROM OLD.sample_id OR NEW.version_id IS DISTINCT FROM OLD.version_id
       OR NEW.audio_sha256 IS DISTINCT FROM OLD.audio_sha256 OR NEW.source_group IS DISTINCT FROM OLD.source_group THEN
      RAISE EXCEPTION 'only the split of a draft member can change' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
  END IF;

  SELECT * INTO smp FROM training_samples WHERE id = NEW.sample_id;
  SELECT task_type INTO ds_task FROM training_datasets WHERE id = v.dataset_id;
  IF smp.status <> 'approved' THEN
    RAISE EXCEPTION 'only approved samples can join a dataset (sample is %)', smp.status USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF smp.task_type <> ds_task THEN
    RAISE EXCEPTION 'sample task_type % does not match dataset task_type %', smp.task_type, ds_task USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.audio_sha256 IS DISTINCT FROM smp.audio_sha256 OR NEW.source_group IS DISTINCT FROM smp.source_group
     OR NEW.source_type IS DISTINCT FROM smp.source_type THEN
    RAISE EXCEPTION 'member copy columns must equal the sample' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF EXISTS (SELECT 1 FROM training_benchmark_exclusions e
             WHERE (e.kind = 'sample_id' AND e.value = smp.id::text)
                OR (e.kind = 'audio_sha256' AND e.value = smp.audio_sha256)
                OR (e.kind = 'source_group' AND e.value = smp.source_group)) THEN
    RAISE EXCEPTION 'sample is excluded from training (benchmark/test leakage guard)' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF smp.source_type = 'student' THEN
    SELECT status INTO consent_status FROM training_consents
      WHERE source_record_type = 'speaking_submission' AND source_record_id = smp.source_record_id
      ORDER BY seq DESC LIMIT 1;
    IF consent_status IS DISTINCT FROM 'granted' THEN
      RAISE EXCEPTION 'student sample has no effective consent' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

TRIGGERS = [
    ("trg_training_consents_append_only", "training_consents", "BEFORE UPDATE OR DELETE", "training_append_only"),
    ("trg_training_scores_append_only", "training_sample_scores", "BEFORE UPDATE OR DELETE", "training_append_only"),
    ("trg_training_annotations_append_only", "training_sample_annotations", "BEFORE UPDATE OR DELETE", "training_append_only"),
    ("trg_training_reviews_append_only", "training_sample_reviews", "BEFORE UPDATE OR DELETE", "training_append_only"),
    ("trg_training_exclusions_append_only", "training_benchmark_exclusions", "BEFORE UPDATE OR DELETE", "training_append_only"),
    ("trg_training_revisions_guard", "training_sample_revisions", "BEFORE INSERT OR UPDATE OR DELETE", "training_revisions_guard"),
    ("trg_training_reveals_guard", "training_ai_reveals", "BEFORE INSERT OR UPDATE OR DELETE", "training_reveals_guard"),
    ("trg_training_samples_guard", "training_samples", "BEFORE INSERT OR UPDATE OR DELETE", "training_samples_guard"),
    ("trg_training_versions_guard", "training_dataset_versions", "BEFORE UPDATE OR DELETE", "training_versions_guard"),
    ("trg_training_members_guard", "training_dataset_members", "BEFORE INSERT OR UPDATE OR DELETE", "training_members_guard"),
]


def upgrade() -> None:
    bind = op.get_bind()
    for name in ENUMS:
        E(name).create(bind, checkfirst=True)

    op.create_table(
        "training_consents",
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("user_id", pg.UUID(as_uuid=True), fk("users"), nullable=False),
        sa.Column("source_record_type", sa.String(50), nullable=False),
        sa.Column("source_record_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("status", E("training_consent_status"), nullable=False),
        sa.Column("policy_version", sa.String(50), nullable=False),
        sa.Column("policy_text_sha256", sa.String(64), nullable=False),
        ts(),
    )
    op.create_index("ix_training_consents_record", "training_consents", ["source_record_type", "source_record_id", "seq"])

    op.create_table(
        "training_samples",
        uuid_pk(),
        sa.Column("source_type", E("training_source_type"), nullable=False),
        sa.Column("task_type", E("training_task_type"), nullable=False),
        sa.Column("source_record_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", pg.UUID(as_uuid=True), fk("users")),
        sa.Column("source_group", sa.String(255), nullable=False),
        sa.Column("language", sa.String(16), nullable=False),
        sa.Column("difficulty", sa.String(32)),
        sa.Column("audio_ref", sa.String(1024), nullable=False),
        sa.Column("audio_sha256", sa.String(64), nullable=False),
        sa.Column("original_transcript", sa.Text()),
        sa.Column("original_transcript_words", pg.JSONB()),
        sa.Column("ai_evaluation", pg.JSONB()),
        sa.Column("ai_model_snapshot", pg.JSONB()),
        sa.Column("context", pg.JSONB()),
        sa.Column("original_sha256", sa.String(64), nullable=False),
        sa.Column("status", E("training_sample_status"), nullable=False),
        ts(),
        sa.UniqueConstraint("source_type", "source_record_id", "task_type", name="uq_training_samples_source"),
        sa.CheckConstraint("char_length(audio_sha256) = 64", name="ck_training_samples_sha"),
    )
    op.create_index("ix_training_samples_status", "training_samples", ["status"])
    op.create_index("ix_training_samples_audio_sha", "training_samples", ["audio_sha256"])
    op.create_index("ix_training_samples_owner", "training_samples", ["owner_user_id"])

    op.create_table(
        "training_sample_revisions",
        uuid_pk(),
        sa.Column("sample_id", pg.UUID(as_uuid=True), fk("training_samples"), nullable=False),
        sa.Column("revision_no", sa.Integer(), nullable=False),
        sa.Column("author_user_id", pg.UUID(as_uuid=True), fk("users"), nullable=False),
        sa.Column("corrected_transcript", sa.Text()),
        sa.Column("comment", sa.Text()),
        sa.Column("independent", sa.Boolean(), nullable=False, server_default=sa.false()),
        ts(),
        sa.UniqueConstraint("sample_id", "revision_no", name="uq_training_revisions_no"),
    )
    op.create_index("ix_training_revisions_sample", "training_sample_revisions", ["sample_id"])

    op.create_table(
        "training_sample_scores",
        uuid_pk(),
        sa.Column("revision_id", pg.UUID(as_uuid=True), fk("training_sample_revisions"), nullable=False),
        sa.Column("dimension", sa.String(32), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        ts(),
        sa.UniqueConstraint("revision_id", "dimension", name="uq_training_scores_dim"),
        sa.CheckConstraint("score >= 0", name="ck_training_scores_nonneg"),
    )

    op.create_table(
        "training_sample_annotations",
        uuid_pk(),
        sa.Column("sample_id", pg.UUID(as_uuid=True), fk("training_samples"), nullable=False),
        sa.Column("author_user_id", pg.UUID(as_uuid=True), fk("users"), nullable=False),
        sa.Column("kind", sa.String(50), nullable=False),
        sa.Column("payload", pg.JSONB(), nullable=False),
        ts(),
    )
    op.create_index("ix_training_annotations_sample", "training_sample_annotations", ["sample_id"])

    op.create_table(
        "training_sample_reviews",
        uuid_pk(),
        sa.Column("sample_id", pg.UUID(as_uuid=True), fk("training_samples"), nullable=False),
        sa.Column("stage", E("training_review_stage"), nullable=False),
        sa.Column("decision", E("training_review_decision"), nullable=False),
        sa.Column("reviewer_user_id", pg.UUID(as_uuid=True), fk("users"), nullable=False),
        sa.Column("reason", sa.Text()),
        ts(),
    )
    op.create_index("ix_training_reviews_sample", "training_sample_reviews", ["sample_id", "created_at"])

    op.create_table(
        "training_ai_reveals",
        uuid_pk(),
        sa.Column("sample_id", pg.UUID(as_uuid=True), fk("training_samples"), nullable=False),
        sa.Column("user_id", pg.UUID(as_uuid=True), fk("users"), nullable=False),
        ts(),
        sa.UniqueConstraint("sample_id", "user_id", name="uq_training_reveal"),
    )

    op.create_table(
        "training_benchmark_exclusions",
        uuid_pk(),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("value", sa.String(255), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_by", pg.UUID(as_uuid=True), fk("users", ondelete="SET NULL")),
        ts(),
        sa.UniqueConstraint("kind", "value", name="uq_training_exclusions"),
        sa.CheckConstraint("kind IN ('sample_id','audio_sha256','source_group')", name="ck_training_exclusions_kind"),
    )

    op.create_table(
        "training_datasets",
        uuid_pk(),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("task_type", E("training_task_type"), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("created_by", pg.UUID(as_uuid=True), fk("users", ondelete="SET NULL")),
        ts(),
        sa.UniqueConstraint("name", name="uq_training_datasets_name"),
    )

    op.create_table(
        "training_dataset_versions",
        uuid_pk(),
        sa.Column("dataset_id", pg.UUID(as_uuid=True), fk("training_datasets"), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("status", E("training_dataset_version_status"), nullable=False, server_default="draft"),
        sa.Column("seed", sa.Integer()),
        sa.Column("split_ratios", pg.JSONB()),
        sa.Column("member_count", sa.Integer()),
        sa.Column("content_sha256", sa.String(64)),
        sa.Column("created_by", pg.UUID(as_uuid=True), fk("users", ondelete="SET NULL")),
        ts(),
        sa.Column("locked_at", sa.DateTime(timezone=True)),
        sa.Column("locked_by", pg.UUID(as_uuid=True), fk("users", ondelete="SET NULL")),
        sa.UniqueConstraint("dataset_id", "version_no", name="uq_training_dataset_versions_no"),
    )

    op.create_table(
        "training_dataset_members",
        uuid_pk(),
        sa.Column("version_id", pg.UUID(as_uuid=True), fk("training_dataset_versions"), nullable=False),
        sa.Column("sample_id", pg.UUID(as_uuid=True), fk("training_samples"), nullable=False),
        sa.Column("audio_sha256", sa.String(64), nullable=False),
        sa.Column("source_group", sa.String(255), nullable=False),
        sa.Column("source_type", E("training_source_type"), nullable=False),
        sa.Column("split", E("training_split")),
        ts(),
        sa.UniqueConstraint("version_id", "sample_id", name="uq_training_members_sample"),
        sa.UniqueConstraint("version_id", "audio_sha256", name="uq_training_members_audio"),
    )

    for fn in (APPEND_ONLY_FN, SAMPLE_GUARD_FN, REVISION_GUARD_FN, REVEAL_GUARD_FN, VERSION_GUARD_FN, MEMBER_GUARD_FN):
        op.execute(fn)
    for name, table, when, fn in TRIGGERS:
        op.execute(f"CREATE TRIGGER {name} {when} ON {table} FOR EACH ROW EXECUTE FUNCTION {fn}()")


def downgrade() -> None:
    for name, table, _when, _fn in reversed(TRIGGERS):
        op.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
    for fn in ("training_members_guard", "training_versions_guard", "training_reveals_guard",
               "training_revisions_guard", "training_samples_guard", "training_append_only"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
    for t in ("training_dataset_members", "training_dataset_versions", "training_datasets",
              "training_benchmark_exclusions", "training_ai_reveals", "training_sample_reviews",
              "training_sample_annotations", "training_sample_scores", "training_sample_revisions",
              "training_samples", "training_consents"):
        op.drop_table(t)
    bind = op.get_bind()
    for name in reversed(list(ENUMS)):
        E(name).drop(bind, checkfirst=True)
