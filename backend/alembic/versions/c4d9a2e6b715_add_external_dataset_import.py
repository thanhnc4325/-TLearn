"""add external dataset import (DS-2): imports, files, records.

Revision ID: c4d9a2e6b715
Revises: b3e8c1f45d92
Create Date: 2026-11-09

ADDITIVE ONLY. NOT APPLIED to any database by the author: part of the unapproved migration chain
(a1c4e9d27b30 -> b3e8c1f45d92 -> this -> teacher tasks -> registry audit); applying it needs the
approved change request (CR-11, extended to the whole chain). Hand-written, rehearsed only on a
scratch database. `downgrade()` drops exactly what is created here.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "c4d9a2e6b715"
down_revision: Union[str, None] = "b3e8c1f45d92"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_ENUMS = {
    "external_import_status": ("uploaded", "validating", "validated", "validation_failed", "approved", "rejected"),
    "external_file_kind": ("audio", "annotation"),
    "external_record_status": ("valid", "invalid", "duplicate"),
}
TASK_TYPE = pg.ENUM("asr", "speaking_scoring", "pronunciation", "dialogue_evaluation",
                    name="training_task_type", create_type=False)  # created by b3e8c1f45d92


def E(name: str) -> pg.ENUM:
    return pg.ENUM(*NEW_ENUMS[name], name=name, create_type=False)


def ts() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def fk(table: str, ondelete: str = "RESTRICT") -> sa.ForeignKey:
    return sa.ForeignKey(f"{table}.id", ondelete=ondelete)


IMPORT_GUARD_FN = """
CREATE OR REPLACE FUNCTION external_imports_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'external_dataset_imports rows cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'uploaded' OR NEW.license_reviewed OR NEW.reviewed_by IS NOT NULL THEN
      RAISE EXCEPTION 'a new import must start as uploaded, un-reviewed (never auto-approved)'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
  END IF;

  IF OLD.status IN ('approved', 'rejected') THEN
    RAISE EXCEPTION 'a % import is final and immutable', OLD.status USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.name IS DISTINCT FROM OLD.name OR NEW.provider IS DISTINCT FROM OLD.provider
     OR NEW.dataset_version IS DISTINCT FROM OLD.dataset_version OR NEW.language IS DISTINCT FROM OLD.language
     OR NEW.intended_task IS DISTINCT FROM OLD.intended_task OR NEW.created_by IS DISTINCT FROM OLD.created_by
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'import identity columns are immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.license_reviewed AND NOT OLD.license_reviewed AND (
       COALESCE(btrim(NEW.license_name), '') = '' OR COALESCE(btrim(NEW.usage_rights), '') = '') THEN
    RAISE EXCEPTION 'license cannot be marked reviewed without license name and usage rights'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status THEN
    IF NOT (
         (OLD.status = 'uploaded' AND NEW.status IN ('validating', 'rejected'))
      OR (OLD.status = 'validating' AND NEW.status IN ('validated', 'validation_failed'))
      OR (OLD.status = 'validated' AND NEW.status IN ('approved', 'rejected'))
      OR (OLD.status = 'validation_failed' AND NEW.status = 'rejected')
    ) THEN
      RAISE EXCEPTION 'illegal import transition % -> %', OLD.status, NEW.status
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'approved' AND NOT (
         NEW.license_reviewed AND COALESCE(btrim(NEW.license_name), '') <> ''
         AND COALESCE(btrim(NEW.usage_rights), '') <> '' AND NEW.reviewed_by IS NOT NULL
         AND NEW.reviewed_at IS NOT NULL) THEN
      RAISE EXCEPTION 'approval requires a reviewed license, usage rights and a reviewer'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'rejected' AND (NEW.reviewed_by IS NULL OR COALESCE(btrim(NEW.review_notes), '') = '') THEN
      RAISE EXCEPTION 'rejection requires a reviewer and notes' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

RECORD_GUARD_FN = """
CREATE OR REPLACE FUNCTION external_records_guard() RETURNS trigger AS $$
DECLARE
  imp_status external_import_status;
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'external_dataset_records rows cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT status INTO imp_status FROM external_dataset_imports WHERE id = NEW.import_id;
  IF TG_OP = 'INSERT' THEN
    IF imp_status <> 'validating' OR NEW.sample_id IS NOT NULL THEN
      RAISE EXCEPTION 'records can only be added while the import is validating, without a sample'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
  END IF;
  -- UPDATE: only sample_id NULL -> value, while the parent is about to be / is approved
  IF NEW.import_id IS DISTINCT FROM OLD.import_id OR NEW.record_index IS DISTINCT FROM OLD.record_index
     OR NEW.source_file IS DISTINCT FROM OLD.source_file
     OR NEW.audio_relative_path IS DISTINCT FROM OLD.audio_relative_path
     OR NEW.audio_file_id IS DISTINCT FROM OLD.audio_file_id OR NEW.transcript IS DISTINCT FROM OLD.transcript
     OR NEW.language IS DISTINCT FROM OLD.language OR NEW.speaker_id IS DISTINCT FROM OLD.speaker_id
     OR NEW.labels IS DISTINCT FROM OLD.labels OR NEW.status IS DISTINCT FROM OLD.status
     OR NEW.errors IS DISTINCT FROM OLD.errors OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'external_dataset_records are immutable (only sample_id may be set once)'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.sample_id IS NOT NULL OR NEW.sample_id IS NULL OR imp_status NOT IN ('validated', 'approved') THEN
    RAISE EXCEPTION 'sample_id may only be set once, by the approval of a validated import'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

FILE_GUARD_FN = """
CREATE OR REPLACE FUNCTION external_files_guard() RETURNS trigger AS $$
DECLARE
  imp_status external_import_status;
BEGIN
  IF TG_OP <> 'INSERT' THEN
    RAISE EXCEPTION 'external_dataset_files is append-only' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT status INTO imp_status FROM external_dataset_imports WHERE id = NEW.import_id;
  IF imp_status <> 'validating' THEN
    RAISE EXCEPTION 'files can only be added while the import is validating' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

TRIGGERS = [
    ("trg_external_imports_guard", "external_dataset_imports", "BEFORE INSERT OR UPDATE OR DELETE", "external_imports_guard"),
    ("trg_external_files_guard", "external_dataset_files", "BEFORE INSERT OR UPDATE OR DELETE", "external_files_guard"),
    ("trg_external_records_guard", "external_dataset_records", "BEFORE INSERT OR UPDATE OR DELETE", "external_records_guard"),
]


def upgrade() -> None:
    bind = op.get_bind()
    for name in NEW_ENUMS:
        E(name).create(bind, checkfirst=True)

    op.create_table(
        "external_dataset_imports",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("provider", sa.String(255), nullable=False),
        sa.Column("source_reference", sa.String(1024)),
        sa.Column("dataset_version", sa.String(100), nullable=False),
        sa.Column("language", sa.String(16), nullable=False),
        sa.Column("intended_task", TASK_TYPE, nullable=False),
        sa.Column("license_name", sa.String(255)),
        sa.Column("usage_rights", sa.Text()),
        sa.Column("legal_basis", sa.Text()),
        sa.Column("license_reviewed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", E("external_import_status"), nullable=False, server_default="uploaded"),
        sa.Column("package_sha256", sa.String(64)),
        sa.Column("stats", pg.JSONB()),
        sa.Column("validation_error", sa.Text()),
        sa.Column("created_by", pg.UUID(as_uuid=True), fk("users"), nullable=False),
        ts(),
        sa.Column("reviewed_by", pg.UUID(as_uuid=True), fk("users")),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("review_notes", sa.Text()),
        sa.UniqueConstraint("name", "dataset_version", name="uq_external_imports_name_version"),
    )
    op.create_table(
        "external_dataset_files",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("import_id", pg.UUID(as_uuid=True), fk("external_dataset_imports"), nullable=False),
        sa.Column("relative_path", sa.String(1024), nullable=False),
        sa.Column("kind", E("external_file_kind"), nullable=False),
        sa.Column("file_format", sa.String(16), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("duration_s", sa.Float()),
        sa.Column("sample_rate", sa.Integer()),
        sa.Column("channels", sa.Integer()),
        sa.Column("valid", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text()),
        ts(),
        sa.UniqueConstraint("import_id", "relative_path", name="uq_external_files_path"),
    )
    op.create_index("ix_external_files_sha", "external_dataset_files", ["sha256"])
    op.create_table(
        "external_dataset_records",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("import_id", pg.UUID(as_uuid=True), fk("external_dataset_imports"), nullable=False),
        sa.Column("record_index", sa.Integer(), nullable=False),
        sa.Column("source_file", sa.String(1024), nullable=False),
        sa.Column("audio_relative_path", sa.String(1024)),
        sa.Column("audio_file_id", pg.UUID(as_uuid=True), fk("external_dataset_files")),
        sa.Column("transcript", sa.Text()),
        sa.Column("language", sa.String(16)),
        sa.Column("speaker_id", sa.String(255)),
        sa.Column("labels", pg.JSONB()),
        sa.Column("status", E("external_record_status"), nullable=False),
        sa.Column("errors", pg.JSONB()),
        sa.Column("sample_id", pg.UUID(as_uuid=True), fk("training_samples")),
        ts(),
        sa.UniqueConstraint("import_id", "record_index", name="uq_external_records_index"),
    )
    op.create_index("ix_external_records_status", "external_dataset_records", ["import_id", "status"])

    for fn in (IMPORT_GUARD_FN, FILE_GUARD_FN, RECORD_GUARD_FN):
        op.execute(fn)
    for name, table, when, fn in TRIGGERS:
        op.execute(f"CREATE TRIGGER {name} {when} ON {table} FOR EACH ROW EXECUTE FUNCTION {fn}()")


def downgrade() -> None:
    for name, table, _w, _f in reversed(TRIGGERS):
        op.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
    for fn in ("external_records_guard", "external_files_guard", "external_imports_guard"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
    op.drop_table("external_dataset_records")
    op.drop_table("external_dataset_files")
    op.drop_table("external_dataset_imports")
    bind = op.get_bind()
    for name in reversed(list(NEW_ENUMS)):
        E(name).drop(bind, checkfirst=True)
