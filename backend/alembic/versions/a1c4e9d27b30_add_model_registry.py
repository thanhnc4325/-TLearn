"""add model registry (SMS-PRE-1)

Revision ID: a1c4e9d27b30
Revises: 674606aceb82
Create Date: 2026-11-08

ADDITIVE ONLY: creates new enums/tables/functions/triggers; touches no existing table.
NOT APPLIED to any database by the author -- needs an approved change request (fresh
backup first; `alembic upgrade --sql` output reviewed; upgrade/downgrade rehearsed on a
scratch database). Hand-written on purpose (no autogenerate): the project's autogenerate
reports unrelated pre-existing drift (HNSW indexes) that must not be dragged in.

downgrade() drops exactly the objects created here (the registry has no dependents yet).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "a1c4e9d27b30"
down_revision: Union[str, None] = "674606aceb82"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ENUMS = {
    "ai_provider": ("ollama",),
    "ai_model_type": ("base", "fine_tuned", "adapter"),
    "ai_model_origin": ("external_pull", "training_output", "training_checkpoint"),
    "ai_model_status": (
        "registered", "evaluating", "evaluation_passed", "approved",
        "active", "disabled", "rejected", "archived",
    ),
    "ai_evaluation_status": ("not_evaluated", "in_progress", "passed", "failed", "inconclusive"),
    "ai_task": ("tutor_chat", "writing_grading", "speaking_submission_eval", "speaking_partner"),
    "ai_resolution_mode": ("settings", "registry"),
    "ai_fallback_policy": ("none", "use_designated"),
}


def _enum(name: str) -> pg.ENUM:
    return pg.ENUM(*ENUMS[name], name=name, create_type=False)


GUARD_FN = """
CREATE OR REPLACE FUNCTION ai_model_versions_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'ai_model_versions rows cannot be deleted (archive them instead)'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;

  IF TG_OP = 'INSERT' THEN
    -- new versions start REGISTERED; the only exception is the bootstrap baseline
    IF NEW.status <> 'registered' AND NOT (NEW.bootstrap AND NEW.status = 'active') THEN
      RAISE EXCEPTION 'new ai_model_versions must start as registered (got %)', NEW.status
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
  END IF;

  -- UPDATE: identity/config frozen from EVALUATING onward
  IF OLD.status <> 'registered' THEN
    IF NEW.model_id IS DISTINCT FROM OLD.model_id
       OR NEW.version_label IS DISTINCT FROM OLD.version_label
       OR NEW.provider IS DISTINCT FROM OLD.provider
       OR NEW.origin IS DISTINCT FROM OLD.origin
       OR NEW.artifact_ref IS DISTINCT FROM OLD.artifact_ref
       OR NEW.artifact_digest IS DISTINCT FROM OLD.artifact_digest
       OR NEW.artifact_sha256 IS DISTINCT FROM OLD.artifact_sha256
       OR NEW.config IS DISTINCT FROM OLD.config
       OR NEW.config_sha256 IS DISTINCT FROM OLD.config_sha256
       OR NEW.dataset_version_ref IS DISTINCT FROM OLD.dataset_version_ref
       OR NEW.training_run_ref IS DISTINCT FROM OLD.training_run_ref
       OR NEW.fingerprint IS DISTINCT FROM OLD.fingerprint
       OR NEW.bootstrap IS DISTINCT FROM OLD.bootstrap THEN
      RAISE EXCEPTION 'ai_model_versions identity/config columns are immutable once status=%', OLD.status
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;

  IF NEW.status IS DISTINCT FROM OLD.status THEN
    IF NEW.status = 'approved' AND OLD.status NOT IN ('evaluation_passed', 'disabled', 'active') THEN
      RAISE EXCEPTION 'approved is reachable only from evaluation_passed (or re-enable / deactivate)'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'approved' AND OLD.status = 'evaluation_passed' AND NEW.passed_run_id IS NULL THEN
      RAISE EXCEPTION 'cannot approve without a passed evaluation run'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'active' AND OLD.status <> 'approved' THEN
      RAISE EXCEPTION 'active is reachable only from approved'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.status = 'active' AND NEW.origin = 'training_checkpoint' THEN
      RAISE EXCEPTION 'a training checkpoint can never be active'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF OLD.status = 'archived' THEN
      RAISE EXCEPTION 'archived versions are read-only'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

APPEND_ONLY_FN = """
CREATE OR REPLACE FUNCTION ai_model_status_events_append_only() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'ai_model_status_events is append-only'
    USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    bind = op.get_bind()
    for name in ENUMS:
        _enum(name).create(bind, checkfirst=True)

    op.create_table(
        "ai_models",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("key", sa.String(100), nullable=False),
        sa.Column("display_name", sa.String(255), nullable=False),
        sa.Column("provider", _enum("ai_provider"), nullable=False),
        sa.Column("model_type", _enum("ai_model_type"), nullable=False),
        sa.Column("base_model_id", pg.UUID(as_uuid=True), sa.ForeignKey("ai_models.id", ondelete="RESTRICT")),
        sa.Column("description", sa.Text()),
        sa.Column("created_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("key", name="uq_ai_models_key"),
        sa.CheckConstraint(
            "(model_type = 'base' AND base_model_id IS NULL) OR "
            "(model_type <> 'base' AND base_model_id IS NOT NULL)",
            name="ck_ai_models_base_link",
        ),
    )

    op.create_table(
        "ai_model_versions",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("model_id", pg.UUID(as_uuid=True), sa.ForeignKey("ai_models.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("version_label", sa.String(100), nullable=False),
        sa.Column("provider", _enum("ai_provider"), nullable=False),
        sa.Column("origin", _enum("ai_model_origin"), nullable=False),
        sa.Column("artifact_ref", sa.String(512), nullable=False),
        sa.Column("artifact_digest", sa.String(128)),
        sa.Column("artifact_sha256", sa.String(64)),
        sa.Column("config", pg.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("config_sha256", sa.String(64), nullable=False),
        sa.Column("dataset_version_ref", pg.UUID(as_uuid=True)),
        sa.Column("training_run_ref", pg.UUID(as_uuid=True)),
        sa.Column("status", _enum("ai_model_status"), nullable=False),
        sa.Column("evaluation_status", _enum("ai_evaluation_status"), nullable=False),
        sa.Column("passed_run_id", pg.UUID(as_uuid=True)),
        sa.Column("bootstrap", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_baseline", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("registered_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("registered_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("approved_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("activated_at", sa.DateTime(timezone=True)),
        sa.Column("disabled_at", sa.DateTime(timezone=True)),
        sa.Column("disabled_reason", sa.Text()),
        sa.Column("notes", sa.Text()),
        sa.UniqueConstraint("model_id", "version_label", name="uq_ai_model_versions_label"),
        sa.CheckConstraint("NOT bootstrap OR origin = 'external_pull'", name="ck_ai_model_versions_bootstrap"),
    )
    op.create_index("ix_ai_model_versions_status", "ai_model_versions", ["status"])
    op.create_index(
        "uq_ai_model_versions_live_artifact", "ai_model_versions", ["provider", "artifact_ref"],
        unique=True, postgresql_where=sa.text("status <> 'archived'"),
    )
    op.create_index(
        "uq_ai_model_versions_one_bootstrap", "ai_model_versions", ["bootstrap"],
        unique=True, postgresql_where=sa.text("bootstrap"),
    )

    op.create_table(
        "ai_model_version_tasks",
        sa.Column("version_id", pg.UUID(as_uuid=True), sa.ForeignKey("ai_model_versions.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("task", _enum("ai_task"), primary_key=True),
    )

    op.create_table(
        "ai_model_status_events",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("version_id", pg.UUID(as_uuid=True), sa.ForeignKey("ai_model_versions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("from_status", _enum("ai_model_status")),
        sa.Column("to_status", _enum("ai_model_status"), nullable=False),
        sa.Column("actor_user_id", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("reason", sa.Text()),
        sa.Column("evaluation_run_id", pg.UUID(as_uuid=True)),
        sa.Column("extra", pg.JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_ai_model_status_events_version", "ai_model_status_events", ["version_id", "created_at"])

    op.create_table(
        "ai_model_task_configs",
        sa.Column("task", _enum("ai_task"), primary_key=True),
        sa.Column("resolution_mode", _enum("ai_resolution_mode"), nullable=False, server_default="settings"),
        sa.Column("fallback_policy", _enum("ai_fallback_policy"), nullable=False, server_default="none"),
        sa.Column("fallback_version_id", pg.UUID(as_uuid=True), sa.ForeignKey("ai_model_versions.id", ondelete="RESTRICT")),
        sa.Column("updated_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )

    op.create_table(
        "ai_model_task_bindings",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("public_option_id", sa.String(64), nullable=False),
        sa.Column("task", _enum("ai_task"), nullable=False),
        sa.Column("version_id", pg.UUID(as_uuid=True), sa.ForeignKey("ai_model_versions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("selectable_by_students", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("selectable_by_teachers", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deactivated_at", sa.DateTime(timezone=True)),
        sa.Column("deactivated_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.UniqueConstraint("public_option_id", name="uq_ai_task_bindings_public_option_id"),
    )
    op.create_index("ix_ai_task_bindings_task_active", "ai_model_task_bindings", ["task", "active"])
    op.create_index("uq_ai_task_bindings_one_default", "ai_model_task_bindings", ["task"],
                    unique=True, postgresql_where=sa.text("is_default AND active"))
    op.create_index("uq_ai_task_bindings_version", "ai_model_task_bindings", ["task", "version_id"],
                    unique=True, postgresql_where=sa.text("active"))

    # Every task starts in `settings` mode == exactly today's behaviour.
    op.execute(
        "INSERT INTO ai_model_task_configs (task, resolution_mode, fallback_policy) VALUES "
        "('tutor_chat','settings','none'), ('writing_grading','settings','none'), "
        "('speaking_submission_eval','settings','none'), ('speaking_partner','settings','none')"
    )

    # Defense in depth (decision D-6): DB-level immutability / append-only / guarded transitions.
    op.execute(GUARD_FN)
    op.execute(
        "CREATE TRIGGER trg_ai_model_versions_guard BEFORE INSERT OR UPDATE OR DELETE "
        "ON ai_model_versions FOR EACH ROW EXECUTE FUNCTION ai_model_versions_guard()"
    )
    op.execute(APPEND_ONLY_FN)
    op.execute(
        "CREATE TRIGGER trg_ai_model_status_events_append_only BEFORE UPDATE OR DELETE "
        "ON ai_model_status_events FOR EACH ROW EXECUTE FUNCTION ai_model_status_events_append_only()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_ai_model_status_events_append_only ON ai_model_status_events")
    op.execute("DROP TRIGGER IF EXISTS trg_ai_model_versions_guard ON ai_model_versions")
    op.execute("DROP FUNCTION IF EXISTS ai_model_status_events_append_only()")
    op.execute("DROP FUNCTION IF EXISTS ai_model_versions_guard()")
    op.drop_table("ai_model_task_bindings")
    op.drop_table("ai_model_task_configs")
    op.drop_table("ai_model_status_events")
    op.drop_table("ai_model_version_tasks")
    op.drop_table("ai_model_versions")
    op.drop_table("ai_models")
    bind = op.get_bind()
    for name in reversed(list(ENUMS)):
        _enum(name).drop(bind, checkfirst=True)
