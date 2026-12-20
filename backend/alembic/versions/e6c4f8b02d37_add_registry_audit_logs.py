"""add registry audit logs for binding / recommended / fallback changes.

Revision ID: e6c4f8b02d37
Revises: d5b3e7a91c26
Create Date: 2026-11-09

The Registry already audits every VERSION status change (`ai_model_status_events`). This adds the
missing audit for the other admin-controlled state: task bindings (which model is selectable by
whom, which is RECOMMENDED = is_default) and task configs (resolution mode, FALLBACK policy).

The log is written by AFTER triggers, so every change is audited no matter which code path (or raw
SQL) made it. The acting admin and reason are passed by the service via transaction-local settings
`app.actor_id` / `app.audit_reason`; a direct SQL change is still logged, with actor NULL.
`actor_user_id` is deliberately NOT a foreign key: the table is append-only and a FK action
(ON DELETE SET NULL) would be an UPDATE.

ADDITIVE ONLY; NOT APPLIED to any database by the author (part of the unapproved chain, CR-11).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "e6c4f8b02d37"
down_revision: Union[str, None] = "d5b3e7a91c26"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

AUDIT_FN = """
CREATE OR REPLACE FUNCTION ai_registry_audit() RETURNS trigger AS $$
DECLARE
  actor uuid;
  why text;
  changed jsonb;
  ent text;
BEGIN
  BEGIN
    actor := NULLIF(current_setting('app.actor_id', true), '')::uuid;
  EXCEPTION WHEN others THEN
    actor := NULL;
  END;
  why := NULLIF(current_setting('app.audit_reason', true), '');
  IF TG_OP = 'UPDATE' THEN
    SELECT COALESCE(jsonb_agg(e.key ORDER BY e.key), '[]'::jsonb) INTO changed
      FROM jsonb_each(to_jsonb(NEW)) e WHERE to_jsonb(OLD) -> e.key IS DISTINCT FROM e.value;
    IF changed = '[]'::jsonb THEN
      RETURN NEW;
    END IF;
  ELSE
    changed := NULL;
  END IF;
  ent := CASE WHEN TG_TABLE_NAME = 'ai_model_task_bindings' THEN to_jsonb(NEW) ->> 'id'
              ELSE to_jsonb(NEW) ->> 'task' END;
  INSERT INTO ai_model_audit_logs (entity_type, entity_id, action, actor_user_id, before, after, changed_fields, reason)
  VALUES (TG_ARGV[0], ent, lower(TG_OP), actor,
          CASE WHEN TG_OP = 'UPDATE' THEN to_jsonb(OLD) END, to_jsonb(NEW), changed, why);
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

APPEND_ONLY_FN = """
CREATE OR REPLACE FUNCTION ai_audit_append_only() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'ai_model_audit_logs is append-only (% rejected)', TG_OP USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.create_table(
        "ai_model_audit_logs",
        sa.Column("id", pg.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), primary_key=True),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", sa.String(64), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("actor_user_id", pg.UUID(as_uuid=True)),
        sa.Column("before", pg.JSONB()),
        sa.Column("after", pg.JSONB()),
        sa.Column("changed_fields", pg.JSONB()),
        sa.Column("reason", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("entity_type IN ('binding','task_config')", name="ck_ai_audit_entity"),
    )
    op.create_index("ix_ai_audit_entity", "ai_model_audit_logs", ["entity_type", "entity_id", "created_at"])
    op.create_index("ix_ai_audit_created", "ai_model_audit_logs", ["created_at"])
    op.execute(AUDIT_FN)
    op.execute(APPEND_ONLY_FN)
    op.execute("CREATE TRIGGER trg_ai_audit_append_only BEFORE UPDATE OR DELETE ON ai_model_audit_logs "
               "FOR EACH ROW EXECUTE FUNCTION ai_audit_append_only()")
    op.execute("CREATE TRIGGER trg_ai_bindings_audit AFTER INSERT OR UPDATE ON ai_model_task_bindings "
               "FOR EACH ROW EXECUTE FUNCTION ai_registry_audit('binding')")
    op.execute("CREATE TRIGGER trg_ai_task_configs_audit AFTER INSERT OR UPDATE ON ai_model_task_configs "
               "FOR EACH ROW EXECUTE FUNCTION ai_registry_audit('task_config')")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_ai_task_configs_audit ON ai_model_task_configs")
    op.execute("DROP TRIGGER IF EXISTS trg_ai_bindings_audit ON ai_model_task_bindings")
    op.execute("DROP TRIGGER IF EXISTS trg_ai_audit_append_only ON ai_model_audit_logs")
    op.execute("DROP FUNCTION IF EXISTS ai_registry_audit()")
    op.execute("DROP FUNCTION IF EXISTS ai_audit_append_only()")
    op.drop_table("ai_model_audit_logs")
