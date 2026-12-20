-- R-07 external preflight (Day 5M). READ-ONLY: one SELECT, no DDL, no data change; needs only SELECT on ai_models / ai_model_versions / ai_model_status_events.
-- Run it BEFORE `alembic upgrade head` on a database still at h9d4f6b8c3e5a (or earlier): it lists every ai_model_versions row that the upgrade chain would refuse
-- (the i0e5 orphan check and the k2g7b9d1e4f6 R-07 precheck), with the rule, so the owner sees the rows while nothing has been started.
--   psql -X -v ON_ERROR_STOP=1 -At -F ' | ' -f backend/alembic/preflight/r07_legacy_rows_report.sql      (an empty result = nothing to remediate)
-- It never modifies, retires, re-labels or deletes a row; remediation (if any) is a separate, separately approved data change.
SELECT v.id, m.key AS model_key, v.version_label, v.status::text AS status, v.bootstrap,
       CASE
         WHEN v.bootstrap AND NOT (v.status::text IN ('active', 'disabled', 'archived') AND v.origin::text = 'external_pull' AND v.is_baseline
                                   AND v.evaluation_status::text = 'not_evaluated' AND v.artifact_digest IS NOT NULL AND v.passed_run_id IS NULL
                                   AND v.training_run_ref IS NULL AND v.dataset_version_ref IS NULL)
              THEN 'B: bootstrap row without the legitimate baseline shape (active, external, baseline, not evaluated, digest, no evidence or lineage)'
         WHEN NOT v.bootstrap AND v.status::text IN ('evaluation_passed', 'approved', 'active') AND v.passed_run_id IS NULL
              THEN 'A: ' || v.status::text || ' without any evaluation evidence (the evidence tables do not exist yet; the guard only checks this on UPDATE)'
         WHEN NOT v.bootstrap AND v.status::text IN ('evaluation_passed', 'approved', 'active') AND v.passed_run_id IS NOT NULL
              THEN 'A/C: ' || v.status::text || ' with a soft reference to an evaluation run that cannot exist yet (i0e5 orphan check stops the upgrade)'
         WHEN NOT v.bootstrap AND (v.passed_run_id IS NOT NULL OR v.training_run_ref IS NOT NULL OR v.dataset_version_ref IS NOT NULL)
              THEN 'C: soft reference to evidence that cannot exist yet (i0e5 orphan check stops the upgrade)'
         WHEN NOT v.bootstrap AND v.status::text IN ('disabled', 'archived', 'rejected') AND v.passed_run_id IS NULL
              AND EXISTS (SELECT 1 FROM ai_model_status_events e WHERE e.version_id = v.id AND e.to_status::text IN ('evaluation_passed', 'approved', 'active'))
              THEN 'D: retired row whose status history shows evaluation_passed/approved/active but no evaluation evidence is recorded'
         WHEN NOT v.bootstrap AND v.status::text IN ('registered', 'evaluating') AND v.evaluation_status::text = 'passed' AND v.passed_run_id IS NULL
              THEN 'E: ' || v.status::text || ' row claims evaluation_status=passed without a passed run'
       END AS finding
  FROM ai_model_versions v JOIN ai_models m ON m.id = v.model_id
 WHERE (v.bootstrap AND NOT (v.status::text IN ('active', 'disabled', 'archived') AND v.origin::text = 'external_pull' AND v.is_baseline
                             AND v.evaluation_status::text = 'not_evaluated' AND v.artifact_digest IS NOT NULL AND v.passed_run_id IS NULL
                             AND v.training_run_ref IS NULL AND v.dataset_version_ref IS NULL))
    OR (NOT v.bootstrap AND (v.status::text IN ('evaluation_passed', 'approved', 'active')
                             OR v.passed_run_id IS NOT NULL OR v.training_run_ref IS NOT NULL OR v.dataset_version_ref IS NOT NULL
                             OR (v.status::text IN ('disabled', 'archived', 'rejected') AND v.passed_run_id IS NULL
                                 AND EXISTS (SELECT 1 FROM ai_model_status_events e WHERE e.version_id = v.id AND e.to_status::text IN ('evaluation_passed', 'approved', 'active')))
                             OR (v.status::text IN ('registered', 'evaluating') AND v.evaluation_status::text = 'passed' AND v.passed_run_id IS NULL)))
 ORDER BY v.registered_at, v.id;
