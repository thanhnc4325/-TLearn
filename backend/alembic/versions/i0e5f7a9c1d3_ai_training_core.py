"""AI training core: text datasets (versioned, split, locked), training jobs/events, evaluation runs, speaking evaluation runs
(7-day AI sprint, Day 2) -- REMEDIATED on Day 5 (decision D-M1: the K1/K2 changes are folded in here; review findings M-1, M-2, M-3).

Revision ID: i0e5f7a9c1d3
Revises: h9d4f6b8c3e5a
Create Date: 2026-11-11 (remediated 2026-11-12)

NOT APPLIED to any shared database (dev / staging / UAT / production). Validated on isolated scratch databases only; applying elsewhere needs the
migration plan, a fresh backup and explicit approval. The pre-remediation file is preserved byte-for-byte in
training/evidence/day5_migration/original_pre_remediation/.

What this revision does
  * Creates the AI text-dataset, training-job, evaluation-run and speaking-evaluation-run tables with DB-level immutability guards (unchanged intent).
  * M-1  Adds the four missing foreign keys from the (already applied) model registry to this evidence: ai_model_versions.passed_run_id,
         ai_model_versions.training_run_ref, ai_model_versions.dataset_version_ref, ai_model_status_events.evaluation_run_id (all ON DELETE RESTRICT,
         NULL allowed, added NOT VALID then VALIDATEd after an orphan pre-check) and REPLACES ai_model_versions_guard() with a version that additionally
         requires the approval evidence to be the completed, digest-verified, PASS run of THAT exact version/fingerprint on a LOCKED dataset, makes
         passed_run_id write-once, and ties a training_output version to a completed training job on the same dataset version.
  * M-2  Adds the serving-decision audit columns to speaking_evaluation_runs and replaces the shared ai_run_guard() by two table-specific guards:
         identity/decision columns are frozen from INSERT, actual_* / fallback columns are set-once, finished rows are immutable.
  * M-3  downgrade() REFUSES (a PL/pgSQL pre-check that runs before any DDL, so it also works in `--sql` mode and aborts the whole migration
         transaction) whenever protected evidence exists; it never deletes rows. TRUNCATE is blocked on every evidence table.
Day-5C (targeted remediation of the Day-5B independent review, still NOT APPLIED anywhere):
  * F-01  the DB guard now requires the evidence for EVERY non-bootstrap row that is evaluation_passed / approved / active (NULL no longer bypasses),
          `disabled` can only be entered from approved/active and left only to approved/archived, the bootstrap flag can never change on an existing
          row, and a bootstrap row can only be INSERTed active, external, evidence-free and un-evaluated.
  * F-02  the training-job / dataset coherence rule is a function (ai_check_training_lineage) run on INSERT and on every UPDATE that touches the refs.
  * F-03  ai_check_passed_run additionally requires item_count >= 1, metrics and finished_at on the PASS run. No numeric thresholds are invented.
  * F-04  downgrade() first takes ACCESS EXCLUSIVE locks on every table it will inspect or drop (deterministic order), THEN counts, then drops.
  * F-07  this file is stored with LF line endings; manifests of format 2 hash the LF-canonical bytes.
ADDITIVE for existing objects: no existing column, row, enum or table is dropped or rewritten; the only existing object touched is the REPLACEMENT of
ai_model_versions_guard() and four ADD CONSTRAINT on registry tables. downgrade() restores the original function text exactly.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "i0e5f7a9c1d3"
down_revision: Union[str, None] = "h9d4f6b8c3e5a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_UUID = pg.UUID(as_uuid=True)
_NOW = sa.text("now()")
_GEN = sa.text("gen_random_uuid()")

# tables created by this revision, and the objects dropped with them (single source for upgrade/downgrade and the review tests)
TABLES = ("ai_datasets", "ai_dataset_versions", "ai_dataset_items", "ai_training_jobs", "ai_training_events", "ai_evaluation_runs", "speaking_evaluation_runs")
FUNCTIONS = ("ai_check_passed_run", "ai_check_training_lineage", "ai_no_truncate_guard", "speaking_evaluation_runs_guard", "ai_evaluation_runs_guard", "ai_append_only_guard",
             "ai_training_jobs_guard", "ai_dataset_items_guard", "ai_dataset_versions_guard")
# argument lists of the functions that take arguments (DROP FUNCTION needs the signature; IF EXISTS would otherwise silently skip them)
FUNCTION_ARGS = {"ai_check_passed_run": "uuid, text, text, text, uuid", "ai_check_training_lineage": "text, uuid, uuid"}
FOREIGN_KEYS = (
    ("ai_model_versions", "fk_ai_model_versions_passed_run", "passed_run_id", "ai_evaluation_runs"),
    ("ai_model_versions", "fk_ai_model_versions_training_run", "training_run_ref", "ai_training_jobs"),
    ("ai_model_versions", "fk_ai_model_versions_dataset_version", "dataset_version_ref", "ai_dataset_versions"),
    ("ai_model_status_events", "fk_ai_model_status_events_evaluation_run", "evaluation_run_id", "ai_evaluation_runs"),
)

# F-04: every table inspected or dropped by downgrade(), in ONE fixed order (registry tables first, then TABLES in creation order)
DOWNGRADE_LOCK_ORDER = ("ai_model_versions", "ai_model_status_events") + TABLES

# --- the ORIGINAL guard installed by a1c4e9d27b30 (applied everywhere): restored verbatim by downgrade() -----------------------------------------
ORIGINAL_MODEL_VERSIONS_GUARD = """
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

# --- the EXTENDED guard installed by this revision (original rules + three marked Day-5 blocks) ------------------------------------------------
EXTENDED_MODEL_VERSIONS_GUARD = """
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
    -- Day-5C (F-01): the bootstrap exception is narrow. One row exists (unique index), external (CHECK), a baseline, never evaluated, no evidence
    -- or training lineage, with a registered artifact digest. Which tag is "the" baseline is chosen by the Admin bootstrap service (it reads the
    -- serving setting and the live Ollama digest and writes an audit event): the database cannot know that tag, and hard-coding it here would be wrong.
    IF NEW.bootstrap AND (NEW.status <> 'active' OR NOT NEW.is_baseline OR NEW.passed_run_id IS NOT NULL OR NEW.training_run_ref IS NOT NULL
                          OR NEW.dataset_version_ref IS NOT NULL OR NEW.artifact_digest IS NULL OR NEW.evaluation_status::text <> 'not_evaluated') THEN
      RAISE EXCEPTION 'a bootstrap baseline must be inserted active, as a baseline, not evaluated, with a digest and without evidence or training lineage'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NOT NEW.bootstrap AND NEW.passed_run_id IS NOT NULL THEN
      RAISE EXCEPTION 'approval evidence cannot be attached at INSERT' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    -- Day-5 (M-1) / Day-5C (F-02): training output <- COMPLETED job on the SAME dataset version
    PERFORM ai_check_training_lineage(NEW.origin::text, NEW.training_run_ref, NEW.dataset_version_ref);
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

  -- Day-5C (F-01): the bootstrap flag is set at INSERT only, in any status
  IF NEW.bootstrap IS DISTINCT FROM OLD.bootstrap THEN
    RAISE EXCEPTION 'the bootstrap flag can only be set when the row is inserted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  -- Day-5C (F-02): while still REGISTERED the lineage may change, but never to something incoherent
  IF NEW.training_run_ref IS DISTINCT FROM OLD.training_run_ref OR NEW.dataset_version_ref IS DISTINCT FROM OLD.dataset_version_ref
     OR NEW.origin IS DISTINCT FROM OLD.origin THEN
    PERFORM ai_check_training_lineage(NEW.origin::text, NEW.training_run_ref, NEW.dataset_version_ref);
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

  -- Day-5C (F-01): `disabled` is a state of something that WAS approved/active; it is not a side door past the evidence rules
  IF NEW.status IS DISTINCT FROM OLD.status THEN
    IF NEW.status = 'disabled' AND OLD.status NOT IN ('approved', 'active') THEN
      RAISE EXCEPTION 'disabled is reachable only from approved or active' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF OLD.status = 'disabled' AND NEW.status NOT IN ('approved', 'archived') THEN
      RAISE EXCEPTION 'a disabled version can only be re-approved or archived' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    -- found by the Day-5C rehearsal: approved/evaluation_passed -> registered would reopen the frozen identity of a version that carries evidence
    IF NEW.status = 'registered' AND OLD.status <> 'evaluating' THEN
      RAISE EXCEPTION 'registered is reachable only from evaluating (rollback of an evaluation)' USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;

  -- Day-5 (M-1) / Day-5C (F-01): approval evidence is write-once, and EVERY non-bootstrap row that is evaluation_passed / approved / active must
  -- carry it. The check runs on every UPDATE of such a row (a NULL reference never skips it), so the evidence cannot be bypassed by any status path.
  IF OLD.passed_run_id IS NOT NULL AND NEW.passed_run_id IS DISTINCT FROM OLD.passed_run_id THEN
    RAISE EXCEPTION 'passed_run_id is write-once approval evidence' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.status IN ('evaluation_passed', 'approved', 'active') AND NOT NEW.bootstrap THEN
    IF NEW.passed_run_id IS NULL THEN
      RAISE EXCEPTION '% requires the passed evaluation run (only the bootstrap baseline is exempt)', NEW.status
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.origin::text = 'training_output' AND (NEW.training_run_ref IS NULL OR NEW.dataset_version_ref IS NULL) THEN
      RAISE EXCEPTION 'a training_output version needs its training job and dataset version before it can pass evaluation'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    PERFORM ai_check_passed_run(NEW.id, NEW.fingerprint, NEW.artifact_digest, NEW.artifact_sha256, NEW.passed_run_id);
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

GUARDS = [
    """
CREATE OR REPLACE FUNCTION ai_dataset_versions_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'ai_dataset_versions rows cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.status = 'locked' THEN
    RAISE EXCEPTION 'a locked dataset version is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.status = 'locked' AND (NEW.content_sha256 IS NULL OR NEW.seed IS NULL OR NEW.item_count IS NULL) THEN
    RAISE EXCEPTION 'locking requires content_sha256, seed and item_count' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql;
""",
    """
CREATE OR REPLACE FUNCTION ai_dataset_items_guard() RETURNS trigger AS $$
DECLARE st text; vid uuid;
BEGIN
  vid := COALESCE(NEW.version_id, OLD.version_id);
  SELECT status INTO st FROM ai_dataset_versions WHERE id = vid;
  IF TG_OP = 'INSERT' AND st <> 'draft' THEN
    RAISE EXCEPTION 'items can only be added to a draft version' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF TG_OP IN ('UPDATE','DELETE') AND st = 'locked' THEN
    RAISE EXCEPTION 'items of a locked version are immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql;
""",
    """
CREATE OR REPLACE FUNCTION ai_training_jobs_guard() RETURNS trigger AS $$
DECLARE ok boolean;
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'ai_training_jobs rows cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.dataset_version_id <> OLD.dataset_version_id OR NEW.dataset_sha256 <> OLD.dataset_sha256
     OR NEW.config_sha256 <> OLD.config_sha256 OR NEW.base_model_ref <> OLD.base_model_ref
     OR NEW.base_model_revision <> OLD.base_model_revision OR NEW.seed <> OLD.seed THEN
    RAISE EXCEPTION 'training job identity/config columns are immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.status <> OLD.status THEN
    ok := (OLD.status = 'queued'  AND NEW.status IN ('running','cancelled'))
       OR (OLD.status = 'running' AND NEW.status IN ('completed','failed','cancelled'));
    IF NOT ok THEN
      RAISE EXCEPTION 'invalid training job transition % -> %', OLD.status, NEW.status USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  ELSIF OLD.status IN ('completed','failed','cancelled') THEN
    RAISE EXCEPTION 'a finished training job is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql;
""",
    """
CREATE OR REPLACE FUNCTION ai_append_only_guard() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'integrity_constraint_violation';
END; $$ LANGUAGE plpgsql;
""",
    # M-3: row-level triggers do not fire on TRUNCATE; this statement-level guard closes that bypass on every evidence table
    """
CREATE OR REPLACE FUNCTION ai_no_truncate_guard() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'TRUNCATE is not allowed on %: it holds immutable AI evidence', TG_TABLE_NAME USING ERRCODE = 'integrity_constraint_violation';
END; $$ LANGUAGE plpgsql;
""",
    # M-2: evaluation runs. While in_progress only the execution outputs may change; the identity of what is evaluated is frozen from INSERT.
    """
CREATE OR REPLACE FUNCTION ai_evaluation_runs_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'ai_evaluation_runs rows cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.status IN ('completed','failed') THEN
    RAISE EXCEPTION 'a finished ai_evaluation_runs row is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.model_version_id IS DISTINCT FROM OLD.model_version_id OR NEW.subject_ref IS DISTINCT FROM OLD.subject_ref
     OR NEW.subject_digest IS DISTINCT FROM OLD.subject_digest OR NEW.is_baseline IS DISTINCT FROM OLD.is_baseline
     OR NEW.dataset_version_id IS DISTINCT FROM OLD.dataset_version_id OR NEW.split IS DISTINCT FROM OLD.split
     OR NEW.eval_config IS DISTINCT FROM OLD.eval_config OR NEW.eval_config_sha256 IS DISTINCT FROM OLD.eval_config_sha256
     OR NEW.temperature IS DISTINCT FROM OLD.temperature OR NEW.seed IS DISTINCT FROM OLD.seed
     OR NEW.label_kind IS DISTINCT FROM OLD.label_kind OR NEW.model_fingerprint IS DISTINCT FROM OLD.model_fingerprint
     OR NEW.started_at IS DISTINCT FROM OLD.started_at THEN
    RAISE EXCEPTION 'the identity of an evaluation run (model, digest, dataset, split, config, labels) is immutable from INSERT'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql;
""",
    # M-2: speaking evaluation runs. The serving decision (requested model/option, prompt, schema, options) is frozen from INSERT;
    # the actual model and the fallback facts are set exactly once; completed/failed rows are immutable evidence.
    """
CREATE OR REPLACE FUNCTION speaking_evaluation_runs_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'speaking_evaluation_runs rows cannot be deleted' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.status IN ('completed','failed') THEN
    RAISE EXCEPTION 'a finished speaking_evaluation_runs row is immutable (corrections must be separate, audited records)'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.submission_id IS DISTINCT FROM OLD.submission_id OR NEW.user_id IS DISTINCT FROM OLD.user_id
     OR NEW.requested_model_version_id IS DISTINCT FROM OLD.requested_model_version_id OR NEW.model_option_id IS DISTINCT FROM OLD.model_option_id
     OR NEW.prompt_profile IS DISTINCT FROM OLD.prompt_profile OR NEW.prompt_hash IS DISTINCT FROM OLD.prompt_hash
     OR NEW.serialization_version IS DISTINCT FROM OLD.serialization_version OR NEW.schema_hash IS DISTINCT FROM OLD.schema_hash
     OR NEW.generation_options IS DISTINCT FROM OLD.generation_options OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'the serving decision recorded at request creation is immutable' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF (OLD.actual_model_ref IS NOT NULL AND NEW.actual_model_ref IS DISTINCT FROM OLD.actual_model_ref)
     OR (OLD.actual_model_digest IS NOT NULL AND NEW.actual_model_digest IS DISTINCT FROM OLD.actual_model_digest)
     OR (OLD.actual_model_version_id IS NOT NULL AND NEW.actual_model_version_id IS DISTINCT FROM OLD.actual_model_version_id)
     OR (OLD.fallback_reason IS NOT NULL AND NEW.fallback_reason IS DISTINCT FROM OLD.fallback_reason)
     OR (OLD.fallback_used AND NOT NEW.fallback_used) THEN
    RAISE EXCEPTION 'the actual model and fallback facts are set once and cannot be changed' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql;
""",
    # Day-5C F-02: the training-job / dataset coherence rule, shared by INSERT and UPDATE of ai_model_versions. A completed job and a locked dataset
    # version are immutable, so the answer cannot change later; FOR SHARE keeps a job from being altered while the check runs.
    """
CREATE OR REPLACE FUNCTION ai_check_training_lineage(p_origin text, p_job uuid, p_dsv uuid) RETURNS void AS $$
DECLARE jst text; jds uuid;
BEGIN
  IF p_job IS NULL THEN
    RETURN;
  END IF;
  SELECT status, dataset_version_id INTO jst, jds FROM ai_training_jobs WHERE id = p_job FOR SHARE;
  IF NOT FOUND THEN
    RETURN;  -- the foreign key reports a missing job
  END IF;
  IF p_origin = 'training_output' AND jst <> 'completed' THEN
    RAISE EXCEPTION 'a training_output version requires a completed training job (job is %)', jst USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF p_dsv IS DISTINCT FROM jds THEN
    RAISE EXCEPTION 'dataset_version_ref must equal the dataset version of the referenced training job' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
END; $$ LANGUAGE plpgsql;
""",
    # M-1: the approval evidence check used by ai_model_versions_guard(). Runs in the caller's transaction; the referenced run row is locked FOR SHARE.
    # A completed run and a locked dataset version are immutable, so the check cannot be invalidated afterwards.
    """
CREATE OR REPLACE FUNCTION ai_check_passed_run(p_version uuid, p_fingerprint text, p_digest text, p_sha text, p_run uuid) RETURNS void AS $$
DECLARE r ai_evaluation_runs%ROWTYPE; dstatus text;
BEGIN
  SELECT * INTO r FROM ai_evaluation_runs WHERE id = p_run FOR SHARE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'passed evaluation run % does not exist', p_run USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF r.model_version_id IS DISTINCT FROM p_version THEN
    RAISE EXCEPTION 'evaluation run % belongs to a different model version', p_run USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF r.status <> 'completed' THEN
    RAISE EXCEPTION 'evaluation run % is not completed (status %)', p_run, r.status USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF r.item_count IS NULL OR r.item_count < 1 OR r.metrics IS NULL OR r.finished_at IS NULL THEN
    RAISE EXCEPTION 'evaluation run % lacks essential context (item_count >= 1, metrics, finished_at)', p_run USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF r.verdict IS DISTINCT FROM 'pass' THEN
    RAISE EXCEPTION 'evaluation run % has no PASS verdict', p_run USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NOT r.artifact_digest_verified THEN
    RAISE EXCEPTION 'evaluation run % did not verify the artifact digest', p_run USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF r.model_fingerprint IS DISTINCT FROM p_fingerprint THEN
    RAISE EXCEPTION 'evaluation run % was made for a different artifact/config (fingerprint mismatch)', p_run USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF r.subject_digest IS DISTINCT FROM COALESCE(p_digest, p_sha) THEN
    RAISE EXCEPTION 'evaluation subject digest differs from the registered artifact digest' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT status INTO dstatus FROM ai_dataset_versions WHERE id = r.dataset_version_id;
  IF dstatus IS DISTINCT FROM 'locked' THEN
    RAISE EXCEPTION 'the evaluation dataset version must be locked (is %)', dstatus USING ERRCODE = 'integrity_constraint_violation';
  END IF;
END; $$ LANGUAGE plpgsql;
""",
]

# M-1: upgrade pre-check. The new tables are empty, so ANY existing registry reference to them is an orphan. Never nulled, never "fixed": refuse.
UPGRADE_ORPHAN_CHECK = """
DO $$
DECLARE n bigint;
BEGIN
  SELECT count(*) INTO n FROM ai_model_versions
   WHERE passed_run_id IS NOT NULL OR training_run_ref IS NOT NULL OR dataset_version_ref IS NOT NULL;
  IF n > 0 THEN
    RAISE EXCEPTION 'cannot add the evidence foreign keys: % ai_model_versions row(s) hold soft references to evidence that does not exist; review them manually (this migration will not null or invent targets)', n
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  SELECT count(*) INTO n FROM ai_model_status_events WHERE evaluation_run_id IS NOT NULL;
  IF n > 0 THEN
    RAISE EXCEPTION 'cannot add the evidence foreign keys: % ai_model_status_events row(s) reference an evaluation run that does not exist; review them manually', n
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
END $$;
"""

# M-3: downgrade pre-check. Runs BEFORE any DDL in the same transaction; a failure aborts the whole migration run and nothing is changed.
# There is intentionally NO override flag: removing evidence is a separate, separately approved manual procedure outside Alembic.
DOWNGRADE_EVIDENCE_CHECK = """
DO $$
DECLARE t text; n bigint; problems text := '';
BEGIN
  FOREACH t IN ARRAY ARRAY['ai_datasets','ai_dataset_versions','ai_dataset_items','ai_training_jobs','ai_training_events','ai_evaluation_runs','speaking_evaluation_runs'] LOOP
    EXECUTE format('SELECT count(*) FROM %I', t) INTO n;
    IF n > 0 THEN problems := problems || format(' %s=%s', t, n); END IF;
  END LOOP;
  SELECT count(*) INTO n FROM ai_model_versions WHERE passed_run_id IS NOT NULL OR training_run_ref IS NOT NULL OR dataset_version_ref IS NOT NULL;
  IF n > 0 THEN problems := problems || format(' ai_model_versions_with_evidence_refs=%s', n); END IF;
  SELECT count(*) INTO n FROM ai_model_status_events WHERE evaluation_run_id IS NOT NULL;
  IF n > 0 THEN problems := problems || format(' ai_model_status_events_with_run_refs=%s', n); END IF;
  IF problems <> '' THEN
    RAISE EXCEPTION 'REFUSING DOWNGRADE of i0e5f7a9c1d3: protected AI evidence exists (%). Nothing was changed. Take a logical backup (pg_dump -Fc of these tables), export the evidence and remove it only under a separate approved procedure outside Alembic.', problems
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
END $$;
"""


def _downgrade_lock_sql() -> str:
    return "LOCK TABLE " + ", ".join(DOWNGRADE_LOCK_ORDER) + " IN ACCESS EXCLUSIVE MODE"


def upgrade() -> None:
    op.create_table(
        "ai_datasets",
        sa.Column("id", _UUID, primary_key=True, server_default=_GEN),
        sa.Column("name", sa.String(255), nullable=False, unique=True),
        sa.Column("task", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("description", sa.Text),
        sa.Column("created_by", _UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.CheckConstraint("task IN ('speaking_rubric_scoring')", name="ck_ai_datasets_task"),
        sa.CheckConstraint("kind IN ('synthetic_silver','teacher_gold','mixed')", name="ck_ai_datasets_kind"),
    )
    op.create_table(
        "ai_dataset_versions",
        sa.Column("id", _UUID, primary_key=True, server_default=_GEN),
        sa.Column("dataset_id", _UUID, sa.ForeignKey("ai_datasets.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("version_no", sa.Integer, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("seed", sa.Integer),
        sa.Column("split_ratios", pg.JSONB),
        sa.Column("item_count", sa.Integer),
        sa.Column("content_sha256", sa.String(64)),
        sa.Column("manifest", pg.JSONB),
        sa.Column("validation", pg.JSONB),
        sa.Column("created_by", _UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("validated_at", sa.DateTime(timezone=True)),
        sa.Column("locked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("dataset_id", "version_no", name="uq_ai_dataset_versions_no"),
        sa.CheckConstraint("status IN ('draft','validated','locked')", name="ck_ai_dataset_versions_status"),
    )
    op.create_table(
        "ai_dataset_items",
        sa.Column("id", _UUID, primary_key=True, server_default=_GEN),
        sa.Column("version_id", _UUID, sa.ForeignKey("ai_dataset_versions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("source_group", sa.String(255), nullable=False),
        sa.Column("topic", sa.Text, nullable=False),
        sa.Column("transcript", sa.Text, nullable=False),
        sa.Column("level_hint", sa.String(16)),
        sa.Column("label", pg.JSONB, nullable=False),
        sa.Column("label_kind", sa.String(16), nullable=False),
        sa.Column("label_source", sa.String(255), nullable=False),
        sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("split", sa.String(8)),
        sa.Column("item_sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.UniqueConstraint("version_id", "item_sha256", name="uq_ai_dataset_items_sha"),
        sa.CheckConstraint("label_kind IN ('silver','gold')", name="ck_ai_dataset_items_label_kind"),
        sa.CheckConstraint("split IS NULL OR split IN ('train','val','test')", name="ck_ai_dataset_items_split"),
        # silver pseudo-labels may never be used as held-out truth, and gold never trains the model (D1)
        sa.CheckConstraint("NOT (label_kind = 'gold' AND split IN ('train','val'))", name="ck_ai_dataset_items_gold_test_only"),
        sa.CheckConstraint("NOT (label_kind = 'silver' AND split = 'test')", name="ck_ai_dataset_items_silver_not_test"),
    )
    op.create_index("ix_ai_dataset_items_version_split", "ai_dataset_items", ["version_id", "split"])

    op.create_table(
        "ai_training_jobs",
        sa.Column("id", _UUID, primary_key=True, server_default=_GEN),
        sa.Column("dataset_version_id", _UUID, sa.ForeignKey("ai_dataset_versions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("dataset_sha256", sa.String(64), nullable=False),
        sa.Column("base_model_ref", sa.String(255), nullable=False),
        sa.Column("base_model_revision", sa.String(64), nullable=False),
        sa.Column("method", sa.String(16), nullable=False, server_default="lora"),
        sa.Column("config", pg.JSONB, nullable=False),
        sa.Column("config_sha256", sa.String(64), nullable=False),
        sa.Column("seed", sa.Integer, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("cancel_requested", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("requested_by", _UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("failure_reason", sa.Text),
        sa.Column("env_snapshot", pg.JSONB),
        sa.Column("artifact_dir", sa.String(512)),
        sa.Column("artifact_sha256", sa.String(64)),
        sa.Column("metrics", pg.JSONB),
        sa.CheckConstraint("status IN ('queued','running','completed','failed','cancelled')", name="ck_ai_training_jobs_status"),
        sa.CheckConstraint("method IN ('lora')", name="ck_ai_training_jobs_method"),
        sa.CheckConstraint("status <> 'completed' OR (artifact_sha256 IS NOT NULL AND artifact_dir IS NOT NULL)", name="ck_ai_training_jobs_completed_has_artifact"),
        sa.CheckConstraint("status <> 'failed' OR failure_reason IS NOT NULL", name="ck_ai_training_jobs_failed_has_reason"),
    )
    op.create_index("ix_ai_training_jobs_status", "ai_training_jobs", ["status"])
    op.create_table(
        "ai_training_events",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("job_id", _UUID, sa.ForeignKey("ai_training_jobs.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("step", sa.Integer),
        sa.Column("epoch", sa.Float),
        sa.Column("loss", sa.Float),
        sa.Column("lr", sa.Float),
        sa.Column("grad_norm", sa.Float),
        sa.Column("gpu_mem_mb", sa.Integer),
        sa.Column("gpu_util_pct", sa.Integer),
        sa.Column("gpu_temp_c", sa.Integer),
        sa.Column("message", sa.Text),
        sa.CheckConstraint("kind IN ('log','metric','gpu')", name="ck_ai_training_events_kind"),
    )
    op.create_index("ix_ai_training_events_job", "ai_training_events", ["job_id", "id"])

    op.create_table(
        "ai_evaluation_runs",
        sa.Column("id", _UUID, primary_key=True, server_default=_GEN),
        sa.Column("model_version_id", _UUID, sa.ForeignKey("ai_model_versions.id", ondelete="RESTRICT")),
        sa.Column("subject_ref", sa.String(512), nullable=False),
        sa.Column("subject_digest", sa.String(128), nullable=False),
        sa.Column("is_baseline", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("dataset_version_id", _UUID, sa.ForeignKey("ai_dataset_versions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("split", sa.String(8), nullable=False),
        sa.Column("eval_config", pg.JSONB, nullable=False),
        sa.Column("eval_config_sha256", sa.String(64), nullable=False),
        sa.Column("temperature", sa.Float),
        sa.Column("seed", sa.Integer),
        sa.Column("status", sa.String(16), nullable=False, server_default="in_progress"),
        sa.Column("item_count", sa.Integer),
        sa.Column("metrics", pg.JSONB),
        sa.Column("label_kind", sa.String(16), nullable=False),
        sa.Column("artifact_digest_verified", sa.Boolean, nullable=False, server_default=sa.false()),
        # M-1: the exact version identity (ai_model_versions.fingerprint covers artifact digests + config incl. the serving contract) and the result
        sa.Column("model_fingerprint", sa.String(64)),
        sa.Column("verdict", sa.String(16)),
        sa.Column("evaluator_user_id", _UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("duration_seconds", sa.Float),
        sa.Column("notes", sa.Text),
        sa.CheckConstraint("status IN ('in_progress','completed','failed')", name="ck_ai_evaluation_runs_status"),
        sa.CheckConstraint("split IN ('val','test')", name="ck_ai_evaluation_runs_split"),
        sa.CheckConstraint("label_kind IN ('silver','gold')", name="ck_ai_evaluation_runs_label_kind"),
        sa.CheckConstraint("verdict IS NULL OR verdict IN ('pass','fail','inconclusive')", name="ck_ai_evaluation_runs_verdict"),
        sa.CheckConstraint("verdict IS NULL OR status = 'completed'", name="ck_ai_evaluation_runs_verdict_when_completed"),
        sa.CheckConstraint("model_version_id IS NULL OR model_fingerprint IS NOT NULL", name="ck_ai_evaluation_runs_fingerprint"),
        sa.CheckConstraint("status <> 'failed' OR notes IS NOT NULL", name="ck_ai_evaluation_runs_failed_has_notes"),
    )
    op.create_index("ix_ai_evaluation_runs_model_version", "ai_evaluation_runs", ["model_version_id"])
    op.create_table(
        "speaking_evaluation_runs",
        sa.Column("id", _UUID, primary_key=True, server_default=_GEN),
        sa.Column("submission_id", _UUID, sa.ForeignKey("speaking_submissions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("requested_model_version_id", _UUID, sa.ForeignKey("ai_model_versions.id", ondelete="RESTRICT")),
        sa.Column("actual_model_ref", sa.String(512)),
        sa.Column("actual_model_digest", sa.String(128)),
        sa.Column("actual_model_version_id", _UUID, sa.ForeignKey("ai_model_versions.id", ondelete="RESTRICT")),
        sa.Column("fallback_used", sa.Boolean, nullable=False, server_default=sa.false()),
        # M-2: the serving decision (frozen from INSERT) -- who/what/how was asked, and the reason when a fallback happened
        sa.Column("model_option_id", sa.String(64), sa.ForeignKey("ai_model_task_bindings.public_option_id", ondelete="RESTRICT")),
        sa.Column("prompt_profile", sa.String(32)),
        sa.Column("prompt_hash", sa.String(64)),
        sa.Column("serialization_version", sa.String(32)),
        sa.Column("schema_hash", sa.String(64)),
        sa.Column("generation_options", pg.JSONB),
        sa.Column("fallback_reason", sa.Text),
        sa.Column("status", sa.String(16), nullable=False, server_default="in_progress"),
        sa.Column("latency_ms", sa.Integer),
        sa.Column("error", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('in_progress','completed','failed')", name="ck_speaking_evaluation_runs_status"),
        sa.CheckConstraint("prompt_hash IS NULL OR prompt_hash ~ '^[0-9a-f]{64}$'", name="ck_speaking_evaluation_runs_prompt_hash"),
        sa.CheckConstraint("schema_hash IS NULL OR schema_hash ~ '^[0-9a-f]{64}$'", name="ck_speaking_evaluation_runs_schema_hash"),
        sa.CheckConstraint("(fallback_used AND fallback_reason IS NOT NULL AND btrim(fallback_reason) <> '') OR (NOT fallback_used AND fallback_reason IS NULL)",
                           name="ck_speaking_evaluation_runs_fallback_reason"),
        sa.CheckConstraint("status <> 'completed' OR (actual_model_ref IS NOT NULL AND prompt_profile IS NOT NULL AND prompt_hash IS NOT NULL "
                           "AND schema_hash IS NOT NULL AND completed_at IS NOT NULL)", name="ck_speaking_evaluation_runs_completed_audit"),
        sa.CheckConstraint("status <> 'failed' OR error IS NOT NULL", name="ck_speaking_evaluation_runs_failed_has_error"),
    )
    op.create_index("ix_speaking_evaluation_runs_submission", "speaking_evaluation_runs", ["submission_id"])
    # one live (in_progress or completed) run per submission: a retried worker cannot create a duplicate audit row
    op.create_index("uq_speaking_evaluation_runs_live_submission", "speaking_evaluation_runs", ["submission_id"], unique=True,
                    postgresql_where=sa.text("status IN ('in_progress','completed')"))

    for stmt in GUARDS:  # asyncpg: one statement per execute
        op.execute(stmt.strip())
    op.execute("CREATE TRIGGER ai_dataset_versions_guard BEFORE UPDATE OR DELETE ON ai_dataset_versions FOR EACH ROW EXECUTE FUNCTION ai_dataset_versions_guard()")
    op.execute("CREATE TRIGGER ai_dataset_items_guard BEFORE INSERT OR UPDATE OR DELETE ON ai_dataset_items FOR EACH ROW EXECUTE FUNCTION ai_dataset_items_guard()")
    op.execute("CREATE TRIGGER ai_training_jobs_guard BEFORE UPDATE OR DELETE ON ai_training_jobs FOR EACH ROW EXECUTE FUNCTION ai_training_jobs_guard()")
    op.execute("CREATE TRIGGER ai_training_events_guard BEFORE UPDATE OR DELETE ON ai_training_events FOR EACH ROW EXECUTE FUNCTION ai_append_only_guard()")
    op.execute("CREATE TRIGGER ai_evaluation_runs_guard BEFORE UPDATE OR DELETE ON ai_evaluation_runs FOR EACH ROW EXECUTE FUNCTION ai_evaluation_runs_guard()")
    op.execute("CREATE TRIGGER speaking_evaluation_runs_guard BEFORE UPDATE OR DELETE ON speaking_evaluation_runs FOR EACH ROW EXECUTE FUNCTION speaking_evaluation_runs_guard()")
    for t in TABLES:  # M-3: TRUNCATE bypasses row-level triggers
        op.execute(f"CREATE TRIGGER {t}_no_truncate BEFORE TRUNCATE ON {t} FOR EACH STATEMENT EXECUTE FUNCTION ai_no_truncate_guard()")

    # M-1: registry -> evidence foreign keys (the registry tables already exist from a1c4e9d27b30; their rows are not touched)
    op.execute(UPGRADE_ORPHAN_CHECK.strip())
    for table, name, column, target in FOREIGN_KEYS:
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({column}) REFERENCES {target} (id) ON DELETE RESTRICT NOT VALID")
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")
    op.execute(EXTENDED_MODEL_VERSIONS_GUARD.strip())


def downgrade() -> None:
    # F-04: lock FIRST (deterministic order, held to the end of the migration transaction; env.py sets lock_timeout so a wait ends in an error, never a hang),
    # so nothing can be inserted or changed between the evidence check and DROP TABLE.
    op.execute(_downgrade_lock_sql())
    # M-3: refuse before any DDL. Same transaction as the rest of the migration run -> a refusal changes nothing.
    op.execute(DOWNGRADE_EVIDENCE_CHECK.strip())
    op.execute(ORIGINAL_MODEL_VERSIONS_GUARD.strip())
    for table, name, _column, _target in FOREIGN_KEYS:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {name}")
    for t in reversed(TABLES):  # empty by construction (checked above); triggers go with their tables
        op.drop_table(t)
    for fn in FUNCTIONS:
        op.execute(f"DROP FUNCTION IF EXISTS {fn}({FUNCTION_ARGS.get(fn, '')})")
